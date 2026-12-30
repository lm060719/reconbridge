"""Opt-in MCP profiles. Full remains the compatibility default."""
import os
from .sdk import analyze, capabilities, compare

LITE = set("""task_batch sdk_request device_fleet compatibility_matrix task_overview task_checkpoint project_history index_session capability_inventory review_session compare_reports device_status list_packages
toolchain_status list_artifacts investigation_status diagnose_target event_stream_status
preview_report export_investigation_report""".split())
STANDARD = LITE | set("""sampling_queue analyze_apk_metadata android_tool_status capture_ui capture_perfetto
replay_ui_steps correlate_async_events evidence_graph explain_evidence capture_event_window
diff_scenarios diff_call_graph_scenarios list_scenarios list_call_graph_scenarios""".split())


def configure(mcp):
    mode = os.getenv("RECONBRIDGE_PROFILE", "full").lower()
    allowed = {"full": None, "lite": LITE, "standard": STANDARD}[mode]

    @mcp.tool()
    def sdk_request(request: dict) -> dict:
        """Run a versioned offline SDK request on supplied JSON without device access."""
        from .sdk import execute
        return execute(request)

    @mcp.tool()
    def review_session(session_id: str) -> dict:
        """Inspect stored session receipts, gaps and metrics offline."""
        from .reports import cleanup_preview, preview_report
        result = analyze(preview_report(session_id)["report"])
        result["cleanup_preview"] = cleanup_preview(session_id)
        return result

    @mcp.tool()
    def compatibility_matrix(reports: list[dict]) -> dict:
        """Summarize device, environment, sample coverage and metrics by session."""
        from .review import compatibility_matrix as matrix
        return {"rows": matrix(reports)}

    @mcp.tool()
    def compare_reports(before: dict, after: dict, scenario_diffs: dict | None = None) -> dict:
        """Compare two supplied offline reports with environment and sample checks."""
        return compare(before, after, scenario_diffs)

    @mcp.tool()
    def capability_inventory() -> dict:
        """List PC tools by active profile. Device support requires separate diagnosis."""
        return {"profile": mode, "review_sdk": capabilities(), "loaded": sorted(names - disabled), "not_loaded": sorted(disabled)}

    from .journal import Journal
    from .settings import settings

    def journal():
        return Journal(settings.workdir / ".studio")

    @mcp.tool()
    def device_fleet(project: str, devices: list[str]) -> dict:
        """Inspect selected devices' local queues and per-session coverage without connecting."""
        from .jobs import Queue
        return {"devices": Queue(settings.workdir / ".studio").fleet(project, devices)}

    @mcp.tool()
    def task_overview(project: str, device: str) -> dict:
        """Inspect both local queues, unresolved effects, deadlines and pending cleanup."""
        from .workspace import Workspace
        return Workspace(settings.workdir / ".studio").overview(project, device)

    @mcp.tool()
    def task_batch(project: str, items: list[dict]) -> dict:
        """Pause, resume, cancel, recover or expire selected local tasks without dispatching input."""
        from .workspace import Workspace
        return {"results": Workspace(settings.workdir / ".studio").batch(project, items)}

    @mcp.tool()
    def task_checkpoint(project: str, device: str, package: str, instance: str, action: str,
                        task_id: str | None = None, payload: dict | None = None) -> dict:
        """Record a local task checkpoint or list a queue. Never dispatches device commands."""
        from .reports import redact
        store = journal()
        if action == "finish" and (payload or {}).get("receipt", {}).get("verified"):
            task = store.task(project, device, package, instance, "get", task_id)
            if task["state"] == "verify" and task["steps"][task["cursor"]].get("counter"):
                raise ValueError("counter requires snapshot or manual resolution")
        if action == "verify_snapshot":
            import re
            from .reports import preview_report
            params = payload or {}
            artifact_id = params.get("artifact_id")
            if not re.fullmatch("[0-9a-f]{16}", artifact_id or ""):
                raise ValueError("snapshot artifact ID required")
            report = preview_report(params["session_id"])["report"]
            session = report["session"]
            if (session.get("project_id") or session["package"]) != project or session.get("device_id") != device:
                raise ValueError("session not bound to project and device")
            snapshots = [r for r in report["artifacts"] if r.get("kind") == "ui_snapshot" and
                         r.get("artifact_id") == artifact_id and r.get("session_id") == params["session_id"]
                         and r.get("ok") is True]
            if len(snapshots) != 1:
                raise ValueError("unique successful snapshot required")
            payload = {"revision": params["revision"], "snapshot": snapshots[0]}
            task = store.task(project, device, package, instance, "get", task_id)
            if task["state"] != "verify":
                raise ValueError("no pending verification")
            counter = task["steps"][task["cursor"]].get("counter")
            if counter:
                from .workflow_artifacts import read_counter
                payload["observed_counter"] = read_counter(snapshots[0], counter["resource_id"])
        from .workspace import Workspace
        return {"result": Workspace(settings.workdir / ".studio").checkpoint(
            project, device, package, instance, action, task_id, redact(payload))}

    @mcp.tool()
    def sampling_queue(project: str, device: str, action: str = "list",
                       task_id: str | None = None, revision: int | None = None,
                       package: str | None = None, instance: str | None = None,
                       rounds: int = 3, window: float = 2.0, timeout: int = 600,
                       retries: int = 1, case_id: str = "performance", device_type: str = "unknown",
                       transport: str = "adb") -> dict:
        """Manage persistent read-only sampling jobs. Device work runs only via CLI --jobs run.

        Actions: list, enqueue, pause, resume, cancel, report, index. Enqueue requires
        a package and process fingerprint. Control requests require the latest revision.
        """
        from .jobs import Queue
        queue = Queue(settings.workdir / ".studio")
        if action == "list":
            return {"jobs": queue.listing(project, device)}
        if action == "enqueue":
            if not package or not instance:
                raise ValueError("package and process instance required")
            return queue.enqueue(project, device, package, instance, rounds, window, timeout, retries, case_id, device_type, transport)
        if action in {"report", "index"}:
            report = queue.report(project, device, task_id)
            return queue.store.index(report) if action == "index" else report
        return queue.control(project, device, task_id, revision, action)

    @mcp.tool()
    def index_session(session_id: str, metadata: dict | None = None) -> dict:
        """Index a local investigation summary and evidence references."""
        from .reports import preview_report, redact
        doc = preview_report(session_id)["report"]
        store = journal()
        if metadata is not None:
            doc = store.annotate(doc, redact(metadata))
        return store.index(doc)

    @mcp.tool()
    def project_history(project: str, version: str | None = None) -> dict:
        """Read indexed compatibility rows and identify conclusions needing revalidation."""
        return {"sessions": journal().history(project, version)}

    names = {t.name for t in mcp._tool_manager.list_tools()}
    disabled = names - allowed if allowed is not None else set()
    for name in disabled:
        mcp.remove_tool(name)
