"""Bounded performance runs for explicitly selected Android test applications."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from .sampling import parse_memory


def parse_launch(text, package):
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key in {"Activity", "Status", "LaunchState", "TotalTime"}:
            if key in fields:
                raise ValueError("ambiguous launch receipt")
            fields[key] = value.strip()
    if fields.get("Status") != "ok" or not fields.get("Activity", "").startswith(package + "/"):
        raise ValueError("launch not acknowledged for requested package")
    state = fields.get("LaunchState", "").lower()
    if state not in {"cold", "warm", "hot"} or not re.fullmatch(r"[0-9]+", fields.get("TotalTime", "")):
        raise ValueError("launch state or total time unavailable")
    return {"launch_state": state, state + "_start_ms": int(fields["TotalTime"])}


def parse_frames(text, package):
    sections = re.split(r"(?m)^\s*\*\* Graphics info for pid (\d+) \[([^\]]+)\] \*\*", text)
    matches = [(int(pid), block) for pid, name, block in zip(sections[1::3], sections[2::3], sections[3::3])
               if name == package]
    if len(matches) != 1:
        raise ValueError("one main process required for gfxinfo")
    pid, block = matches[0]
    counters = {"pid": pid}
    for key, label in (("since_ns", "Stats since"), ("frames", "Total frames rendered"),
                       ("janky", "Janky frames")):
        values = re.findall(r"(?m)^[ \t]*" + label + r":[ \t]*(\d+)(?:ns)?\b", block)
        if len(values) != 1:
            raise ValueError("missing or ambiguous " + label)
        counters[key] = int(values[0])
    if counters["janky"] > counters["frames"]:
        raise ValueError("invalid frame counters")
    return counters


def frame_delta(start, end):
    if (start["pid"], start["since_ns"]) != (end["pid"], end["since_ns"]):
        raise ValueError("process or graphics statistics restarted")
    count = end["frames"] - start["frames"]
    janky = end["janky"] - start["janky"]
    if count <= 0 or not 0 <= janky <= count:
        raise ValueError("empty or inconsistent frame window")
    return {"rendered_frames": count, "janky_frames": janky, "jank_pct": 100 * janky / count}


def _query(serial, args, deadline, cancel):
    if cancel.is_set():
        raise InterruptedError("cancelled")
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("deadline")
    runner = getattr(cancel, "run_query", subprocess.run)
    result = runner(["adb", "-s", serial, "shell", *args], capture_output=True,
                            check=True, timeout=min(left, 20 if args[0] == "am" else 5))
    if cancel.is_set():
        raise InterruptedError("cancelled")
    if time.monotonic() >= deadline:
        raise TimeoutError("deadline")
    return result.stdout.decode("utf-8", "replace")


def _device(root, serial, package, activity, rounds, window, timeout, case_id, cancel, revoked=None):
    directory = root / hashlib.sha256(serial.encode()).hexdigest()[:24]
    directory.mkdir()
    path = directory / "report.json"
    deadline = time.monotonic() + timeout
    session = dict(session_id=uuid.uuid4().hex, package=package, device_id=serial,
                   transport="adb", created_at=time.time_ns() // 1_000_000, case_id=case_id,
                   component_version="android-performance/1",
                   script=f"memory-gfxinfo-v1/{activity or 'observe'}/{window:g}s")
    report = dict(schema_version=2, session=session, events=[], gaps=[], runs=[], complete=False,
                  requested_rounds=rounds, window_s=window, scope="Android performance samples")
    stage = "environment"
    expected_pid = None

    def query(*args):
        return _query(serial, args, deadline, cancel)

    def save():
        session["updated_at"] = time.time_ns() // 1_000_000
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def event(kind, fields):
        ref = f'{session["session_id"]}-{len(report["events"])}'
        report["events"].append(dict(fields, source="Android", kind=kind, event_id=ref,
                                     clock="host_ms", timestamp=time.time_ns() // 1_000_000,
                                     device_id=serial, round=len(report["runs"]) - 1))
        return ref

    def frames(label, index):
        nonlocal expected_pid
        try:
            sample = parse_frames(query("dumpsys", "gfxinfo", package), package)
        except ValueError as exc:
            report["gaps"].append(dict(round=index, stage=label, reason=str(exc)))
            return None, None
        if expected_pid is not None and expected_pid != sample["pid"]:
            raise ValueError("main process changed")
        expected_pid = sample["pid"]
        return sample, event(label, sample)

    save()
    try:
        for key, prop in (("model", "ro.product.model"), ("android", "ro.build.version.release"),
                          ("abi", "ro.product.cpu.abi")):
            session[key] = query("getprop", prop).strip()[:128] or None
        packages = query("pm", "list", "packages", "--show-versioncode", package)
        found = re.findall(r"(?m)^package:" + re.escape(package) + r"\s+versionCode:(\d+)\s*$", packages)
        if len(found) != 1:
            raise ValueError("package version unavailable")
        session["version"] = found[0]
        save()
        for index in range(rounds):
            if cancel.is_set() or (revoked and revoked()):
                raise InterruptedError("cancelled")
            run = {"ok": False, "refs": {}, "round": index}
            report["runs"].append(run)
            if activity:
                if time.monotonic() >= deadline:
                    raise TimeoutError("deadline")
                stage = "launch"
                # Persist uncertainty before dispatch. Neither error nor restart triggers a retry.
                run.update(input_attempted=True, effect_unknown=True)
                save()
                if revoked and revoked():
                    run.update(input_attempted=False, effect_unknown=False)
                    raise InterruptedError("cancelled")
                receipt = parse_launch(query("am", "start", "-W", "-n", package + "/" + activity), package)
                run.update(receipt, effect_unknown=False)
                run["refs"][receipt["launch_state"] + "_start_ms"] = event("launch", receipt)
                run["ok"] = True
                save()
            stage = "frames_before"
            start, before = frames(stage, index)
            save()
            stage = "window"
            if cancel.wait(min(window, max(0, deadline - time.monotonic()))):
                raise InterruptedError("cancelled")
            if start:
                stage = "frames_after"
                end, after = frames(stage, index)
                if end:
                    try:
                        frame_values = frame_delta(start, end)
                    except ValueError as exc:
                        report["gaps"].append(dict(round=index, reason=str(exc), stage=stage))
                    else:
                        run.update(frame_values, ok=True)
                        for key in frame_values:
                            run["refs"][key] = [before, after]
                save()
            stage = "memory"
            memory = parse_memory(query("dumpsys", "meminfo", package), package)
            if expected_pid is not None and memory["pid"] != expected_pid:
                raise ValueError("process changed before memory sample")
            expected_pid = memory["pid"]
            ref = event("meminfo", memory)
            for key in ("java_mb", "native_mb", "pss_mib", "rss_mib"):
                if key in memory:
                    run[key] = memory[key]
                    run["refs"][key] = ref
            run.update(ok=True, finished=True)
            save()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        if report["runs"] and not report["runs"][-1].get("finished"):
            report["runs"][-1]["interrupted"] = True
        reason = str(exc) if isinstance(exc, (ValueError, InterruptedError, TimeoutError)) else type(exc).__name__
        report["gaps"].append(dict(stage=stage, reason=reason, completed_rounds=sum(
            bool(r.get("finished")) for r in report["runs"])))
    if report["gaps"]:
        report["skipped_rounds"] = list(range(len(report["runs"]), rounds))
    report["complete"] = not report["gaps"] and len(report["runs"]) == rounds
    save()
    return {"device_id": serial, "report": str(path), "complete": report["complete"],
            "gaps": report["gaps"],
            "input_attempted": any(r.get("input_attempted") for r in report["runs"]),
            "effect_unknown": any(r.get("effect_unknown") for r in report["runs"])}


def validate_devices(devices):
    if not 1 <= len(devices) <= 8 or len(set(devices)) != len(devices):
        raise ValueError("select 1 to 8 distinct devices")
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", d) for d in devices):
        raise ValueError("explicit ADB serials required")


def validate_targets(devices, package):
    validate_devices(devices)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package):
        raise ValueError("invalid package")


def sample(devices, package, out, *, activity=None, rounds=1, window=2.0, timeout=60,
           case_id="performance", cancel=None, workspace=None):
    validate_targets(devices, package)
    if activity is not None and not re.fullmatch(r"\.?[A-Za-z_][A-Za-z0-9_.]*", activity):
        raise ValueError("invalid activity")
    if type(rounds) is not int or not 1 <= rounds <= 30 or not .1 <= window <= 60 or not 1 <= timeout <= 600:
        raise ValueError("invalid budget")
    root = Path(out) / uuid.uuid4().hex
    root.mkdir(parents=True)
    cancel = cancel or threading.Event()
    def one(serial):
        def collect(revoked=None):
            return _device(root, serial, package, activity, rounds, window, timeout, case_id, cancel, revoked)
        if workspace is not None:
            return workspace._collect(package, serial, package, "performance", timeout, collect, bool(activity))
        return collect()
    with ThreadPoolExecutor(max_workers=len(devices)) as pool:
        jobs = [pool.submit(one, serial) for serial in devices]
        try:
            return [job.result() for job in jobs]
        except KeyboardInterrupt:
            cancel.set()
            raise


def main(args):
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", action="append", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--launch-activity", help="Explicitly launch this activity once per requested round")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--window", type=float, default=2)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--case-id", default="performance")
    opts = parser.parse_args(args)
    from .settings import settings
    from .workspace import Workspace
    results = sample(opts.device, opts.package, opts.out, activity=opts.launch_activity,
                     workspace=Workspace(settings.workdir / ".studio"),
                     rounds=opts.rounds, window=opts.window, timeout=opts.timeout, case_id=opts.case_id)
    print(json.dumps(results, indent=2))
    return 0 if all(r["complete"] for r in results) else 1
