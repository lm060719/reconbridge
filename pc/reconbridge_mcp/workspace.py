"""Local task management. Transports are explicitly supplied by trusted Python callers."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import math
import time
import uuid

from .journal import Journal, DeviceBusy
from .monitor import history, monitor


class Workspace:
    def __init__(self, root):
        self.store = Journal(root)

    def overview(self, project, device):
        return {"tasks": self.store.overview(project, device),
                "resources": history(self.store, project, device)}

    def watch(self, project, device, instance, get, emit, *, phase="idle", duration=60, interval=5):
        return monitor(self.store, project, device, instance, get, duration, interval, phase, emit)

    def checkpoint(self, project, device, package, instance, action, task_id=None, payload=None):
        return self.store.task(project, device, package, instance, action, task_id, payload)

    def observe(self, project, device, package, label, timeout, read):
        """Coordinate a single read. The observation ID cannot verify an application process."""
        return self._collect(project, device, package, label, timeout, read, False)

    def _collect(self, project, device, package, label, timeout, read, launch):
        session = "observation-" + uuid.uuid4().hex
        binding = (project, device, package, session)
        step = dict(input_summary=label, expected="local sampling report", effect=launch)
        task = self.checkpoint(*binding, "create", payload=dict(steps=[step], timeout_s=math.ceil(timeout)))
        def update(action, **params):
            return self.checkpoint(*binding, action, task["task_id"], dict(revision=task["revision"], **params))
        try:
            task = update("begin", confirmed=launch)
        except DeviceBusy:
            update("cancel")
            return dict(device_id=device, task_id=task["task_id"], complete=False, gaps=[{"reason": "device busy"}])
        try:
            result = read(lambda: self.checkpoint(*binding, "get", task["task_id"])["revision"] != task["revision"]) if launch else read()
            if result["device_id"] != device:
                raise ValueError("observation changed device")
            receipt = {"ok": bool(result["complete"]), "report": result["report"]}
            if launch:
                attempted = result["input_attempted"]
                uncertain = result["effect_unknown"]
                receipt.update(input_attempted=attempted, ok=attempted and not uncertain,
                               verified=not uncertain, no_effect=not attempted, effect_unknown=uncertain,
                               scope="launch acknowledgement only")
        except BaseException:
            if not launch:
                update("interrupt_read")
            raise
        try:
            update("finish", receipt=receipt)
        except ValueError:
            current = self.checkpoint(*binding, "get", task["task_id"])
            if current["revision"] == task["revision"]:
                raise
            result = dict(result, complete=False, gaps=[*result["gaps"], {"reason": "late observation discarded"}])
        return dict(result, task_id=task["task_id"])

    def batch(self, project, items, *, readers=None):
        """Run in order per device, parallel across devices. Never retry or dispatch effects."""
        if not isinstance(items, list) or not 1 <= len(items) <= 128 or not project:
            raise ValueError("expected project and 1..128 tasks")
        groups = {}
        seen = set()
        for index, item in enumerate(items):
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip()
                    for k in ("device", "package", "instance", "task_id", "action")):
                raise ValueError("task binding required")
            if item["action"] not in ("pause", "resume", "cancel", "recover", "expire", "read"):
                raise ValueError("unsupported batch action")
            if item["action"] == "read" and not readers:
                raise ValueError("local read adapter required")
            if type(item.get("revision")) is not int or item["task_id"] in seen:
                raise ValueError("distinct tasks and integer revisions required")
            seen.add(item["task_id"])
            groups.setdefault(item["device"], []).append((index, item))
        if len(groups) > 8:
            raise ValueError("at most eight devices")
        results = [None] * len(items)

        def process(group):
            for index, item in group:
                binding = (project, item["device"], item["package"], item["instance"])
                def update(action, **kw):
                    return self.checkpoint(*binding, action, item["task_id"], kw)
                try:
                    if item["action"] == "read":
                        task = update("get")
                        if task["state"] != "ready" or task["revision"] != item["revision"]:
                            raise ValueError("not ready or stale revision")
                        step = task["steps"][task["cursor"]]
                        reader = readers.get(step.get("reader"))
                        if step["effect"] or not callable(reader):
                            raise ValueError("registered read-only step required")
                        started = update("begin", revision=item["revision"])
                        try:
                            ref = reader(*binding, started["deadline"])
                            if not isinstance(ref, str) or not 1 <= len(ref) <= 512:
                                raise ValueError("expected bounded evidence reference")
                            receipt = {"ok": True, "ref": ref}
                        except Exception as exc:
                            receipt = {"ok": False, "stage": "read", "error_code": "READ_FAILED",
                                       "message": type(exc).__name__}
                        if time.time() >= started["deadline"]:
                            task = update("recover", revision=started["revision"])
                            receipt = {"ok": False}
                        else:
                            task = update("finish", revision=started["revision"], receipt=receipt)
                    else:
                        task = update(item["action"], revision=item["revision"])
                    results[index] = {"ok": item["action"] != "read" or receipt["ok"],
                                      "task_id": task["task_id"], "device": item["device"],
                                      "revision": task["revision"], "state": task["state"],
                                      "effects": task["effects"], "cleanup": task["cleanup"],
                                      "pending_verification": task["state"] == "verify" or
                                                              bool(task.get("pending_verification"))}
                except (ValueError, TypeError, sqlite3.Error) as exc:
                    results[index] = {"ok": False, "task_id": item["task_id"], "device": item["device"],
                                      "error_code": "DEVICE_BUSY" if isinstance(exc, DeviceBusy) else "TASK_REJECTED",
                                      "message": str(exc) if isinstance(exc, ValueError) else type(exc).__name__}

        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            list(pool.map(process, groups.values()))
        return results
