import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from reconbridge_mcp import imports, studio, review


def test_dashboard_links_and_escape():
    reports = [dict(session={"package": "<img>", "session_id": str(i)},
                    artifacts=[{"kind": "UI", "ok": False}]) for i in range(3)]
    page = studio.dashboard(reports)
    assert "<img>" not in page
    ids = re.findall(' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert set(re.findall('href="#([^"]+)"', page)) <= set(ids)
    assert "s2-r0" in ids


def test_trace_clock_loss_budget_and_rss(tmp_path):
    trace = pytest.importorskip("perfetto.protos.perfetto.trace.perfetto_trace_pb2").Trace()
    clocks = trace.packet.add().clock_snapshot.clocks
    clocks.add(clock_id=3, timestamp=100)
    clocks.add(clock_id=6, timestamp=150)
    descriptor = trace.packet.add().track_descriptor
    descriptor.uuid = 12
    descriptor.thread.pid = 41
    descriptor.thread.tid = 99
    packet = trace.packet.add(timestamp=200, timestamp_clock_id=3)
    packet.track_event.track_uuid = 12
    packet.track_event.name = "frame"
    packet = trace.packet.add(timestamp=300, previous_packet_dropped=1)
    packet.process_stats.processes.add(pid=41, vm_rss_kb=2048)
    packet.process_stats.processes.add(pid=2, vm_rss_kb=9000)
    trace.packet.add().ftrace_events.event.add(timestamp=310, pid=41).print.buf = "B|41|secret"
    path = tmp_path / "trace"
    path.write_bytes(trace.SerializeToString())
    events, gaps = imports.import_trace(path, 41)
    assert len(events) == 3 and events[0]["boot_ns"] == 250
    assert "secret" not in json.dumps(events)
    assert events[2]["boot_ns"] == 310 and events[2]["alignment_method"] == "boot clock"
    assert gaps[0]["reason"] == "producer reported packet loss"
    assert imports.import_trace(path, 41, 1)[1][-1]["count"] == 2
    assert not imports.import_trace(path, 888)[0]
    source = tmp_path / "input.json"
    source.write_text('{"session": {}}')
    out = tmp_path / "review.json"
    studio.main([str(source), "--trace", str(path), "--pid", "41", "--out", str(out)])
    report = json.loads(out.read_bytes())
    assert report["sampled_peak_rss"]["rss_mib"] == 2 and report["integrity"] == "partial"


def test_apk_changes(tmp_path, monkeypatch):
    exe = tmp_path / "aapt2.exe"
    exe.touch()
    def dump(args, **kw):
        assert kw["check"] and kw["timeout"] == 30
        version = Path(args[-1]).stem
        badging = f"package: name='org.demo' versionCode='{version}' versionName='v{version}'"
        return SimpleNamespace(stdout=(badging + f"\nuses-permission: name='permission{version}'").encode())
    monkeypatch.setattr(imports.subprocess, "run", dump)
    docs = []
    for version in ["1", "2"]:
        path = tmp_path / (version + ".apk")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("res/demo", version)
            z.writestr("lib/example.so", version)
        doc = {}
        imports.add_apk(doc, path, exe)
        docs.append(doc)
    changes = review.compare(*docs)["changes"]
    assert changes["resources"]["modified"] == ["res/demo"]
    assert changes["dependencies"]["modified"] == ["lib/example.so"]
    assert changes["permissions"]["removed"] == ["permission1"]
    with pytest.raises(ValueError):
        imports.add_apk({"session": {"package": "org.other"}}, path, exe)


def test_incident_scope(tmp_path):
    log = tmp_path / "events.txt"
    log.write_text("I am_crash: [0,1,org.demo,secret]\nI am_anr( 22): [0,2,org.demo:worker,secret]\n"
                   "I am_crash: [0,1,org.demo.other,secret]")
    result = imports.incident_summary(log, "org.demo")
    assert result["counts"] == {"am_crash": 1, "am_anr": 1}
    assert "secret" not in str(result)
