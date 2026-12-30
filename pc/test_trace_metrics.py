"""Offline Android wire fixtures. Never contacts a device or launches an external decoder."""
import json

import pytest

from reconbridge_mcp import imports, review, studio

Trace = pytest.importorskip("perfetto.protos.perfetto.trace.perfetto_trace_pb2").Trace


def frame(trace, cookie, present=4, pid=41, ts=1000):
    # TracePacket field 76, actual_surface_frame_start field 4, single-byte fixture values.
    raw = bytes([0xe2, 0x04, 10, 0x22, 8, 8, cookie, 16, 1, 32, pid, 48, present])
    trace.packet.add(timestamp=ts).MergeFromString(raw)


def schedule(trace, wake=1_000_000, run=5_000_000):
    # Deliberately record the second CPU first.
    b = trace.packet.add().ftrace_events
    b.cpu = 2
    b.event.add(timestamp=run).sched_switch.next_pid = 41
    a = trace.packet.add().ftrace_events
    a.cpu = 0
    a.event.add(timestamp=wake).sched_waking.pid = 41
    return a, b


def analyze(tmp_path, trace):
    path = tmp_path / "sample.trace"
    path.write_bytes(trace.SerializeToString())
    doc = review.migrate({"session": {"package": "org.demo"}})
    imports.attach_trace(doc, path, 41)
    return doc


def test_surface_and_cpu_wakeup(tmp_path):
    trace = Trace()
    frame(trace, 1)
    frame(trace, 2, 1)
    frame(trace, 3, 4, pid=42)
    schedule(trace)
    doc = analyze(tmp_path, trace)
    result = review.review(doc)
    run = result["runs"][0]
    assert run["dropped_surface_frames"] == 1 and run["trace_summary"]["surface_count"] == 2
    assert run["main_wakeup_max_ms"] == run["main_wakeup_median_ms"] == 4
    assert result["performance"]["dropped_frames"]["median"] is None
    assert result["performance"]["main_wait_ms"]["median"] is None
    assert not result["gaps"]
    by_id = {e["event_id"]: e for e in doc["events"]}
    assert [by_id[i]["cpu"] for i in run["refs"]["main_wakeup_max_ms"]] == [0, 2]
    assert review.review(result) == result
    with pytest.raises(ValueError, match="already attached"):
        imports.attach_trace(doc, tmp_path / "sample.trace", 41)


def test_compact_arrays(tmp_path):
    trace = Trace()
    packet = trace.packet.add().ftrace_events
    packet.cpu = 1
    sched = packet.compact_sched
    sched.waking_timestamp.extend([1_000_000, 9_000_000, 1_000_000])
    sched.waking_pid.extend([41, 41, 42])
    sched.switch_timestamp.extend([3_000_000, 4_000_000, 10_000_000])
    sched.switch_next_pid.extend([41, 99, 41])
    run = analyze(tmp_path, trace)["runs"][0]
    assert run["main_wakeup_median_ms"] == 4.5
    assert run["main_wakeup_max_ms"] == 7
    assert len(run["refs"]["main_wakeup_median_ms"]) == 4
    assert "dropped_surface_frames" not in run


@pytest.mark.parametrize("case", ["loss", "clocks", "truncated", "repeat", "unfinished"])
def test_bad_scheduler_preserves_explicit_frames(tmp_path, case):
    trace = Trace()
    frame(trace, 1, 1)
    a, b = schedule(trace)
    if case == "loss":
        a.lost_events = True
    elif case == "clocks":
        a.ftrace_clock = 3
    elif case == "truncated":
        a.compact_sched.waking_pid.append(41)
    elif case == "repeat":
        a.event.add(timestamp=2_000_000).sched_waking.pid = 41
    else:
        b.ClearField("event")
    doc = analyze(tmp_path, trace)
    assert doc["gaps"]
    run = doc["runs"][0]
    assert run["dropped_surface_frames"] == 0
    assert "main_wakeup_max_ms" not in run


@pytest.mark.parametrize("case", ["duplicate", "unknown"])
def test_bad_surface_preserves_waits(tmp_path, case):
    trace = Trace()
    schedule(trace)
    frame(trace, 1)
    frame(trace, 1 if case == "duplicate" else 2, 5 if case == "unknown" else 4)
    run = analyze(tmp_path, trace)["runs"][0]
    assert "dropped_surface_frames" not in run
    assert run["main_wakeup_max_ms"] == 4


def test_pid_reuse_and_wrong_package(tmp_path):
    trace = Trace()
    schedule(trace)
    frame(trace, 1)
    for t in (100, 200):
        trace.packet.add().process_tree.processes.add(pid=41, process_start_from_boot=t, cmdline=["org.demo"])
    doc = analyze(tmp_path, trace)
    assert not doc["runs"][0]["ok"] and doc["gaps"]
    trace.packet.add().process_tree.processes.add(pid=41, cmdline=["org.other"])
    with pytest.raises(ValueError, match="package"):
        analyze(tmp_path, trace)


