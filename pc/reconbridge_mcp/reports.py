"""Offline investigation reports and sanitized, bounded support bundles."""
from __future__ import annotations
import hashlib
import json
import os
import re
import secrets
import stat
import zipfile
from itertools import islice
from pathlib import Path
from . import investigation, external, studio
from .settings import settings
from .client import client

SENSITIVE = re.compile(r"token|password|passwd|secret|authorization|cookie|api.?key|credential", re.I)
CONTENT_KEYS = {"text", "content-desc", "args", "ret", "value", "this", "fields", "paths", "note", "payload", "command"}
FILE_LIMIT = 2 * 1024 * 1024
BUNDLE_LIMIT = 16 * 1024 * 1024
SCAN_LIMIT = 500


def redact(value, key: str = ""):
    if SENSITIVE.search(key) or key.lower() in CONTENT_KEYS:
        return "[redacted]"
    if isinstance(value, dict): return {str(k): redact(v, str(k)) for k,v in value.items()}
    if isinstance(value, list): return [redact(v) for v in value]
    if isinstance(value, str):
        for token in (settings.token, getattr(client,"_token","")):
            if token: value = value.replace(token, "[redacted]")
        value = re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[redacted]", value)
        value = re.sub(r"(?i)((?:token|password|secret|api_key)=)[^\s&\"']+", r"\1[redacted]", value)
        return value
    return value


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _scan_evidence(base: Path, omissions: list) -> tuple[list[Path], dict[Path, set[str]]]:
    """Retain complete directory listings to distinguish missing files from unscanned ones."""
    files, listings = [], {}
    pending = [base]
    scanned = 0
    while pending:
        directory = pending.pop()
        try:
            if _is_link(directory.lstat()):
                omissions.append({"path": directory.name, "reason": "symlink directory"})
                continue
            names = set()
            with os.scandir(directory) as entries:
                for entry in entries:
                    if scanned >= SCAN_LIMIT:
                        omissions.append({"path": base.name, "reason": "file scan budget"})
                        return files, listings
                    scanned += 1
                    names.add(entry.name)
                    path = Path(entry.path)
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        omissions.append({"path": entry.name, "reason": "entry unavailable"})
                        continue
                    if _is_link(info):
                        omissions.append({"path": entry.name, "reason": "symlink/outside session"})
                    elif stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif stat.S_ISREG(info.st_mode):
                        files.append(path)
            listings[directory] = names
        except FileNotFoundError:
            if directory != base:
                omissions.append({"path": directory.name, "reason": "directory missing"})
        except OSError:
            omissions.append({"path": directory.name, "reason": "directory unavailable"})
    return files, listings


