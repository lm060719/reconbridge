"""Serial-pinned Android memory sampling. No discovery, fallback device or retries."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid


def parse_memory(text, package):
    matches = re.findall(r"\*\* MEMINFO in pid (\d+) \[([^\]]+)\] \*\*", text)
    if not matches or sum(name == package for _, name in matches) != 1:
        raise ValueError("unexpected or missing main process")
    blocks = re.split(r"(?=\*\* MEMINFO in pid )", text)
    text = next(block for block in blocks if block.startswith("** MEMINFO") and f"[{package}] **" in block)
    sample = {"pid": int(next(pid for pid, name in matches if name == package))}
    for key, label in (("java_mb", "Java Heap"), ("native_mb", "Native Heap"),
                       ("pss_mib", "TOTAL PSS"), ("rss_mib", "TOTAL RSS")):
        match = re.search(r"\b" + label + r":\s*(\d+)\b", text)
        if match:
            sample[key] = int(match.group(1)) / 1024
    if len(sample) == 1:
        raise ValueError("no supported memory measurements")
    return sample


def read_memory(serial, package, timeout):
    result = subprocess.run(["adb", "-s", serial, "shell", "dumpsys", "meminfo", package],
                            capture_output=True, timeout=timeout, check=True)
    return parse_memory(result.stdout.decode("utf-8", "replace"), package)


def sample_devices(devices, package, out, *, count=3, interval=1, timeout=60, cancel=None):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package):
        raise ValueError("invalid package name")
    if not 1 <= len(devices) <= 8 or len(set(devices)) != len(devices):
        raise ValueError("select 1 to 8 distinct devices")
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", d) for d in devices):
        raise ValueError("explicit ADB serials required")
    if not 1 <= count <= 120 or not .1 <= interval <= 60 or not 1 <= timeout <= 600:
        raise ValueError("invalid sampling budget")
    cancel = cancel or threading.Event()
    root = Path(out) / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=False)

    def worker(serial):
        session_id = uuid.uuid4().hex
        directory = root / hashlib.sha256(serial.encode()).hexdigest()[:24]
        directory.mkdir()
        session = dict(session_id=session_id, package=package, device_id=serial,
                       transport="adb", created_at=time.time_ns() // 1_000_000)
        report = dict(schema_version=2, session=session, events=[], gaps=[], complete=False,
                      scope="host-observed dumpsys meminfo samples", requested=count,
                      interval_s=interval, timeout_s=timeout, runs=[])
        path = directory / "report.json"
        deadline = time.monotonic() + timeout
        expected_pid = None

        def save():
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
            temp.replace(path)

        save()
        for index in range(count):
            try:
                remaining = deadline - time.monotonic()
                if cancel.is_set():
                    reason = "cancelled"
                elif remaining <= 0:
                    reason = "deadline"
                else:
                    sample = read_memory(serial, package, min(remaining, 5))
                    if cancel.is_set():
                        reason = "cancelled"
                    elif time.monotonic() >= deadline:
                        reason = "deadline"
                    elif expected_pid is not None and expected_pid != sample["pid"]:
                        reason = "process changed"
                    else:
                        expected_pid = sample["pid"]
                        event = dict(sample, source="Android", kind="meminfo", clock="host_ms",
                                     timestamp=time.time_ns() // 1_000_000,
                                     event_id=f"{session_id}-{index}", device_id=serial)
                        report["events"].append(event)
                        save()
                        if index + 1 < count:
                            cancel.wait(min(interval, max(0, deadline - time.monotonic())))
                        continue
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                reason = type(exc).__name__
            report["gaps"].append({"reason": reason, "first_missing": index, "last_missing": count - 1})
            break
        report["complete"] = len(report["events"]) == count
        run = {"ok": report["complete"], "complete": report["complete"]}
        rss = [e for e in report["events"] if "rss_mib" in e]
        if len(rss) == count:
            peak = max(rss, key=lambda e: e["rss_mib"])
            run.update(peak_memory_mb=peak["rss_mib"], event_id=peak["event_id"])
        report["runs"].append(run)
        save()
        return {"device_id": serial, "report": str(path), "complete": report["complete"],
                "samples": len(report["events"]), "gaps": report["gaps"]}

    with ThreadPoolExecutor(max_workers=len(devices)) as pool:
        futures = [pool.submit(worker, device) for device in devices]
        try:
            return [future.result() for future in futures]
        except KeyboardInterrupt:
            cancel.set()
            raise


def main(args):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", action="append", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--timeout", type=float, default=60)
    opts = parser.parse_args(args)
    from .settings import settings
    from .workspace import Workspace
    from .performance import validate_targets
    validate_targets(opts.device, opts.package)
    workspace = Workspace(settings.workdir / ".studio")
    stop = threading.Event()
    def one(serial):
        return workspace.observe(opts.package, serial, opts.package, "memory", opts.timeout,
            lambda: sample_devices([serial], opts.package, opts.out, count=opts.count,
                                   interval=opts.interval, timeout=opts.timeout, cancel=stop)[0])
    with ThreadPoolExecutor(max_workers=len(opts.device)) as pool:
        try:
            results = list(pool.map(one, opts.device))
        except KeyboardInterrupt:
            stop.set()
            raise
    print(json.dumps(results, indent=2))
    return 0 if all(item["complete"] for item in results) else 1