def test_compare_cli(tmp_path):
    source = tmp_path / "input.json"
    source.write_text('{"session":{"package":"org.demo"}}')
    paths = []
    for i in (1, 4):
        trace = Trace()
        frame(trace, 1, i)
        schedule(trace)
        path = tmp_path / f"{i}.trace"
        path.write_bytes(trace.SerializeToString())
        paths.append(str(path))
    out = tmp_path / "diff.json"
    studio.main([str(source), "--trace", paths[0], "--pid", "41", "--compare", str(source),
                 "--compare-trace", paths[1], "--compare-pid", "41", "--out", str(out)])
    diff = json.loads(out.read_bytes())
    assert [r["performance"]["dropped_surface_frames"]["median"] for r in diff["reports"]] == [0, 1]
    assert diff["median_delta"] == {}


def test_multiple_rounds_in_one_comparison(tmp_path):
    source = tmp_path / "input.json"
    source.write_text(json.dumps({"session":dict(package="org.demo", device_id="a", model="demo",
                 android="17", abi="arm64", component_version="1", script="sample", case_id="case")}))
    args = [str(source), "--compare", str(source)]
    for candidate in (False, True):
        prefix = "--compare-" if candidate else "--"
        for i in range(3):
            trace = Trace()
            schedule(trace, run=(7 if candidate else 4)*1_000_000+i)
            frame(trace, i+1, 4 if candidate else 1)
            path = tmp_path / f"{candidate}-{i}.trace"
            path.write_bytes(trace.SerializeToString())
            args.extend([prefix+"trace",str(path),prefix+"pid","41"])
    out = tmp_path / "diff.json"
    studio.main([*args, "--out", str(out)])
    result = json.loads(out.read_bytes())
    assert result["median_delta"]["dropped_surface_frames"] == 1
    assert result["median_delta"]["main_wakeup_max_ms"] == pytest.approx(3)
    assert result["reports"][0]["performance"]["main_wakeup_max_ms"]["n"] == 3


def test_event_budget_blocks_aggregate(tmp_path):
    from reconbridge_mcp.trace_metrics import summarize
    trace = Trace()
    frame(trace, 1, 1)
    frame(trace, 2)
    path = tmp_path / "trace"
    path.write_bytes(trace.SerializeToString())
    events, gaps = imports.import_trace(path, 41, limit=1)
    assert not summarize(events, gaps)["ok"]


def test_compression_and_state_scoping(tmp_path):
    import zlib
    nested = Trace()
    frame(nested, 1, 4)
    schedule(nested)
    track = nested.packet.add().track_descriptor
    track.uuid = 1
    track.thread.pid = 41
    seq = nested.packet.add(trusted_packet_sequence_id=1)
    seq.interned_data.event_names.add(iid=3, name="ready")
    for sequence, reset in ((1, False), (2, False), (1, True)):
        p = nested.packet.add(trusted_packet_sequence_id=sequence, incremental_state_cleared=reset, timestamp=1)
        p.track_event.track_uuid = 1
        p.track_event.name_iid = 3
    trace = Trace()
    trace.packet.add(compressed_packets=zlib.compress(nested.SerializeToString()))
    doc = analyze(tmp_path, trace)
    assert doc["runs"][0]["dropped_surface_frames"] == 1
    assert sum(e["kind"] == "ready" for e in doc["events"]) == 1
    assert doc["gaps"][0]["count"] == 2


def test_corrupt_compressed_chunk(tmp_path):
    trace = Trace()
    frame(trace, 1, 4)
    trace.packet.add(compressed_packets=b"invalid")
    doc = analyze(tmp_path, trace)
    assert "dropped_surface_frames" not in doc["runs"][0]
    assert doc["gaps"][0]["reason"] == "compressed packets not decoded"


def test_ftrace_clock_pairs_and_independent_boot_domains(tmp_path):
    trace = Trace()
    a, b = schedule(trace)
    for bundle in (a, b):
        bundle.ftrace_clock = 4
        bundle.ftrace_timestamp = 9000000
        bundle.boot_timestamp = 9200000
    frame(trace, 1, ts=1500000)
    doc = analyze(tmp_path, trace)
    assert doc["events"][0]["boot_ns"] == 5200000
    assert doc["events"][0]["timestamp"] == 5000000
    assert doc["events"][0]["offset_spread_ns"] == 0
    doc["events"].append(dict(doc["events"][0], trace_id="other"))
    doc["events"].append(dict(doc["events"][0], device_id="other-device"))
    groups = review.review(doc)["aligned_timelines"]
    assert len(groups) == 3 and groups[0]["ordered_indices"] == [1, 2, 0]
    assert "≈4.000 ms" in studio.render(doc)


def test_missing_zstd_decoder(tmp_path, monkeypatch):
    def missing(*args):
        raise ImportError

    trace = Trace()
    frame(trace, 1)
    trace.packet.add(zstd_compressed_packets=b"x")
    monkeypatch.setattr(imports, "_zstd_frame", missing)
    doc = analyze(tmp_path, trace)
    assert doc["gaps"][0]["reason"] == "Zstandard decoder unavailable"
    assert "dropped_surface_frames" not in doc["runs"][0]


