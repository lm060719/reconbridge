from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from reconbridge_mcp import investigation, jobs, monitor, profiles, reports, ui_workflow as ui
from reconbridge_mcp.journal import DeviceBusy, Journal
from reconbridge_mcp.settings import settings
from reconbridge_mcp.stdio import StreamSafeFastMCP


def step(effect=False):
    return dict(effect=effect, input_summary="demo", expected="receipt")


@pytest.fixture
def task(tmp_path):
    def call(action, item=None, project="p", **params):
        if item:
            params["revision"] = item["revision"]
        return Journal(tmp_path).task(project, "dev", "org.demo", "proc", action,
                                      item and item["task_id"], params)
    return call


def test_concurrent_begin_and_recovery(task, tmp_path):
    items = [task("create", steps=[step()], budget=2) for _ in range(2)]
    def begin(item):
        try:
            return task("begin", item)
        except DeviceBusy:
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(begin, items))
    assert results.count(None) == 1
    running = next(r for r in results if r)
    resumed = task("resume", task("recover", running))
    assert resumed["receipts"][0]["receipt"]["interrupted"]
    assert task("finish", task("begin", resumed), receipt={"ok": True})["state"] == "done"


def test_cross_project_sampling_block_and_resolve(task, tmp_path):
    q = jobs.Queue(tmp_path)
    job = q.enqueue("other", "dev", "org.demo", "a"*64, rounds=1)
    t = task("begin", task("create", steps=[step(True)], cleanup=["tmp"]), confirmed=True)
    t = task("finish", t, receipt={"ok": False, "effect_unknown": True, "pending_cleanup": ["connection"]})
    assert task("recover", t)["state"] == "verify"
    t = task("cancel", task("get", t))
    assert q.drain("other", ["dev"])[0]["state"] == "busy"
    assert q.current(job)["budget"] == job["budget"]
    assert q.store.overview("p", "dev")[0]["pending_verification"]
    assert t["cleanup"] == ["tmp", "connection"]
    with pytest.raises(ValueError):
        task("resolve", t, applied=True)
    t = task("resolve", t, confirmed=True, applied=True, evidence_ref="manual-1")
    assert t["state"] == "cancelled" and t["effects"] == [0] and not t["pending_verification"]
    t = task("cleanup_done", t, resource="connection", evidence_ref="closed")
    assert t["cleanup"] == ["tmp"]
    assert q.update(job, "begin")["state"] == "reading"
    with pytest.raises(DeviceBusy):
        task("begin", task("create", steps=[step()]))


def test_no_effect_and_deadline(task):
    t = task("begin", task("create", steps=[step(True)]), confirmed=True)
    t = task("resolve", t, applied=False, confirmed=True, evidence_ref="checked")
    assert t["state"] == "paused"
    assert task("resume", t)["state"] == "expired"
    assert task("recover", task("create", steps=[step()], timeout_s=0))["state"] == "expired"


@pytest.mark.asyncio
async def test_counter_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks": []})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    monkeypatch.setattr(ui, "_main_instance", lambda p: "proc")
    count = [0]
    def snapshot(*args):
        xml = (f'<hierarchy><node resource-id="counter" package="org.demo" text="{count[0]}"/>'
               '</hierarchy>').encode()
        return dict(ui.parse_hierarchy(xml, "org.demo"), serial="dev"), xml, None
    monkeypatch.setattr(ui, "snapshot", snapshot)
    sid = investigation.create("org.demo")["session_id"]
    app = StreamSafeFastMCP("test")
    profiles.configure(app)
    call = app._tool_manager.call_tool
    await call("index_session", {"session_id": sid, "metadata": {"device_id": "dev"}})
    async def update(action, item=None, **payload):
        args = dict(project="org.demo", device="dev", package="org.demo", instance="proc",
                    action=action, payload=payload)
        if item:
            args["task_id"] = item["task_id"]
            payload["revision"] = item["revision"]
        return (await call("task_checkpoint", args))["result"]
    t = await update("create", steps=[dict(step(True), counter=dict(resource_id="counter", before=0))])
    t = await update("begin", t, confirmed=True)
    time.sleep(.01)
    for value in (0, 2, 1):
        count[0] = value
        record = ui.capture_ui(sid, screenshot=False, bind_process=True)
        t = await update("verify_snapshot", t, artifact_id=record["artifact_id"], session_id=sid)
        assert t["state"] == ("done" if value == 1 else "verify")
    assert t["effects"] == [0]
    summary = await call("task_overview", dict(project="org.demo", device="dev"))
    assert summary["tasks"][0]["effects"] == [0]
    path = investigation._session_path(sid).with_suffix(".workflow") / record["artifact_id"] / "hierarchy.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        ui.workflow_artifacts.read_counter(record, "counter")