def collect(session_id: str) -> tuple[dict, dict[str, bytes]]:
    state = investigation.load(session_id)
    files: dict[str, bytes] = {}
    records, omissions = [], []
    total = 0
    workflow = investigation._session_path(session_id).with_suffix(".workflow")
    events = investigation._session_path(session_id).with_suffix(".events")
    for base in (workflow, events):
        root = base.parent.resolve() / base.name
        candidates, listings = _scan_evidence(base, omissions)
        if base == workflow:
            for directory, names in listings.items():
                if directory.parent == base and re.fullmatch("[a-f0-9]{16}", directory.name) and "record.json" not in names:
                    omissions.append({"path": directory.name, "reason": "workflow pending or interrupted"})
        for path in candidates:
            if path.suffix not in {".json", ".jsonl"}:
                omissions.append({"path": path.name, "reason": "raw/binary excluded"}); continue
            try:
                info = path.lstat()
                if _is_link(info) or not stat.S_ISREG(info.st_mode) or path.resolve() != root / path.relative_to(base):
                    omissions.append({"path": path.name, "reason": "symlink/outside session"}); continue
                if len(files) >= 100 or info.st_size > FILE_LIMIT or total + info.st_size > BUNDLE_LIMIT:
                    omissions.append({"path": path.name, "reason": "bundle size budget"}); continue
                with path.open("rb") as source:
                    raw = source.read(FILE_LIMIT + 1)
                if len(raw) > FILE_LIMIT:
                    omissions.append({"path": path.name, "reason": "file size budget"}); continue
                data = raw.decode("utf-8")
                parsed = [json.loads(line) for line in data.splitlines() if line.strip()] if path.suffix == ".jsonl" else json.loads(data)
                if path.name == "record.json":
                    if not isinstance(parsed, dict):
                        raise ValueError("invalid workflow record")
                    declared = parsed.get("files")
                    names = listings.get(path.parent)
                    if isinstance(declared, dict) and names is not None:
                        for filename in islice(declared, SCAN_LIMIT):
                            if Path(filename).name == filename and filename not in names:
                                omissions.append({"path": filename, "reason": "recorded attachment missing",
                                                  "record": path.relative_to(base).as_posix()})
                        if len(declared) > SCAN_LIMIT:
                            omissions.append({"path": path.name, "reason": "attachment reference scan budget"})
                sanitized = redact(parsed)
                content = json.dumps(sanitized, ensure_ascii=False, indent=2).encode()
                if len(content) > FILE_LIMIT or total + len(content) > BUNDLE_LIMIT:
                    omissions.append({"path":path.name,"reason":"serialized bundle size budget"}); continue
                name = f"{base.suffix[1:]}/{path.relative_to(base).as_posix()}"
                files[name] = content; total += len(content)
                if path.name == "record.json": records.append(sanitized)
            except (ValueError, OSError, RecursionError) as exc:
                omissions.append({"path": path.name, "reason": str(exc)[:200]})
    document = {"schema_version":1, "session":redact(state), "toolchain":redact(external.toolchain_status()),
        "artifacts": records, "omissions": omissions, "complete": None,
        "scope": "offline stored evidence; not a fresh device diagnosis", "upstream_loss":"unknown",
        "redaction": "structured secrets and captured payload fields removed; raw XML/screenshots/traces/APKs excluded; free text may still contain identifying information"}
    return document, files


