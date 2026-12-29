import json
import zipfile
from pathlib import Path
import pytest
from reconbridge_mcp import review, studio, reports, investigation, observability, profiles
from reconbridge_mcp.journal import Journal
from reconbridge_mcp.stdio import StreamSafeFastMCP


def sample(name="complete"):
    return json.loads((Path(__file__).parent / "samples" / "studio" / (name + ".json")).read_bytes())


def test_old_report_readonly_and_gaps():
    d = sample("gap")
    html = studio.render(d)
    assert "recorded attachment missing" in html and 'href="#r5"' in html
    assert d == sample("gap")
    assert review.review(d)["integrity"] == "partial"
    with pytest.raises(ValueError):
        review.review(dict(d, schema_version=100))


def test_order_and_restart():
    d = sample()
    d["events"].append(dict(d["events"][1], process_instance_id="P2"))
    rows = [r for track in review.review(d)["tracks"] for r in track["rows"] if r["kind"] == "run"]
    assert rows[0]["enqueue_ref"] == "1" and rows[1]["unresolved"]
    assert review.review({})["performance"]["cpu_pct"]["median"] is None


def test_deltas():
    a, b = sample(), sample("gap")
    result = review.compare(a, b)
    assert result["median_delta"] == {"cold_start_ms": 10}
    assert result["reports"][1]["failed_rounds"] == [3]
    b["runs"].pop(0)
    assert not review.compare(a, b)["median_delta"]
    b = sample()
    b["session"]["script"] = "changed"
    assert not review.compare(a, b)["median_delta"]


def test_knowledge(tmp_path):
    j = Journal(tmp_path)
    d = sample()
    d["conclusions"] = [dict(status="CONFIRMED", evidence_ids=["tap"], verified_conditions=["input"])]
    j.index(d)
    assert Journal(tmp_path).history("org.example.demo", "2")[0]["conclusions"][0]["needs_recheck"]
    assert not j.history("org.example.demo", "1")[0]["conclusions"][0]["needs_recheck"]


def test_persistent_checkpoint(tmp_path):
    def call(action, task=None, device="a", **payload):
        if task:
            payload["revision"] = task["revision"]
        return Journal(tmp_path).task("p", device, "app", "1", action, task and task["task_id"], payload)

    steps = [dict(input_summary="demo", expected="counter", effect=e) for e in (False, True)]
    task = call("create", steps=steps)
    other = call("create", device="b", steps=steps)
    task = call("finish", call("begin", task), receipt={"ok": True, "ref": 1})
    with pytest.raises(ValueError):
        call("begin", task)
    locked = call("begin", task, confirmed=True)
    counter = 1
    pending = call("finish", locked, receipt={"ok": False, "effect_unknown": True})
    with pytest.raises(ValueError):
        call("begin", pending, confirmed=True)
    with pytest.raises(ValueError):
        call("finish", locked, receipt={"ok": True, "verified": True})
    assert call("queue", device="b") == [other]
    done = call("finish", pending, receipt={"ok": counter == 1, "verified": True})
    assert done["state"] == "done" and done["effects"] == [1]
    assert done["receipts"][0]["receipt"]["ref"] == 1
    assert call("cancel", other, device="b")["state"] == "cancelled"


@pytest.mark.parametrize("mode", ["lite", "standard", "full"])
def test_groups(monkeypatch, mode):
    monkeypatch.setenv("RECONBRIDGE_PROFILE", mode)
    m = StreamSafeFastMCP("test")
    for name in ("device_status", "capture_ui", "other"):
        m.add_tool(lambda: 1, name=name)
    profiles.configure(m)
    names = {t.name for t in m._tool_manager.list_tools()}
    assert "device_status" in names and ("capture_ui" in names) == (mode != "lite")
    assert ("other" in names) == (mode == "full")


def test_versions(monkeypatch):
    obs = observability
    monkeypatch.setattr(obs.external, "toolchain_status", lambda: {})
    monkeypatch.setattr(obs.client, "get_json", lambda path, *a: {
        "/health": {"capabilities": {"jni_mappings": 1}},
        "/packages": {"packages": [{"package":"com.reconbridge.tracer","versionCode":"2"}]},
        "/hooks": {}, "/runtime_status": {"processes":[{"runtime":{"tracer_version_code":1}}]}}[path])
    monkeypatch.setattr(obs, "event_stream_status", lambda: 1/0)
    v = obs.diagnose_target("org.demo")["versions"]
    assert v["instances"][0]["mismatch"]
    assert v["capabilities"] == {"jni_mappings":"version_mismatch","event_integrity":"unsupported"}