def health(instance="i"):
    return dict(status="ok", protocol_version=1, capabilities={"resource_status": 1},
                service_instance_id=instance, resources=dict(cpu_us=500, rss_bytes=1200, threads=2))


def test_monitor_interrupt_reconnect_restart(tmp_path, monkeypatch):
    clock = [0]
    monkeypatch.setattr(monitor, "KEEP", 3)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda n: clock.__setitem__(0, clock[0]+n))
    store = Journal(tmp_path)
    def get(path):
        if clock[0] == 1:
            raise OSError("private message")
        if path == "/health":
            row = health("other" if clock[0] >= 4 else "i")
            row["resources"]["cpu_us"] += clock[0]*500000
            return row
        assert path == "/event_stream/status?limit=0"
        return dict(latest_seq=5, retained=2, overwritten_total=3, subscriber_dropped_total=1,
                    subscribers=[{"queued": 4}])
    rows = []
    assert not monitor.monitor(store, "p", "a", "i", get, 60, 1, "idle", rows.append)
    assert len(rows) == 5 and rows[-1]["stop"]
    assert rows[1]["gap"] == "OSError" and "private" not in str(rows)
    assert "cpu_pct" not in rows[2] and rows[3]["cpu_pct"] == 50
    assert rows[3]["queued"] == 4
    assert monitor.history(store, "p", "a") == rows[-3:]
    assert not monitor.history(store, "p", "b")
    assert monitor.observe(lambda path: {}, "i")["gap"]
    responses = iter([health(), {}, health("changed")])
    assert monitor.observe(lambda path: next(responses), "i")["stop"]


@pytest.mark.parametrize("failure", [True, False])
def test_live_bound_replay_checkpoint(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks": []})
    monkeypatch.setattr(ui, "_main_instance", lambda p: "proc")
    monkeypatch.setattr(ui.device.client, "_serial", "dev")
    tree = dict(serial="dev", hierarchy_sha256="b"*64)
    monkeypatch.setattr(ui, "snapshot", lambda p: (tree, b"", None))
    sid = investigation.create("org.demo")["session_id"]
    store = Journal(tmp_path / ".studio")
    calls = []
    def shell(*args):
        calls.append(args)
        assert store.overview("org.demo", "dev")[-1]["state"] == "verify"
        if failure:
            raise TimeoutError()
    monkeypatch.setattr(ui.device, "shell", shell)
    def run():
        return ui.replay_ui_steps(sid, [{"action":"key", "key":"ENTER"}], True, False)
    result = run()
    assert result["ok"] != failure
    task = store.task("org.demo", "dev", "org.demo", "proc", "get", result["task_id"])
    assert task["state"] == ("verify" if failure else "done")
    if failure:
        assert not run()["ok"] and len(calls) == 1
    else:
        assert not task["receipts"][0]["receipt"]["business_result_verified"]


def test_expired_reader_reclaimed_but_unknown_effect_stays(task, monkeypatch):
    clock = [1]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    read = task("begin", task("create", steps=[step()], timeout_s=5))
    clock[0] = 7
    other = task("begin", task("create", steps=[step(True)], timeout_s=1), confirmed=True)
    assert task("get", read)["state"] == "expired"
    with pytest.raises(ValueError, match="stale"):
        task("finish", read, receipt={"ok": True})
    clock[0] = 10
    with pytest.raises(DeviceBusy):
        task("begin", task("create", steps=[step()]))
    assert task("get", other)["state"] == "verify"


@pytest.mark.parametrize("before,after,attempted,verified", [(0, 1, True, True), (0, 2, True, False),
                                                           (1, 2, False, False)])
def test_replay_business_counter(tmp_path, monkeypatch, before, after, attempted, verified):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks": []})
    monkeypatch.setattr(ui, "_main_instance", lambda p: "proc")
    monkeypatch.setattr(ui.device.client, "_serial", "dev")
    counts = iter([before, after])
    def snapshot(p):
        node = {"resource-id": "counter", "package": p, "password": False, "text": str(next(counts))}
        return dict(serial="dev", hierarchy_sha256="b"*64, nodes=[node]), b"", None
    monkeypatch.setattr(ui, "snapshot", snapshot)
    calls = []
    monkeypatch.setattr(ui.device, "shell", lambda *args: calls.append(args))
    sid = investigation.create("org.demo")["session_id"]
    steps = [dict(action="key", key="ENTER", counter=dict(resource_id="counter", before=0))]
    result = ui.replay_ui_steps(sid, steps, True, False)
    assert bool(calls) == attempted
    assert result["business_result_verified"] == result["ok"] == verified
    task = Journal(tmp_path / ".studio").overview("org.demo", "dev")[0]
    assert task["pending_verification"] == (attempted and not verified)
