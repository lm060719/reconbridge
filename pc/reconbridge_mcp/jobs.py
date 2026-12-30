"""Persistent queues for explicitly selected, read-only Android performance runs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time

from .journal import DeviceBusy, Journal
from . import performance


def identify(device, package, deadline, cancel):
    """Use the same instance fingerprint as a process-bound UI snapshot."""
    performance.validate_targets([device], package)

    def query(*args):
        return performance._query(device, args, deadline, cancel).strip()

    pid = query("pidof", package)
    if not re.fullmatch("[1-9][0-9]*", pid):
        raise ValueError("one main process required")
    boot = query("cat", "/proc/sys/kernel/random/boot_id")
    stat = query("cat", f"/proc/{pid}/stat")
    fields = stat.rpartition(") ")[2].split()
    if not re.fullmatch("[a-fA-F0-9-]{36}", boot) or len(fields) < 20 or not fields[19].isdigit():
        raise ValueError("process instance unavailable")
    return hashlib.sha256(f"{boot}|{pid}|{fields[19]}".encode()).hexdigest(), int(pid)


class Control:
    """Poll the durable revision during waits and interrupt this job's local ADB child."""
    def __init__(self, queue, job, stop):
        self.queue = queue
        self.job = job
        self.stop = stop

    def is_set(self):
        return self.stop.is_set() or self.queue.current(self.job)["revision"] != self.job["revision"]

    def wait(self, seconds):
        until = time.monotonic() + seconds
        while not self.is_set():
            remaining = until - time.monotonic()
            if remaining <= 0:
                return False
            self.stop.wait(min(.15, remaining))
        return True

    def run_query(self, args, *, timeout, capture_output, check):
        deadline = time.monotonic() + timeout
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                while True:
                    if self.is_set():
                        raise InterruptedError("queue control requested")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(args, timeout)
                    try:
                        out, err = child.communicate(timeout=min(.15, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
            result = subprocess.CompletedProcess(args, child.returncode, out, err)
            if check:
                result.check_returncode()
            return result


class Queue:
    def __init__(self, root):
        self.store = Journal(root)
        self.root = Path(root).resolve() / "jobs"
        self.root.mkdir(exist_ok=True)

    def enqueue(self, project, device, package, instance, rounds=3, window=2.0, timeout=600,
                retries=1, case_id="performance", device_type="unknown", transport="adb"):
        if device_type not in ("physical", "emulator", "unknown") or transport not in ("adb", "usb", "wireless_adb"):
            raise ValueError("expected device type and ADB transport")
        performance.validate_targets([device], package)
        if not isinstance(case_id, str) or not 1 <= len(case_id) <= 128:
            raise ValueError("case_id must contain 1 to 128 characters")
        if not re.fullmatch("[a-f0-9]{64}", instance or ""):
            raise ValueError("expected bound process fingerprint")
        if (type(rounds) is not int or not 1 <= rounds <= 30 or not .1 <= window <= 60
                or not 1 <= timeout <= 86400 or type(retries) is not int or not 0 <= retries <= 30):
            raise ValueError("invalid sampling budget")
        step = dict(effect=False, input_summary="Observe frame counters and memory",
                    expected="one performance report", window=window, case_id=case_id,
                    device_type=device_type, transport=transport)
        return self.store.task(project, device, package, instance, "create", sampling=True,
                               payload=dict(steps=[step] * rounds, budget=rounds + retries, timeout_s=timeout))

    def listing(self, project, device):
        return self.store.task(project, device, "-", "-", "queue", sampling=True)

    def update(self, job, action, **fields):
        return self.store.task(job["project_id"], job["device_id"], job["package"],
                               job["process_instance_id"], action, job["task_id"],
                               dict(revision=job["revision"], **fields), sampling=True)

    def current(self, job):
        return self.update(job, "get")

    def control(self, project, device, task_id, revision, action):
        job = next((j for j in self.listing(project, device) if j["task_id"] == task_id), None)
        if not job or revision != job["revision"]:
            raise ValueError("unknown job or stale revision")
        if action not in {"pause", "resume", "cancel"}:
            raise ValueError("unknown queue action")
        if action == "resume" and (job["budget"] <= 0 or time.time() >= job["deadline"]):
            return self.update(job, "expire")
        if action == "pause" and job["state"] == "reading":
            action = "interrupt_read"
        return self.update(job, action)

    def _attempt(self, job, stop):
        device, package = job["device_id"], job["package"]
        step = job["steps"][job["cursor"]]
        cancel = Control(self, job, stop)
        deadline = time.monotonic() + job["deadline"] - time.time()
        identity, pid = identify(device, package, deadline, cancel)
        if identity != job["process_instance_id"]:
            raise ValueError("process instance changed")
        folder = self.root / job["task_id"] / str(job["revision"])
        folder.mkdir(parents=True, exist_ok=False)
        result = performance._device(folder, device, package, None, 1, step["window"],
                                     deadline - time.monotonic(), step["case_id"], cancel)
        path = Path(result["report"])
        doc = json.loads(path.read_bytes())
        if not result["complete"] and not any(r.get("finished") for r in doc["runs"]):
            return {"ok": False, "issues": result["gaps"], "partial_report": str(path)}
        if identify(device, package, deadline, cancel) != (identity, pid):
            raise ValueError("process changed during sample")
        if any(event.get("pid") != pid for event in doc["events"]):
            raise ValueError("sample from different process")
        doc["session"].update(project_id=job["project_id"], process_instance_id=identity,
                              task_id=job["task_id"], transport=step.get("transport", "adb"),
                              device_type=step.get("device_type", "unknown"))
        for event in doc["events"]:
            event["process_instance_id"] = identity
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return {"ok": True, "report": str(path), "complete": result["complete"],
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def _step(self, job, stop):
        if job["budget"] <= 0 or time.time() >= job["deadline"]:
            return self.update(job, "expire")
        try:
            running = self.update(job, "begin")
        except ValueError:
            if time.time() >= job["deadline"]:
                return self.update(job, "expire")
            raise
        try:
            receipt = self._attempt(running, stop)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            receipt = {"ok": False, "reason": str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
        current = self.current(running)
        if current["revision"] != running["revision"]:
            return current
        return self.update(running, "finish", receipt=receipt)

    def _unclaimed(self, job):
        """List interrupted/uncommitted attempts without removing evidence."""
        root = self.root / job["task_id"]
        if not root.is_dir():
            return []
        committed = {Path(r["receipt"]["report"]).relative_to(root).parts[0]
                     for r in job["receipts"] if r["receipt"].get("ok")}
        return sorted(p.name for p in root.iterdir() if p.name.isdecimal() and p.name not in committed)

    def report(self, project, device, task_id):
        job = next((j for j in self.listing(project, device) if j["task_id"] == task_id), None)
        if job is None:
            raise ValueError("unknown sampling job")
        return self._report(job)

    def _report(self, job):
        project, device, task_id = job["project_id"], job["device_id"], job["task_id"]
        if not re.fullmatch("[0-9a-f]{32}", task_id):
            raise ValueError("invalid sampling job")
        doc = dict(schema_version=2, session={"device_id": device, "session_id": task_id,
                   "project_id": project, "package": job["package"], "task_id": task_id,
                   "process_instance_id": job["process_instance_id"]},
                   events=[], runs=[], gaps=[], complete=job["state"] == "done", state=job["state"])
        step = job["steps"][0]
        doc["session"].update(device_type=step.get("device_type", "unknown"), transport=step.get("transport", "adb"),
                              case_id=step["case_id"])
        for saved in job["receipts"]:
            receipt = saved["receipt"]
            index = saved["index"]
            if not receipt.get("ok"):
                doc["gaps"].append({"round": index, "reason": receipt.get("reason", "interrupted read"),
                                    "issues": receipt.get("issues", [])})
                continue
            path = Path(receipt["report"]).resolve()
            if not path.is_relative_to(self.root / task_id) or path.name != "report.json":
                raise ValueError("outside job directory")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != receipt["sha256"]:
                raise ValueError("sampling report changed")
            part = json.loads(data)
            if any(part["session"].get(k) != doc["session"][k] for k in
                   ("device_id", "package", "task_id", "project_id", "process_instance_id")):
                raise ValueError("sampling report owner changed")
            for key in ("model", "android", "abi", "version", "script", "case_id", "component_version"):
                value = part["session"].get(key)
                if doc["session"].setdefault(key, value) != value:
                    raise ValueError("sampling environment changed")
            doc["events"].extend(dict(event, round=index) for event in part["events"])
            doc["runs"].extend(dict(run, round=index) for run in part["runs"])
            doc["gaps"].extend(dict(gap, round=index) for gap in part["gaps"])
        doc["complete"] = doc["complete"] and not doc["gaps"]
        doc["pending_rounds"] = len(job["steps"]) - job["cursor"]
        doc["session"]["sampling"] = {key: job[key] for key in (
            "state", "revision", "cursor", "budget", "deadline", "created_at", "updated_at")}
        doc["session"]["sampling"]["rounds"] = len(job["steps"])
        doc["session"]["sampling"]["uncommitted_attempts"] = self._unclaimed(job)
        doc["session"]["pending"] = [{"round": i, "state": job["state"]}
                                    for i in range(job["cursor"], len(job["steps"]))]
        doc["session"]["report_ref"] = "sampling/" + task_id
        return doc

    def fleet(self, project, devices):
        """Inspect the selected devices without initiating a connection or replaying tasks."""
        from .review import compatibility_matrix
        performance.validate_devices(devices)
        result = []
        for device in devices:
            item = {"device_id": device, "tasks": self.store.overview(project, device), "reports": []}
            result.append(item)
            for task in self.listing(project, device):
                try:
                    report = self._report(task)
                    row, = compatibility_matrix([report])
                    row.pop("report_index")
                    row["state"] = report["state"]
                    row["pending_rounds"] = report["pending_rounds"]
                    item["reports"].append(row)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    item["reports"].append({"session_id": task["task_id"], "status": "unavailable",
                                            "error": type(exc).__name__})
        return result

    def _drain(self, project, device, stop):
        # The OS releases the write lock even after a worker process crashes.
        lock = self.root / (hashlib.sha256(device.encode()).hexdigest() + ".sqlite")
        with closing(sqlite3.connect(lock, timeout=0)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                return {"device_id": device, "state": "busy"}
            completed = []
            for queued in self.listing(project, device):
                job = self.current(queued)
                if job["state"] in ("done", "cancelled", "expired"):
                    continue
                if job["state"] == "reading":
                    # A vanished previous owner left a read without a receipt.
                    job = self.update(job, "interrupt_read")
                while job["state"] == "ready" and not stop.is_set():
                    try:
                        job = self._step(job, stop)
                    except DeviceBusy:
                        return {"device_id": device, "state": "busy", "jobs": completed}
                    except ValueError:
                        newer = self.current(job)
                        if newer["revision"] == job["revision"]:
                            raise
                        job = newer
                complete = (job["state"] == "done" and
                            all(r["receipt"].get("complete") is True for r in job["receipts"]))
                completed.append({"task_id": job["task_id"], "state": job["state"], "cursor": job["cursor"],
                                  "complete": complete, "uncommitted_attempts": self._unclaimed(job)})
                if stop.is_set():
                    break
            return {"device_id": device, "jobs": completed}

    def drain(self, project, devices):
        performance.validate_devices(devices)
        stop = threading.Event()
        with ThreadPoolExecutor(max_workers=len(devices)) as pool:
            jobs = [pool.submit(self._drain, project, d, stop) for d in devices]
            try:
                return [job.result() for job in jobs]
            except KeyboardInterrupt:
                stop.set()
                raise


def main(args):
    from .settings import settings
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["identify", "enqueue", "list", "pause", "resume",
                                           "cancel", "run", "report", "fleet"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--device", action="append", required=True)
    parser.add_argument("--package")
    parser.add_argument("--device-type", choices=["physical", "emulator", "unknown"], default="unknown")
    parser.add_argument("--transport", choices=["adb", "usb", "wireless_adb"], default="adb")
    parser.add_argument("--instance")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--window", type=float, default=2)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--case-id", default="performance")
    parser.add_argument("--task-id")
    parser.add_argument("--revision", type=int)
    parser.add_argument("--out", type=Path)
    opts = parser.parse_args(args)
    project, device = opts.project, opts.device[0]
    if opts.action not in ("run", "fleet") and len(opts.device) != 1:
        parser.error("select one device for this action")
    if opts.action in ("identify", "enqueue") and not opts.package:
        parser.error("--package required")
    queue = Queue(settings.workdir / ".studio")
    if opts.action == "identify":
        identity, pid = identify(device, opts.package, time.monotonic()+15, threading.Event())
        result = {"device_id": device, "pid": pid, "process_instance_id": identity}
    elif opts.action == "enqueue":
        result = queue.enqueue(project, device, opts.package, opts.instance, opts.rounds,
                               opts.window, opts.timeout, opts.retries, opts.case_id, opts.device_type, opts.transport)
    elif opts.action == "fleet":
        result = queue.fleet(project, opts.device)
    elif opts.action == "list":
        result = queue.listing(project, device)
    elif opts.action == "run":
        result = queue.drain(project, opts.device)
    elif opts.action == "report":
        result = queue.report(project, device, opts.task_id)
        if opts.out:
            with opts.out.open("x", encoding="utf-8") as output:
                json.dump(result, output, indent=2, ensure_ascii=False)
            result = {"report": str(opts.out), "complete": result["complete"]}
    else:
        result = queue.control(project, device, opts.task_id, opts.revision, opts.action)
    print(json.dumps(result, indent=2))
    if opts.action == "run" and any(d.get("state") == "busy" or
            any(not item["complete"] for item in d.get("jobs", [])) for d in result):
        return 1
    return 0