def test_share(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    sid = investigation.create("org.example.app")["session_id"]
    path = investigation._session_path(sid).with_suffix(".workflow")
    path.mkdir()
    src = path / "record.json"
    src.write_text('{"comment":"MARKER", "kind":"<script>"}')
    assert "MARKER" not in str(reports.preview_report(sid, ["comment"]))
    result = reports.export_investigation_report(sid, ["COMMENT"])
    with zipfile.ZipFile(result["support_bundle"]) as z:
        assert all(b"MARKER" not in z.read(n) for n in z.namelist())
    assert "MARKER" in src.read_text()
    assert not reports.preview_report(sid, exclude_attachments=True)["attachments"]



def test_annotation_isolation_and_revision(tmp_path):
    d = sample()
    j = Journal(tmp_path)
    j.annotate(d, {"pending": ["recheck"], "runs": [{"ok": True, "threads": 4}]})
    enriched = Journal.enrich(tmp_path, d)
    assert enriched["session"]["pending"] == ["recheck"]
    assert review.review(enriched)["performance"]["threads"]["median"] == 4
    assert "pending" not in d["session"]
    with pytest.raises(ValueError):
        j.annotate(d, {"device_id": "another"})


def test_plugin_contract():
    api = review.ReviewPlugins()
    spec = dict(name="event_count", min_schema=1, max_schema=2, requires=["resources"])
    api.register(spec, lambda d: d["resources"]["events"])
    assert api.run(sample()) == {"event_count": 4}
    with pytest.raises(ValueError):
        api.register(dict(spec, name="new", min_schema=3), print)
    with pytest.raises(ValueError):
        api.register(dict(spec, name="bad", requires=["unknown"]), print)


def test_pause_budget_and_cancel(tmp_path):
    j = Journal(tmp_path)
    def update(action, task=None, **kw):
        if task:
            kw["revision"] = task["revision"]
        return j.task("p", "dev", "pkg", "proc", action, task and task["task_id"], kw)
    t = update("create", budget=1, steps=[dict(input_summary="tap", expected="receipt", effect=True)])
    t = update("resume", update("pause", t))
    t = update("begin", t, confirmed=True)
    result = update("finish", t, receipt={"verified": True, "ok": False})
    assert result["state"] == "verify"
    assert update("cancel", result)["pending_verification"]
    t = update("create", budget=0, steps=t["steps"])
    with pytest.raises(ValueError):
        update("begin", t, confirmed=True)


def test_missing_without_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    sid = investigation.create("org.example.app")["session_id"]
    folder = investigation._session_path(sid).with_suffix(".workflow")
    folder.mkdir()
    (folder / "record.json").write_text('{"files":{"missing.json":{}}}')
    report = reports.preview_report(sid)["report"]
    assert report["omissions"][0]["reason"] == "recorded attachment missing"
    assert "missing.json" in studio.render(report)


def test_known_delay_and_invalid_intervals():
    d = sample()
    d["runs"] = [{"ok": True, "intervals": {"main_wait_ms": ["0", "3"]}}]
    result = review.review(d)["performance"]["main_wait_ms"]
    assert result["median"] == 60 and result["samples"][0]["ref"] == ["0", "3"]
    d["events"][0]["process_instance_id"] = "other"
    assert review.review(d)["performance"]["main_wait_ms"]["median"] is None


def test_device_report_directory_and_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "sessions")
    monkeypatch.setattr(reports.settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    sid = investigation.create("org.example.app")["session_id"]
    j = Journal(tmp_path / ".studio")
    j.annotate(reports.preview_report(sid)["report"], {"device_id":"../demo", "version":"1"})
    result = reports.export_investigation_report(sid)
    root = investigation._session_path(sid).with_suffix(".reports")
    assert Path(result["report_json"]).parents[2] == root
    impact = reports.cleanup_preview(sid)
    assert not impact["deleted"] and impact["groups"]["exports"]["files"] == 4
    assert impact["groups"]["original_evidence"]["files"] == 1


def test_verify_effect_with_later_snapshot(tmp_path, monkeypatch):
    import time
    clock = [100]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    def update(action, task=None, **kw):
        if task:
            kw["revision"] = task["revision"]
        return Journal(tmp_path).task("p", "dev", "pkg", "instance", action, task and task["task_id"], kw)
    t = update("create", steps=[dict(input_summary="tap", expected="increment",
            expected_hierarchy_sha256="a"*64, effect=True)])
    t = update("begin", t, confirmed=True)
    t = update("finish", t, receipt={"ok": False, "effect_unknown": True})
    clock[0] += 1
    sample = dict(serial="dev", package="pkg", process_instance_id="instance",
                  created_at=100500, hierarchy_sha256="a"*64, artifact_id="ref")
    for change in ({"serial":"other"}, {"created_at":99000}, {"process_instance_id":"new"}):
        with pytest.raises(ValueError):
            update("verify_snapshot", t, snapshot={**sample, **change})
    t = update("verify_snapshot", t, snapshot=dict(sample, hierarchy_sha256="b"*64))
    assert t["state"] == "verify"
    t = update("verify_snapshot", t, snapshot=sample)
    assert t["state"] == "done" and t["effects"] == [0]


def test_bound_snapshot_rejects_restart(tmp_path, monkeypatch):
    from reconbridge_mcp import ui_workflow as ui
    monkeypatch.setattr(investigation, "_ROOT", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    sid = investigation.create("org.demo")["session_id"]
    stat = b"123 (demo app) S " + b"0 " * 18
    boot = b"ab123456-1234-1234-1234-123456789abc"
    answers = iter([b"123", boot, stat+b"4", b"123", boot, stat+b"5"])
    monkeypatch.setattr(ui.device, "shell", lambda *args, **kw: next(answers))
    monkeypatch.setattr(ui, "snapshot", lambda *args: ({}, b"", None))
    record = ui.capture_ui(sid, screenshot=False, bind_process=True)
    assert not record["ok"] and "process changed" in record["error"]


@pytest.mark.asyncio
async def test_profile_snapshot_verification(tmp_path, monkeypatch):
    from reconbridge_mcp import ui_workflow as ui
    from reconbridge_mcp.settings import settings
    import time
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    monkeypatch.setattr(ui, "_main_instance", lambda p: "instance")
    monkeypatch.setattr(ui, "snapshot", lambda *args: ({"serial":"dev", "node_count":1,
                        "hierarchy_sha256":"a"*64}, b"xml", None))
    sid = investigation.create("org.demo")["session_id"]
    m = StreamSafeFastMCP("test")
    profiles.configure(m)
    call = m._tool_manager.call_tool
    await call("index_session", {"session_id":sid, "metadata":{"device_id":"dev"}})
    async def update(action, task=None, **payload):
        args = dict(project="org.demo", device="dev", package="org.demo", instance="instance",
                    action=action, payload=payload)
        if task:
            args["task_id"] = task["task_id"]
            payload["revision"] = task["revision"]
        return (await call("task_checkpoint", args))["result"]
    task = await update("create", steps=[dict(input_summary="tap", expected="result",
                           effect=True, expected_hierarchy_sha256="a"*64)])
    task = await update("begin", task, confirmed=True)
    time.sleep(.01)
    record = ui.capture_ui(sid, screenshot=False, bind_process=True)
    result = await update("verify_snapshot", task, artifact_id=record["artifact_id"], session_id=sid)
    assert result["state"] == "done" and result["effects"] == [0]


@pytest.mark.parametrize("name", ["complete", "gap"])
def test_review_roundtrip(name, tmp_path):
    doc = review.review(sample(name))
    path = tmp_path / "review.json"
    path.write_text(json.dumps(doc))
    assert review.review(studio.load_report(path)) == doc
    assert review.compare(doc, doc)["static_changes"] == []


@pytest.mark.parametrize("legacy", [True, False])
def test_offline_bundle_integrity(tmp_path, legacy):
    import hashlib
    doc = sample()
    rows = doc["events"]
    if legacy:
        del doc["events"]
    files = {"report.json": json.dumps(doc).encode(), "events/demo.jsonl": json.dumps(rows).encode()}
    manifest = {"schema_version":1, "files":{k: {"bytes":len(v), "sha256":hashlib.sha256(v).hexdigest()}
                                               for k,v in files.items()}}
    archive = tmp_path / "report.zip"
    def save():
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("manifest.json", json.dumps(manifest))
            for k,v in files.items():
                z.writestr(k,v)
    save()
    assert studio.load_report(archive)["events"] == rows
    files["events/demo.jsonl"] = b"x" * len(files["events/demo.jsonl"])
    save()
    with pytest.raises(ValueError, match="digest mismatch"):
        studio.load_report(archive)


def test_actual_export_loads_with_no_duplicate_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(reports.settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    sid = investigation.create("org.demo")["session_id"]
    folder = investigation._session_path(sid).with_suffix(".events")
    folder.mkdir()
    (folder / "events.jsonl").write_text('{"kind":"tap","event_id":"1"}\n')
    result = reports.export_investigation_report(sid)
    doc = studio.load_report(Path(result["support_bundle"]))
    assert len(doc["events"]) == 1 and doc["bundle_verified_files"] == 3
    assert review.review(doc) == review.review(studio.load_report(Path(result["report_json"])))
