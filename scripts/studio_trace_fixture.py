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
    for i, delay in enumerate([2, 5, 12, 3, 1], 1):
        start = i * 20_000_000
        # Android FrameTimeline (packet 76), ActualSurfaceFrameStart (4).
        state = 4 if i == 3 else 1
        wire = bytes([0xe2, 4, 10, 34, 8, 8, i, 16, i, 32, 41, 48, state])
        trace.packet.add(timestamp=start).MergeFromString(wire)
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
