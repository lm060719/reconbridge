"""Regenerate the synthetic scheduling example using Android TracePacket wire fixtures."""
from pathlib import Path
import json
import sys
import tempfile
from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pc"))
from reconbridge_mcp.sdk import with_trace


def sample():
    trace = Trace()
    trace.packet.add().process_tree.processes.add(pid=41, cmdline=["org.example.demo"])
    track = trace.packet.add().track_descriptor
    track.uuid = 5
    track.thread.pid = track.thread.tid = 41
    for name, start, duration in (("lock_wait", 3, 7), ("io_wait", 14, 4)):
        begin = trace.packet.add(timestamp=start * 1_000_000).track_event
        begin.track_uuid, begin.type, begin.name = 5, 1, name
        end = trace.packet.add(timestamp=(start+duration) * 1_000_000).track_event
        end.track_uuid, end.type = 5, 2
    for i, delay in enumerate([2, 5, 12, 3, 1], 1):
        start = i * 20_000_000
        # Android FrameTimeline (packet 76), ActualSurfaceFrameStart (4).
        state = 4 if i == 3 else 1
        wire = bytes([0xe2, 4, 12, 34, 10, 8, i, 16, i, 24, i, 32, 41, 48, state])
        trace.packet.add(timestamp=start).MergeFromString(wire)
        display = bytes([0xe2, 4, 10, 18, 8, 8, i+10, 16, i, 24, 9, 32, state])
        trace.packet.add(timestamp=start + 15_000_000).MergeFromString(display)
        wake = trace.packet.add().ftrace_events
        wake.cpu = 0
        wake.event.add(timestamp=start).sched_waking.pid = 41
        run = trace.packet.add().ftrace_events
        run.cpu = 1
        run.event.add(timestamp=start + delay * 1_000_000).sched_switch.next_pid = 41
    session = dict(package="org.example.demo", device_id="synthetic-A", session_id="trace-example",
                   model="Synthetic", version="1", case_id="synthetic-scheduler")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "sample.trace"
        source.write_bytes(trace.SerializeToString())
        return with_trace({"session": session}, source, 41)


if __name__ == "__main__":
    path = ROOT / "pc/samples/studio/scheduling.json"
    path.write_text(json.dumps(sample(), indent=2) + "\n", encoding="utf-8")