def test_zstd_integrity_and_shared_limit(tmp_path, monkeypatch):
    from collections import Counter
    import zlib
    try:
        from compression import zstd
    except ImportError:
        zstd = pytest.importorskip("backports.zstd")
    inner = Trace()
    frame(inner, 1)
    schedule(inner)
    payload = inner.SerializeToString()
    compressed = zstd.compress(payload)
    trace = Trace()
    trace.packet.add(zstd_compressed_packets=compressed)
    run = analyze(tmp_path, trace)["runs"][0]
    assert run["main_wakeup_max_ms"] == 4 and run["dropped_surface_frames"] == 1
    nested = trace
    for level in range(2, 6):
        wrapper = Trace()
        wrapper.packet.add(compressed_packets=zlib.compress(nested.SerializeToString()))
        nested = wrapper
        doc = analyze(tmp_path, nested)
        if level <= 4:
            assert doc["runs"][0]["main_wakeup_max_ms"] == 4
        else:
            assert doc["gaps"]
    for bad in (compressed[:-1], compressed + compressed, b"invalid"):
        broken = Trace()
        frame(broken, 1)
        broken.packet.add(zstd_compressed_packets=bad)
        doc = analyze(tmp_path, broken)
        assert doc["gaps"] and "dropped_surface_frames" not in doc["runs"][0]
    trace.packet.add(compressed_packets=zlib.compress(payload))
    monkeypatch.setattr(imports, "MAX_TRACE", len(payload) * 2 - 1)
    with pytest.raises(ValueError, match="expanded trace"):
        list(imports._trace_packets(trace, Counter()))


@pytest.mark.parametrize("case", ["paired", "missing", "duplicate"])
def test_display_frame_links(tmp_path, case):
    trace = Trace()
    for _ in range({"paired": 1, "missing": 0, "duplicate": 2}[case]):
        trace.packet.add(timestamp=30).MergeFromString(bytes([226,4,10,18,8,8,9,16,7,24,3,32,4]))
    for i in (1, 2):
        trace.packet.add(timestamp=i).MergeFromString(bytes([226,4,12,34,10,8,i,16,i,24,7,32,41,48,1]))
    doc = analyze(tmp_path, trace)
    run = doc["runs"][0]
    assert run["dropped_surface_frames"] == 0
    if case == "paired":
        assert run["dropped_display_frames"] == 1
        assert doc["events"][-1]["pid"] == 3
        assert run["refs"]["dropped_display_frames"] == [doc["events"][-1]["event_id"]]
    else:
        assert "dropped_display_frames" not in run


def test_annotated_waits(tmp_path):
    trace = Trace()
    track = trace.packet.add().track_descriptor
    track.thread.pid = track.thread.tid = 41
    track.uuid = 1
    for ms, kind, name in [(1,1,"lock_wait"),(2,1,"inner"),(3,2,""),(9,2,""),(10,1,"io_wait")]:
        event = trace.packet.add(timestamp=ms*1000000).track_event
        event.track_uuid, event.type, event.name = 1, kind, name
    doc = analyze(tmp_path, trace)
    run = doc["runs"][0]
    assert run["main_lock_wait_max_ms"] == 8 and "main_io_wait_max_ms" not in run
    assert len(run["refs"]["main_lock_wait_max_ms"]) == 2
    assert "主线程锁等待峰值" in studio.render(doc)
    track.thread.tid = 42
    assert not analyze(tmp_path, trace).get("runs")


@pytest.mark.parametrize("mode", ["io", "unknown", "duplicate", "lost", "runnable"])
def test_unannotated_main_thread_sleep(tmp_path, mode):
    trace = Trace()
    bundle = trace.packet.add().ftrace_events
    out = bundle.event.add(timestamp=1_000_000).sched_switch
    out.prev_pid, out.prev_state = 41, 0 if mode == "runnable" else 2
    for _ in range(2 if mode == "duplicate" else 1):
        reason = bundle.event.add(timestamp=4_000_000).sched_blocked_reason
        reason.pid, reason.io_wait = 41, int(mode != "unknown")
    bundle.event.add(timestamp=9_000_000).sched_waking.pid = 41
    bundle.event.add(timestamp=12_000_000).sched_switch.next_pid = 41
    bundle.lost_events = mode == "lost"
    run = analyze(tmp_path, trace)["runs"][0]
    assert "main_lock_wait_max_ms" not in run
    if mode == "io":
        assert run["kernel_io_wait_max_ms"] == 8 and run["main_wakeup_max_ms"] == 3
        assert len(run["refs"]["kernel_io_wait_max_ms"]) == 3
    else:
        assert "kernel_io_wait_max_ms" not in run
        assert run.get("unclassified_sleep_max_ms") == (8 if mode in ("unknown","duplicate") else None)