def _share(session_id, sensitive_fields, exclude_attachments, exclude):
    from .journal import Journal
    document, files = collect(session_id)
    document = Journal.enrich(settings.workdir / ".studio", document)
    keys = {k.casefold() for k in sensitive_fields or []}
    excluded = set(exclude or [])

    def clean(obj):
        if isinstance(obj, dict):
            return {k: "[redacted]" if k.casefold() in keys else clean(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [clean(v) for v in obj]
        return obj

    document.update(events=[], gaps=[], artifacts=[])
    retained_bytes = 0
    selected = {}
    for name, content in files.items():
        if name in excluded:
            document["omissions"].append({"path": name, "reason": "excluded by user"})
            continue
        item = json.loads(content)
        if name.startswith("workflow/") and name.endswith("/record.json"):
            document["artifacts"].append(item)
        elif not exclude_attachments and name.endswith("-events.json") and isinstance(item, dict):
            document["events"].extend(x for x in item.get("events", []) if isinstance(x, dict))
        elif not exclude_attachments and name.startswith("events/"):
            if name.endswith(".jsonl") and isinstance(item, list):
                document["events"].extend(x for x in item if isinstance(x, dict))
            elif isinstance(item, dict):
                document.setdefault("windows", []).append(item)
                document["gaps"].extend(item.get("issues") or [])
        if not exclude_attachments:
            encoded = json.dumps(clean(item), ensure_ascii=False, indent=2).encode()
            if len(encoded) > FILE_LIMIT or retained_bytes + len(encoded) > BUNDLE_LIMIT:
                document["omissions"].append({"path": name, "reason": "filtered attachment size budget"})
                continue
            retained_bytes += len(encoded)
            selected[name] = encoded
    if exclude_attachments and files:
        document["omissions"].append({"reason": "attachments excluded by user"})
    document["attachment_bytes"] = sum(map(len, selected.values()))
    for key in ("runs", "conclusions", "apk"):
        if key in document["session"]:
            document[key] = document["session"][key]
    filtered = clean(document)
    # Preserve container types when excluding a complete section.
    for field in ("artifacts", "events", "gaps", "windows", "omissions", "runs", "conclusions"):
        if field in keys:
            filtered[field] = []
    if "conclusions" in filtered and keys.intersection({"status", "evidence_ids", "verified_conditions"}):
        filtered["conclusions"] = []
    if "session" in keys:
        filtered["session"] = {}
    if "evidence_graph" in keys:
        filtered["session"]["evidence_graph"] = {}
    if "receipts" in keys:
        for item in filtered["artifacts"]:
            item.pop("receipts", None)
    return filtered, selected


def cleanup_preview(session_id: str) -> dict:
    """Size known local storage classes. No deletion or device operations."""
    path = investigation._session_path(session_id)
    issues = []
    groups = {"original_evidence": [path], "exports": [], "shared_rebuildable_cache": []}
    for suffix in (".events", ".workflow", ".call-scenarios", ".reports"):
        key = "exports" if suffix == ".reports" else "original_evidence"
        groups[key].extend(_scan_evidence(path.with_suffix(suffix), issues)[0])
    groups["shared_rebuildable_cache"] = _scan_evidence(settings.workdir / ".index", issues)[0]
    result = {}
    for key, paths in groups.items():
        sizes = []
        for file in paths:
            try:
                info = file.lstat()
                if not _is_link(info) and stat.S_ISREG(info.st_mode):
                    sizes.append(info.st_size)
            except OSError:
                issues.append({"path": file.name, "reason": "unavailable"})
        result[key] = {"files": len(sizes), "bytes": sum(sizes)}
    return {"groups": result, "issues": issues, "deleted": False}


def preview_report(session_id: str, sensitive_fields: list[str] | None = None,
                   exclude_attachments: bool = False, exclude: list[str] | None = None) -> dict:
    """Preview filtered report and attachment contents locally without writing files."""
    document, files = _share(session_id, sensitive_fields, exclude_attachments, exclude)
    return {"report": document, "attachments": {k: json.loads(v) for k, v in files.items()}}


def export_investigation_report(session_id: str, sensitive_fields: list[str] | None = None,
                                exclude_attachments: bool = False, exclude: list[str] | None = None) -> dict:
    """Export offline JSON and escaped HTML reports plus a sanitized support ZIP with hashes.

    Includes bounded session JSON/JSONL evidence; excludes screenshots, XML, Perfetto, APKs
    and credentials. Makes no network request and does not upload any file.
    """
    document, files = _share(session_id, sensitive_fields, exclude_attachments, exclude)
    folder = investigation._session_path(session_id).with_suffix(".reports")
    device_id = document["session"].get("device_id")
    if device_id:
        folder /= hashlib.sha256(str(device_id).encode()).hexdigest()[:24]
    folder /= secrets.token_hex(8)
    folder.mkdir(parents=True, exist_ok=False)
    encoded = json.dumps(document, ensure_ascii=False, indent=2)
    files["report.json"] = encoded.encode()
    page = studio.render(document)
    files["report.html"] = page.encode()
    manifest = {"schema_version":1, "files":{name:{"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest()} for name,data in files.items()}}
    files["manifest.json"] = json.dumps(manifest,indent=2).encode()
    for name in ("report.json","report.html","manifest.json"): (folder/name).write_bytes(files[name])
    archive_path = folder/"support-bundle.zip"
    with zipfile.ZipFile(archive_path,"x",zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items(): archive.writestr(name,data)
    with zipfile.ZipFile(archive_path) as archive:
        for name,expected in manifest["files"].items():
            data = archive.read(name)
            if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
                raise ValueError("report bundle verification failed")
    return {"ok":True,"session_id":session_id,"report_json":str(folder/"report.json"),
            "report_html":str(folder/"report.html"),"support_bundle":str(archive_path),
            "sha256":hashlib.sha256(archive_path.read_bytes()).hexdigest(),"omissions":document["omissions"],
            "uploaded":False,"complete":None}


def register(mcp) -> None:
    mcp.tool()(preview_report)
    mcp.tool()(export_investigation_report)
