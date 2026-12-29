"""Session-owned artifact directories shared by UI, tracing and reports."""
from __future__ import annotations
from contextlib import closing
import hashlib
import sqlite3
import stat
import json
import secrets
import time
from pathlib import Path
from . import investigation
from .journal import Journal
from .settings import settings


def create(session_id: str, kind: str) -> tuple[dict, Path]:
    state = investigation.load(session_id)
    folder = investigation._session_path(session_id).with_suffix(".workflow") / secrets.token_hex(8)
    folder.mkdir(parents=True, exist_ok=False)
    record = {"artifact_id": folder.name, "session_id": session_id, "package": state["package"],
              "kind": kind, "created_at": int(time.time() * 1000), "files": {}}
    return record, folder


def _usage(root: Path) -> int:
    total = 0
    for folder in root.iterdir():
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            continue
        for entry in folder.iterdir():
            info = entry.lstat()
            if entry.name != "record.json" and stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def write(record: dict, folder: Path, name: str, data: bytes) -> bool:
    """Charge session attachments under the same lock used for quota updates."""
    if not name or Path(name).name != name or name in ("..", "record.json"):
        raise ValueError("invalid attachment name")
    path = folder / name
    db_path = settings.workdir / ".studio" / "review.sqlite"

    def save():
        with path.open("xb") as output:
            output.write(data)
        return True

    if not db_path.is_file():
        return save()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        budget = Journal.context(record, db).get("attachment_budget_bytes")
        if budget is not None:
            used = _usage(folder.parent)
            if used + len(data) > budget:
                record["attachments_complete"] = False
                record.setdefault("skipped_attachments", []).append({
                    "name": name, "reason": "attachment_budget_bytes", "bytes": len(data),
                    "used": used, "limit": budget, "at": time.time_ns() // 1_000_000})
                return False
        return save()


def write_json(record, folder, name, value, indent=None):
    return write(record, folder, name, json.dumps(value, ensure_ascii=False, indent=indent).encode())


def finish(record: dict, folder: Path) -> dict:
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.name != "record.json":
            record["files"][path.name] = {"bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    record["attachment_bytes"] = sum(item["bytes"] for item in record["files"].values())
    tmp = folder / ".record.tmp"
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(folder / "record.json")
    return {**record, "artifact_dir": str(folder)}
