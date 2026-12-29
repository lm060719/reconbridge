"""Local checkpoint journal. No device I/O or automatic dispatch."""
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from .review import migrate, ENV, performance, measured_rounds


class Journal:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "review.sqlite"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY, kind, project, device, ref, body)")
            db.execute("CREATE INDEX IF NOT EXISTS lookup ON journal(kind,project,device,ref)")

    def append(self, db, kind, project, device, ref, body):
        db.execute("INSERT INTO journal(kind,project,device,ref,body) VALUES(?,?,?,?,?)",
                   (kind, project, device, ref, json.dumps(body, allow_nan=False)))

    def annotate(self, report, metadata):
        """Append analyst-supplied context separately from the immutable session."""
        allowed = set(ENV) | {"project_id", "version", "device_type", "transport", "components",
                              "process_instance_id", "report_ref", "pending", "retention_days",
                              "runs", "conclusions", "apk", "attachment_budget_bytes"}
        if set(metadata) - allowed:
            raise ValueError("unknown annotation fields")
        for key in ("attachment_budget_bytes", "retention_days"):
            if key in metadata and (type(metadata[key]) is not int or metadata[key] < 0):
                raise ValueError(f"{key} must be a nonnegative integer")
        s = report["session"]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = self.context(s, db)
            for key in ("device_id", "project_id", "process_instance_id", "version"):
                bound = s.get(key) or previous.get(key)
                if bound and metadata.get(key, bound) != bound:
                    raise ValueError("session ownership or version changed")
            combined = {**previous, **metadata}
            if not isinstance(combined.get("runs", []), list) or not all(
                    isinstance(r, dict) and type(r.get("ok")) is bool and
                    isinstance(r.get("missing", []), list) for r in combined.get("runs", [])):
                raise ValueError("each round requires a boolean ok result")
            if not isinstance(combined.get("apk", {}), dict):
                raise ValueError("expected APK metadata")
            updated = self.merge(report, combined)
            measured_rounds(migrate(updated))
            self.append(db, "context", s["package"], combined.get("device_id"), s["session_id"], combined)
        return updated

    @staticmethod
    def merge(report, context):
        merged = dict(report, session={**report["session"], **context})
        for field in ("runs", "conclusions", "apk"):
            if field in context:
                merged[field] = context[field]
        if context:
            merged["analyst_fields"] = sorted(context)
        return merged

    @staticmethod
    def context(session, db):
        row = db.execute("SELECT body FROM journal WHERE kind='context' AND project=? AND ref=? ORDER BY id DESC LIMIT 1",
                         (session["package"], session["session_id"])).fetchone()
        return json.loads(row[0]) if row else {}

    @classmethod
    def enrich(cls, root, report):
        path = Path(root) / "review.sqlite"
        if not path.is_file():
            return report
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return cls.merge(report, cls.context(report["session"], db))

    def index(self, report):
        d = migrate(report)
        s = d["session"]
        project = s.get("project_id") or s["package"]
        summary = {k: s.get(k) for k in (*ENV, "version", "package", "session_id",
                                         "transport", "device_type", "report_ref", "pending")}
        summary["conclusions"] = d["conclusions"]
        summary["rounds"] = len(d.get("runs", []))
        summary["failures"] = sum(r.get("ok") is False or bool(r.get("interrupted")) for r in d.get("runs", []))
        summary["evidence_ids"] = list(s.get("evidence_graph", {}).get("nodes", {}))
        summary["baseline"] = {k: v["median"] for k, v in performance(measured_rounds(d)).items()
                               if v["n"]}
        summary["indexed_at"] = time.time()
        with closing(sqlite3.connect(self.path)) as db, db:
            self.append(db, "session", project, s.get("device_id"), s["session_id"], summary)
        return summary

    def history(self, project, version=None):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT body FROM journal WHERE kind='session' AND project=? ORDER BY id DESC", (project,))
            result = [json.loads(row[0]) for row in rows]
        for session in result:
            for item in session["conclusions"]:
                item["needs_recheck"] = version is None or (item.get("version") or session["version"]) != version
        return result

    def task(self, project, device, package, instance, action, task_id=None, payload=None,
             *, sampling=False):
        if not all((project, device, package, instance)):
            raise ValueError("explicit project, device, package and process instance required")
        kind = "sampling" if sampling else "task"
        payload = payload or {}
        now = time.time()
        with closing(sqlite3.connect(self.path)) as db, db:
            if action not in ("get", "queue"):
                db.execute("BEGIN IMMEDIATE")
            if action == "queue":
                rows = db.execute("""SELECT body FROM journal WHERE id IN
                                  (SELECT MAX(id) FROM journal WHERE kind=? AND project=?
                                   AND device=? GROUP BY ref) ORDER BY id""", (kind, project, device))
                return sorted((json.loads(row[0]) for row in rows),
                              key=lambda t: t.get("created_at", t["updated_at"]))
            if action == "create":
                steps = payload["steps"]
                if not steps or len(steps) > 100 or any(type(s.get("effect")) is not bool
                        or not s.get("input_summary") or not s.get("expected") for s in steps):
                    raise ValueError("1..100 explicit step descriptions required")
                for step in steps:
                    expected_hash = step.get("expected_hierarchy_sha256")
                    if expected_hash is not None and not re.fullmatch("[a-f0-9]{64}", expected_hash):
                        raise ValueError("invalid expected hierarchy fingerprint")
                task_id = uuid.uuid4().hex
                task = dict(task_id=task_id, project_id=project, device_id=device, package=package, created_at=now,
                            process_instance_id=instance, state="ready", cursor=0,
                            deadline=now + int(payload.get("timeout_s", 3600)),
                            budget=int(payload.get("budget", len(steps))), steps=steps,
                            receipts=[], effects=[], cleanup=payload.get("cleanup", []))
            else:
                row = db.execute("""SELECT body FROM journal WHERE kind=? AND project=?
                                   AND device=? AND ref=? ORDER BY id DESC LIMIT 1""",
                                 (kind, project, device, task_id)).fetchone()
                if row is None:
                    raise ValueError("unknown task for project and device")
                task = json.loads(row[0])
                if task["package"] != package or task["process_instance_id"] != instance:
                    raise ValueError("ownership changed")
                if action == "get":
                    return task
                if task["revision"] != payload.get("revision"):
                    raise ValueError("stale task revision")
                self.transition(task, action, payload, now)
            task["revision"] = task.get("revision", 0) + 1
            task["updated_at"] = now
            self.append(db, kind, project, device, task_id, task)
            return task

    @staticmethod
    def transition(t, action, data, now):
        state = t["state"]
        if state in ("cancelled", "done", "expired"):
            raise ValueError("terminal task")
        i = t["cursor"]
        effect = t["steps"][i]["effect"]
        if action == "cancel":
            t["pending_verification"] = state == "verify"
            t["state"] = "cancelled"
        elif action == "expire" and state in ("ready", "paused") and (now >= t["deadline"] or t["budget"] <= 0):
            t["state"] = "expired"
        elif action == "interrupt_read" and state == "reading":
            t["receipts"].append(dict(index=i, at=now, receipt={"ok": False, "interrupted": True}))
            t["state"] = "paused"
        elif action == "pause" and state == "ready":
            t["state"] = "paused"
        elif action == "resume" and state == "paused":
            t["state"] = "ready"
        elif action == "begin" and state == "ready":
            if now >= t["deadline"] or t["budget"] <= 0:
                raise ValueError("deadline or budget exhausted")
            if effect and data.get("confirmed") is not True:
                raise ValueError("manual approval required")
            t["began_at"] = now
            t["budget"] -= 1
            # Persist uncertainty BEFORE the caller attempts an external effect.
            t["state"] = "verify" if effect else "reading"
        elif action == "verify_snapshot" and state == "verify":
            expected = t["steps"][i].get("expected_hierarchy_sha256")
            snapshot = data["snapshot"]
            if not expected or snapshot.get("serial") != t["device_id"] or snapshot.get("package") != t["package"]:
                raise ValueError("unbound verification or different target")
            if snapshot.get("process_instance_id") != t["process_instance_id"]:
                raise ValueError("process instance mismatch")
            if not t["began_at"] * 1000 < snapshot["created_at"] <= now * 1000:
                raise ValueError("stale snapshot")
            match = snapshot.get("hierarchy_sha256") == expected
            receipt = {"ok": match, "verified": match, "effect_unknown": not match,
                       "artifact_id": snapshot["artifact_id"], "scope": "visible hierarchy only"}
            Journal.transition(t, "finish", {"receipt": receipt}, now)
        elif action == "finish" and state in ("reading", "verify"):
            receipt = data["receipt"]
            t["receipts"].append(dict(index=i, at=now, receipt=receipt))
            if effect and (receipt.get("verified") is not True or receipt.get("effect_unknown")
                           or receipt.get("ok") is not True and receipt.get("no_effect") is not True):
                return
            if receipt.get("ok") is not True:
                t["state"] = "paused"
                return
            if effect:
                t["effects"].append(i)
            t["cursor"] += 1
            t["state"] = "done" if t["cursor"] == len(t["steps"]) else "ready"
        else:
            raise ValueError("invalid transition or unresolved effect")
