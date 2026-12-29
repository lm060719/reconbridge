"""Repeatable offline workload. No ADB, attached devices or external services."""
import gc
import json
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pc"))
from reconbridge_mcp.review import review
from reconbridge_mcp.journal import Journal


def measure():
    fixtures = ROOT / "pc/samples/studio"
    ok, gap = [json.loads((fixtures / f"{k}.json").read_bytes()) for k in ("complete", "gap")]
    tracemalloc.start()
    rows = []
    for stage in ("idle", "steady", "burst", "gap_reopen", "cleanup"):
        gc.collect()
        tracemalloc.reset_peak()
        wall, cpu = time.perf_counter(), time.process_time()
        count = gaps = size = 0
        if stage == "idle":
            time.sleep(.2)
        elif stage == "steady":
            for _ in range(200):
                count += review(ok)["resources"]["events"]
        elif stage == "burst":
            count = review(dict(ok, events=ok["events"] * 2500))["resources"]["events"]
        elif stage == "gap_reopen":
            with tempfile.TemporaryDirectory() as folder:
                Journal(folder).index(ok)
                assert Journal(folder).history(ok["session"]["package"])
                gaps = len(review(gap)["gaps"])
                size = sum(f.stat().st_size for f in Path(folder).iterdir())
            assert not Path(folder).exists()
        else:
            gc.collect()
        current, peak = tracemalloc.get_traced_memory()
        rows.append(dict(stage=stage, events=count, gaps=gaps, storage_bytes=size,
                         wall_ms=round((time.perf_counter()-wall)*1000, 2),
                         cpu_ms=round((time.process_time()-cpu)*1000, 2),
                         python_bytes=current, peak_python_bytes=peak))
    tracemalloc.stop()
    return rows


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))

