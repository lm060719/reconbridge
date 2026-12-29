"""Diagnostics and bounded, auditable event capture. No implicit target hooks."""
from __future__ import annotations

import json
from contextlib import closing
import sqlite3
import re
import secrets
import time
from typing import Any

from . import external, investigation
from .client import client
from .settings import settings


def validate_package(package: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*", package):
        raise ValueError("invalid package")
    return package


def safe_error(exc: Exception) -> str:
    message = str(exc)
    for token in (settings.token, getattr(client, "_token", "")):
        if token:
            message = message.replace(token, "[redacted]")
    return message[:600]


def is_native_runtime(row: dict) -> bool:
    runtime = row.get("runtime") or {}
    return (runtime.get("kind") == "native" or row.get("kind") == "native"
            or not (row.get("live_reconcile") or row.get("runtime_command")))


def event_integrity(data: dict, since_seq: int = 0, stream_id: str = "") -> dict:
    supported = all(k in data for k in ("stream_id", "truncated", "earliest_seq", "cursor_reset"))
    reset = bool(data.get("cursor_reset")) or bool(stream_id and data.get("stream_id") != stream_id)
    reset |= int(data.get("latest_seq", 0)) < since_seq
    gap = bool(data.get("truncated")) or reset
    return {"supported": supported, "complete": not gap if supported else None,
            "cursor_reset": reset, "truncated": gap,
            "lost_before_cursor": data.get("lost_before_cursor"),
            "limit_truncated": data.get("limit_truncated"),
            "scope": "daemon_ingress", "upstream_loss": "unknown"}


def event_stream_status(since_seq: int = 0, stream_id: str = "") -> dict:
    """Check daemon buffer loss/restart and subscriber drops; upstream loss remains unknown.

    Pass BOTH latest_seq and stream_id from a previous snapshot to detect daemon restarts.
    Older daemons return integrity.supported=false, never a claim of complete capture.
    """
    if since_seq < 0:
        raise ValueError("since_seq must be nonnegative")
    data = client.get_recent(limit=0, since_seq=since_seq, stream_id=stream_id)
    return {**data, "integrity": event_integrity(data, since_seq, stream_id)}


def diagnose_target(package: str) -> dict:
    """Diagnose connectivity, versions, desired/actual Java and native hook installation.

    Uses normal adb/wifi connection setup. Does not restart the app or install hooks.
    A missing Runtime connection does NOT prove that LSPosed scope is disabled.
    """
    validate_package(package)
    from .review import SCHEMA
    from .sdk import __version__ as sdk_version
    versions = {"pc_sdk_version": sdk_version, "pc_report_schema": SCHEMA, "protocol": None, "stream_id": None, "daemon": None, "module": None,
                "installed_tracer_code": None, "instances": [], "capabilities": {}}
    checks: list[dict[str, Any]] = []
    def add(name: str, status: str, detail: Any, hint: str = "") -> None:
        checks.append({"check": name, "status": status, "detail": detail, "hint": hint})
    tools = external.toolchain_status()
    add("local_tools", "ok" if tools.get("jadx") and tools.get("androguard") else "warning", tools,
        "本地静态工具缺失不影响已安装的动态 Hook。")
    try:
        health = client.get_json("/health")
        versions.update(daemon=health.get("version"), module=health.get("module_version"),
                        protocol=health.get("protocol_version"), service_instance_id=health.get("service_instance_id"),
                        resources=health.get("resources"))
        resource_version = (health.get("capabilities") or {}).get("resource_status")
        versions["resource_status"] = ("unsupported" if resource_version is None else
            "ready" if type(resource_version) is int and resource_version == 1
            and versions["protocol"] == 1 and versions["service_instance_id"] else "version_mismatch")
        for key, minimum in {"event_integrity": 1, "jni_mappings": 3}.items():
            actual = (health.get("capabilities") or {}).get(key)
            versions["capabilities"][key] = ("unsupported" if actual is None else
                "ready" if type(actual) is int and actual >= minimum else "version_mismatch")
        if versions["resource_status"] != "ready" or any(v != "ready" for v in versions["capabilities"].values()):
            versions["hint"] = "Check daemon and client versions, restart the service and recheck."
        add("daemon", "ok" if health.get("status") == "ok" else "error", health)
    except Exception as exc:
        add("daemon", "error", safe_error(exc), "检查 adb 授权/多设备选择、root、模块启用和 wifi 地址/token。")
        return {"ok": False, "package": package, "checks": checks, "versions": versions}
    try:
        packages = client.get_json("/packages").get("packages", [])
        target = next((p for p in packages if p.get("package") == package), None)
        tracer = next((p for p in packages if p.get("package") == "com.reconbridge.tracer"), None)
        versions["installed_tracer_code"] = (tracer or {}).get("versionCode")
        versions["target_code"] = (target or {}).get("versionCode")
        add("target_installed", "ok" if target else "error", target)
        add("tracer_installed", "ok" if tracer else "warning", tracer,
            "安装版本不代表当前进程加载的版本；以 Runtime 回报为准。")
    except Exception as exc:
        add("packages", "unknown", safe_error(exc))
    try:
        desired = client.get_json("/hooks").get("hooks", [])
        desired = next((h.get("targets", []) for h in desired if h.get("package") == package), [])
        java_ids = {h["id"] for h in desired if h.get("kind") in {"java", "runtime"} and h.get("id")}
        native_ids = {h["id"] for h in desired if h.get("kind", "native") == "native" and h.get("id")}
        wants_native = any(h.get("kind", "native") in {"native", "jni"} for h in desired)
        add("desired_hooks", "ok", {"java_ids": sorted(java_ids), "native_ids": sorted(native_ids), "total": len(desired)})
    except Exception as exc:
        java_ids = set()
        native_ids = set()
        wants_native = False
        add("desired_hooks", "unknown", safe_error(exc))
    try:
        rows = client.get_json("/runtime_status", {"package": package}).get("processes", [])
        java_rows = [r for r in rows if not is_native_runtime(r)]
        native_rows = [r for r in rows if is_native_runtime(r)]
        if wants_native and not native_rows:
            add("native_runtime", "warning", {"connected_processes": 0},
                "尚无 native Runtime 回报；确认目标进程启动、Zygisk 与模块启用情况。")
        add("java_runtime", "ok" if java_rows else "warning", {"connected_processes": len(java_rows)},
            "无连接可能是进程未启动、尚无 Hook 配置、Tracer 未启用或作用域未勾选；不能仅凭无连接确定原因。")
        for row in rows:
            runtime = row.get("runtime") or {}
            loaded = runtime.get("tracer_version_code")
            installed_code = versions["installed_tracer_code"]
            mismatch = loaded is not None and installed_code is not None and str(loaded) != str(installed_code)
            instance = {k: runtime.get(k) for k in ("pid", "process_instance_id", "tracer_version",
                        "tracer_version_code", "native_status_version", "module_version")}
            instance.update(process=row.get("process"), mismatch=mismatch if loaded is not None and installed_code is not None else None)
            disk_module = versions["module"]
            running_module = instance["module_version"]
            instance["module_mismatch"] = (disk_module != running_module if disk_module and running_module else None)
            if instance["module_mismatch"]:
                add("module_version", "warning", instance, "Recheck installed and loaded module versions.")
            versions["instances"].append(instance)
            if mismatch:
                add("tracer_version", "warning", instance, "Restart the target process and check loaded versions.")
            if is_native_runtime(row):
                hooks = runtime.get("hooks", [])
                installed = {h.get("id") for h in hooks if h.get("status") == "installed"}
                unresolved = [h for h in hooks if h.get("status") != "installed"]
                failed_jni = [h for h in runtime.get("jni_observers", []) if h.get("status") != "installed"]
                engine_failed = runtime.get("engine", {}).get("status") == "failed"
                config_failed = runtime.get("configuration", {}).get("status") in {"failed", "not_applied"}
                jni_restart = runtime.get("configuration", {}).get("jni_restart_required", False)
                missing = sorted(native_ids - installed)
                supported = runtime.get("native_status_version") in {1, 2, 3}
                retirements = [h for h in runtime.get("retained_hooks", []) if h.get("status") in {"draining", "unhook_failed"}
                    or h.get("detail", {}).get("engine_handle_quarantined")]
                loader_incomplete = runtime.get("native_status_version") == 3 and runtime.get("loader", {}).get("status") != "installed"
                state = "error" if engine_failed or config_failed else (
                    "warning" if unresolved or failed_jni or missing or jni_restart or retirements or loader_incomplete or not row.get("connected", False)
                    else "ok" if supported else "unknown")
                add("native_runtime", state, {**row, "installed_ids": sorted(installed - {None}),
                    "missing_ids": missing, "unresolved_hooks": unresolved, "pending_retirements": retirements, "status_supported": supported},
                    "v3 删除先停用，待在途调用结束后物理撤钩并回收槽位；核对 removed/draining/unhook_failed。"
                    "库卸载覆盖以 loader.status/mechanism 为准，旧版仍仅透传停用；JNI 配置变更需重启。")
                continue
            installed = {h.get("id") for h in runtime.get("hooks", [])}
            pending = runtime.get("pending_hooks", [])
            missing = sorted(java_ids - installed)
            add("java_hooks", "warning" if missing or pending else "ok",
                {"process": row.get("process"), "pid": runtime.get("pid"),
                 "tracer_version": runtime.get("tracer_version"), "installed": sorted(installed - {None}),
                 "missing": missing, "pending": pending},
                "pending_class 需等待对应 ClassLoader；missing 请核对类名、签名及 Runtime 错误。")
    except Exception as exc:
        add("runtime", "unknown", safe_error(exc))
    try:
        stream = event_stream_status()
        versions["stream_id"] = stream.get("stream_id")
        add("event_stream", "ok" if stream["integrity"]["supported"] else "warning", stream,
            "检查区间完整性时必须使用开始时的 stream_id 和 latest_seq。")
    except Exception as exc:
        add("event_stream", "unknown", safe_error(exc))
    return {"ok": all(c["status"] == "ok" for c in checks), "package": package, "checks": checks, "versions": versions}


def capture_event_window(session_id: str, seconds: float = 10, max_events: int = 10000,
                         session_bytes: int | None = None) -> dict:
    """Poll events into a session JSONL file (up to 60s). Report every gap/restart/error.

    Completeness covers only events received by the daemon, not upstream hook delivery.
    No hook is installed and no operation is replayed. Target package and subprocesses only.
    """
    if not 0 <= seconds <= 60 or not 1 <= max_events <= 100000:
        raise ValueError("seconds must be 0..60; max_events must be 1..100000")
    state = investigation.load(session_id)
    folder = investigation._session_path(session_id).with_suffix(".events")
    folder.mkdir(parents=True, exist_ok=True)
    if session_bytes is not None and session_bytes < 1:
        raise ValueError("session_bytes must be positive")
    # SQLite releases the per-session writer lock even if a reader process crashes.
    db_path = folder.with_suffix(".capture-budget.sqlite")
    with closing(sqlite3.connect(db_path, timeout=0, isolation_level=None)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("session budget unavailable or capture already active") from exc
        db.execute("CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY, bytes INTEGER)")
        saved = db.execute("SELECT bytes FROM budget WHERE id=1").fetchone()
        if saved:
            if session_bytes is not None and session_bytes != saved[0]:
                raise ValueError("session byte budget already fixed")
            session_bytes = saved[0]
        elif session_bytes is not None:
            db.execute("INSERT INTO budget VALUES (1,?)", (session_bytes,))
            db.execute("COMMIT")
            db.execute("BEGIN IMMEDIATE")
        used = sum(f.stat().st_size for f in folder.glob("*.jsonl"))
        return _capture_window(state, folder, seconds, max_events, session_bytes, used)


def _capture_window(state, folder, seconds, max_events, session_bytes, used):
    session_id = state["session_id"]
    path = folder / (secrets.token_hex(8) + ".jsonl")
    def skipped(reason, error=None):
        issue = {"reason": reason, "skipped_seconds": seconds}
        if error:
            issue["error"] = safe_error(error)
        result = {"ok": False, "complete": False, "session_id": session_id, "count": 0,
                  "issues": [issue], "session_bytes": session_bytes, "prior_bytes": used,
                  "duration_ms": 0, "attachment_bytes": 0, "created_at": time.time_ns() // 1_000_000}
        path.with_suffix(".json").write_text(json.dumps(result), encoding="utf-8")
        return result

    if session_bytes is not None and used >= session_bytes:
        return skipped("session_bytes")
    try:
        start = client.get_recent(limit=0)
    except Exception as exc:
        return skipped("transport_error", exc)
    cursor, epoch = start["latest_seq"], start.get("stream_id", "")
    report: dict[str, Any] = {"session_id": session_id, "package": state["package"],
        "path": str(path), "start_seq": cursor, "stream_id": epoch, "count": 0,
        "complete": True if epoch else None, "scope": "daemon_ingress", "upstream_loss": "unknown", "issues": []}
    started = time.monotonic()
    deadline = started + seconds
    report.update(session_bytes=session_bytes, prior_bytes=used)
    with path.open("xb") as output:
        while True:
            try:
                data = client.get_recent(limit=10000, since_seq=cursor, stream_id=epoch)
                integrity = event_integrity(data, cursor, epoch)
                if integrity["complete"] is not True:
                    report["complete"] = False if integrity["complete"] is False else None
                    report["issues"].append(integrity)
                for event in data.get("events", []):
                    if not isinstance(event, dict) or event.get("package", "").split(":", 1)[0] != state["package"]:
                        continue
                    if report["count"] >= max_events:
                        report["complete"] = False
                        report["issues"].append({"reason": "max_events"})
                        break
                    saved = dict(event)
                    saved.setdefault("received_at", time.time_ns() // 1_000_000)
                    saved.setdefault("stream_id", epoch)
                    line = (json.dumps(saved, ensure_ascii=False) + "\n").encode("utf-8")
                    if session_bytes is not None and used + output.tell() + len(line) > session_bytes:
                        report["complete"] = False
                        report["issues"].append({"reason": "session_bytes",
                                                 "first_skipped_seq": event.get("seq"),
                                                 "through_seq": data["latest_seq"]})
                        break
                    output.write(line)
                    report["count"] += 1
                cursor = data["latest_seq"]
                output.flush()
                if report["issues"] or time.monotonic() >= deadline:
                    break
                time.sleep(min(.1, max(0, deadline - time.monotonic())))
            except Exception as exc:
                report["complete"] = False
                report["issues"].append({"reason": "transport_error", "error": safe_error(exc)})
                break
    report.update(duration_ms=round(1000 * (time.monotonic() - started)),
                  attachment_bytes=path.stat().st_size, retention_days=None, max_events=max_events)
    report["end_seq"] = cursor
    report["ok"] = report["complete"] is True
    path.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def register(mcp) -> None:
    for tool in (diagnose_target, event_stream_status, capture_event_window):
        mcp.tool()(tool)
