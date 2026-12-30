"""Exercise the queue through a simulated Android transport only."""
import json
from pathlib import Path
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from reconbridge_mcp import jobs, performance, review


@pytest.fixture
def fake(tmp_path, monkeypatch):
    calls = []
    counters = {}
    options = {"calls": calls, "epoch": "10"}
    def query(serial, args, deadline, cancel):
        calls.append((serial, args))
        if serial == options.get("offline"):
            raise subprocess.CalledProcessError(1, "adb")
        if args[0] == "pidof":
            return "45"
        if args[0] == "cat":
            return "a"*36 if "boot_id" in args[1] else "45 (demo) S " + "0 "*18 + options["epoch"]
        if args[0] == "getprop":
            return "test"
        if args[0] == "pm":
            return "package:org.demo versionCode:1"
        assert args[0] == "dumpsys"
        if args[1] == "gfxinfo":
            count = counters.get(serial, 0) + 1
            counters[serial] = count
            if options.get("barrier") and count == 1:
                options["barrier"].wait(timeout=3)
            if options.get("started"):
                options["started"].set()
            if count == options.get("fail"):
                raise subprocess.TimeoutExpired("adb", 1)
            return ("** Graphics info for pid 45 [org.demo] **\nStats since: 100ns\n"
                    f"Total frames rendered: {10*count}\nJanky frames: {count}")
        assert args[1] == "meminfo"
        return "** MEMINFO in pid 45 [org.demo] **\nTOTAL RSS: 4096"
    monkeypatch.setattr(performance, "_query", query)
    options["instance"] = jobs.identify("a", "org.demo", 0, None)[0]
    calls.clear()
    return jobs.Queue(tmp_path), options


def add(fake, device="a", **kw):
    queue, options = fake
    return queue.enqueue("test", device, "org.demo", options["instance"],
                         **{"rounds": 1, "window": .1, **kw})


def control(queue, job, action):
    return queue.control("test", job["device_id"], job["task_id"], job["revision"], action)


def test_fifo_and_concurrent_devices(fake):
    queue, opts = fake
    a1, a2, b = add(fake), add(fake), add(fake, "b")
    opts["barrier"] = threading.Barrier(2)
    queue.drain("test", ["a", "b"])
    assert all(queue.current(j)["state"] == "done" for j in [a1, a2, b])
    assert [j["task_id"] for j in queue.listing("test", "a")] == [a1["task_id"], a2["task_id"]]
    assert not any(args[0] == "am" for _, args in opts["calls"])
    assert queue.report("test", "b", b["task_id"])["complete"]
    with pytest.raises(ValueError):
        queue.report("test", "a", b["task_id"])


def test_resume_keeps_completed_read_and_checks_hash(fake, tmp_path):
    queue, opts = fake
    j = add(fake, rounds=2)
    opts["fail"] = 3
    queue.drain("test", ["a"])
    queue = jobs.Queue(tmp_path)
    paused = queue.current(j)
    assert paused["state"] == "paused" and paused["cursor"] == 1
    first = paused["receipts"][0]
    control(queue, paused, "resume")
    queue.drain("test", ["a"])
    done = queue.current(j)
    assert done["state"] == "done" and done["receipts"][0] == first
    report = queue.report("test", "a", j["task_id"])
    assert len(report["runs"]) == 2 and report["gaps"]
    assert review.review(report)["performance"]["rss_mib"]["n"] == 2
    Path(first["receipt"]["report"]).write_bytes(b"{}")
    with pytest.raises(ValueError, match="changed"):
        queue.report("test", "a", j["task_id"])


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_live_control_and_device_lock(fake, tmp_path, action):
    queue, opts = fake
    j = add(fake, window=10)
    opts["started"] = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(queue.drain, "test", ["a"])
        assert opts["started"].wait(3)
        other = jobs.Queue(tmp_path)
        assert other.drain("test", ["a"])[0]["state"] == "busy"
        with pytest.raises(ValueError, match="stale"):
            control(other, j, action)
        control(other, other.current(j), action)
        pending.result(timeout=3)
    assert queue.current(j)["state"] == ("paused" if action == "pause" else "cancelled")
    assert not any("meminfo" in args for _, args in opts["calls"])
    report = queue.report("test", "a", j["task_id"])
    assert report["session"]["sampling"]["uncommitted_attempts"] == ["2"]


def test_restart_blocks_and_abandoned_read(fake):
    queue, opts = fake
    job = add(fake)
    queue.update(job, "begin")
    queue.drain("test", ["a"])
    assert not opts["calls"]
    paused = queue.current(job)
    assert paused["state"] == "paused"
    control(queue, paused, "resume")
    opts["epoch"] = "11"
    queue.drain("test", ["a"])
    assert not any(args[0] == "dumpsys" for _, args in opts["calls"])
    assert queue.current(job)["receipts"][-1]["receipt"]["reason"] == "process instance changed"


def test_disconnection_and_budget(fake):
    queue, opts = fake
    a, b = add(fake, retries=0), add(fake, "b")
    opts["offline"] = "a"
    queue.drain("test", ["a", "b"])
    assert queue.current(b)["state"] == "done"
    control(queue, queue.current(a), "resume")
    queue.drain("test", ["a"])
    assert queue.current(a)["state"] == "expired"
    assert sum(serial == "a" for serial, _ in opts["calls"]) == 1


@pytest.mark.asyncio
async def test_mcp_and_cli_share_state(fake, monkeypatch, tmp_path):
    from reconbridge_mcp import profiles, studio
    from reconbridge_mcp.settings import settings
    from reconbridge_mcp.stdio import StreamSafeFastMCP
    monkeypatch.setattr(settings, "workdir", tmp_path)
    monkeypatch.setenv("RECONBRIDGE_PROFILE", "standard")
    server = StreamSafeFastMCP("queue")
    profiles.configure(server)
    call = server._tool_manager.call_tool
    args = {"project":"test", "device":"a"}
    job = await call("sampling_queue", dict(args, action="enqueue", package="org.demo",
                      instance=fake[1]["instance"], rounds=1, window=.1))
    assert not fake[1]["calls"]
    assert jobs.main(["run", "--project", "test", "--device", "a"]) == 0
    args["task_id"] = job["task_id"]
    result = await call("sampling_queue", dict(args, action="report"))
    assert result["complete"] and "已完成 1 / 1" in studio.render(result)
    index = await call("sampling_queue", dict(args, action="index"))
    assert index["rounds"] == 1 and index["baseline"]["rss_mib"] == 4
    out = tmp_path / "snapshot.json"
    assert jobs.main(["report", "--project", "test", "--device", "a",
                      "--task-id", job["task_id"], "--out", str(out)]) == 0
    assert json.loads(out.read_bytes()) == result


def test_in_flight_child_stops_on_cancel(fake):
    import sys
    import time
    queue, _ = fake
    job = queue.update(add(fake), "begin")
    ctrl = jobs.Control(queue, job, threading.Event())
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(ctrl.run_query, [sys.executable, "-c", "import time;time.sleep(15)"],
                             timeout=10, capture_output=True, check=True)
        time.sleep(.15)
        control(queue, job, "cancel")
        with pytest.raises(InterruptedError):
            result.result(timeout=3)


def test_done_with_partial_frames_is_not_complete(fake, monkeypatch):
    queue, opts = fake
    job = add(fake)
    original = performance._query
    def query(serial, args, deadline, cancel):
        if "gfxinfo" in args:
            return "unsupported"
        return original(serial, args, deadline, cancel)
    monkeypatch.setattr(performance, "_query", query)
    result = queue.drain("test", ["a"])[0]["jobs"][0]
    assert result["state"] == "done" and not result["complete"]
    doc = queue.report("test", "a", job["task_id"])
    assert not doc["complete"] and review.review(doc)["performance"]["rss_mib"]["median"] == 4


def test_cancelled_job_does_not_poison_next_run(fake):
    queue, _ = fake
    first = add(fake)
    control(queue, first, "cancel")
    second = add(fake)
    jobs_run = queue.drain("test", ["a"])[0]["jobs"]
    assert [j["task_id"] for j in jobs_run] == [second["task_id"]]
    assert jobs_run[0]["complete"] and queue.current(first)["state"] == "cancelled"
    assert queue.drain("test", ["a"])[0]["jobs"] == []


def test_fleet_disconnect_reconnect_and_damaged_report(fake):
    queue, options = fake
    a = add(fake, device_type="physical", transport="usb")
    b = add(fake, "b", device_type="emulator", transport="wireless_adb")
    options["offline"] = "a"
    queue.drain("test", ["a", "b"])
    first, second = queue.fleet("test", ["a", "b"])
    assert first["reports"][0]["state"] == "paused"
    assert first["reports"][0]["transport"] == "usb"
    assert second["reports"][0]["state"] == "done"
    assert second["reports"][0]["device_type"] == "emulator"
    options.pop("offline")
    options["calls"].clear()
    control(queue, queue.current(a), "resume")
    queue.drain("test", ["a", "b"])
    assert {d for d, _ in options["calls"]} == {"a"}
    assert queue.current(a)["state"] == "done"
    Path(queue.current(b)["receipts"][0]["receipt"]["report"]).write_bytes(b"broken")
    second, first = queue.fleet("test", ["b", "a"])
    assert second["reports"][0]["status"] == "unavailable"
    assert first["reports"][0]["device_id"] == "a" and first["reports"][0]["valid"] == 1
    with pytest.raises(ValueError):
        add(fake, transport="wifi")
