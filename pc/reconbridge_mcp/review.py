"""Device-independent session review. Inputs are JSON, never executable plugins."""
from collections import defaultdict
from copy import deepcopy
import math
from statistics import median

from . import dependencies, scenario_review
from .contracts import FEATURES, normalize_receipt

SCHEMA = 2
STATES = {"CONFIRMED", "PARTIAL", "INFERRED", "CONFLICTED", "UNKNOWN", "INVALIDATED"}
ENV = ("device_id", "model", "android", "abi", "component_version", "script", "case_id")
METRICS = {
    "cold_start_ms": "ms", "warm_start_ms": "ms", "hot_start_ms": "ms",
    "main_wait_ms": "ms", "dropped_frames": "frames", "anr": "count",
    "java_mb": "MiB", "native_mb": "MiB", "peak_memory_mb": "MiB",
    "kernel_io_wait_max_ms": "ms", "unclassified_sleep_max_ms": "ms",
    "dropped_display_frames": "frames", "main_lock_wait_max_ms": "ms", "main_io_wait_max_ms": "ms",
    "dropped_surface_frames": "frames", "main_wakeup_median_ms": "ms", "main_wakeup_max_ms": "ms",
    "rendered_frames": "frames", "janky_frames": "frames", "jank_pct": "%",
    "pss_mib": "MiB", "rss_mib": "MiB",
    "gc_ms": "ms", "cpu_pct": "%", "threads": "count", "fds": "count",
    "ui_pass_pct": "%", "crashes": "count",
}


def migrate(report):
    if not isinstance(report, dict) or not isinstance(report.get("session", {}), dict):
        raise ValueError("report and session must be objects")
    if type(report.get("schema_version", 1)) is not int or report.get("schema_version", 1) not in (1, SCHEMA):
        raise ValueError("unsupported report version")
    doc = deepcopy(report if "session" in report else {"session": report})
    doc["schema_version"] = SCHEMA
    if doc.get("dependency_graph") is not None:
        dependencies.validate(doc["dependency_graph"])
    if "tracks" in doc and "events" not in doc:
        # Review JSON stores each original row once, grouped into display tracks.
        rows = [r for track in doc["tracks"] for r in track["rows"]]
        if any(type(r.get("index")) is not int for r in rows):
            raise ValueError("invalid review row index")
        rows.sort(key=lambda r: r["index"])
        if any(r["index"] != index for index, r in enumerate(rows)):
            raise ValueError("missing or duplicate review row")
        resources = doc.get("resources", {})
        count = resources.get("events", len(rows))
        if type(count) is not int or not 0 <= count <= len(rows):
            raise ValueError("invalid review event count")
        doc["events"], doc["artifacts"] = rows[:count], rows[count:]
        doc["complete"] = {"complete": True, "partial": False}.get(doc.get("integrity"))
        for r in rows:
            for key in ("ref", "index", "enqueue_ref", "unresolved"):
                r.pop(key, None)
        doc["attachment_bytes"] = resources.get("attachment_bytes")
        doc.pop("tracks")
        if doc.get("apk") is None:
            doc.pop("apk", None)
        doc["recorded_duration_ms"] = resources.get("duration_ms")
    for key in ("artifacts", "events", "omissions", "gaps", "conclusions"):
        doc.setdefault(key, [])
    for field in ("artifacts", "events", "runs", "conclusions", "windows"):
        rows = doc.get(field, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("expected object list: " + field)
    for field in ("gaps", "omissions"):
        if not isinstance(doc[field], list):
            raise ValueError("expected list: " + field)
    if doc.get("apk") is None:
        doc.pop("apk", None)
    elif not isinstance(doc["apk"], dict):
        raise ValueError("invalid APK metadata")
    for item in doc["conclusions"]:
        if item.get("status") not in STATES:
            raise ValueError("unknown conclusion status")
        ids = item.get("evidence_ids", [])
        if not isinstance(ids, list) or not all(isinstance(x, (str, int)) and not isinstance(x, bool)
                                                and str(x).strip() for x in ids):
            raise ValueError("invalid evidence references")
        if item["status"] != "UNKNOWN" and not ids:
            raise ValueError("missing evidence references")
        if item["status"] == "CONFLICTED" and len(set(map(str, ids))) < 2:
            raise ValueError("conflict requires both references")
        if item["status"] == "CONFIRMED" and not item.get("verified_conditions"):
            raise ValueError("missing verification")
        s = doc["session"]
        item.setdefault("version", s.get("version"))
        item.setdefault("environment", {k: s.get(k) for k in ENV})
        item.setdefault("integrity", s.get("integrity", "unknown"))
    return doc


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def timeline(doc):
    tracks = defaultdict(list)
    queued = defaultdict(list)
    for i, raw in enumerate(doc["events"] + doc["artifacts"]):
        e = dict(raw)
        e.pop("enqueue_ref", None)
        e.pop("unresolved", None)
        e["index"] = i
        e["ref"] = e.get("event_id") or e.get("artifact_id") or f"row-{i}"
        stamp = e.get("timestamp", e.get("ts_ms", e.get("ts", e.get("created_at"))))
        clock = e.get("clock", "host_ms" if "created_at" in e else "unknown")
        e.update(timestamp=stamp, clock=clock)
        for field in ("received_at", "alignment_error_ms"):
            e.setdefault(field, None)
        instance = e.get("process_instance_id")
        scope = (e.get("device_id", doc["session"].get("device_id")), instance, e.get("task_id"))
        if all(x is not None and x != "" for x in scope):
            queued[scope].append(e)
        tracks[(clock, scope[0], instance, e.get("pid"), e.get("tid"), e.get("source", e.get("kind")))].append(e)
    for group in queued.values():
        starts = [e for e in group if e.get("kind") == "enqueue"]
        for e in group:
            if e.get("kind") in ("run", "finish") and len(starts) == 1:
                start = starts[0]
                if (start["clock"] == e["clock"] != "unknown" and number(start["timestamp"])
                        and number(e["timestamp"]) and start["timestamp"] > e["timestamp"]):
                    continue
                e["enqueue_ref"] = start["ref"]
    result = []
    for key, rows in tracks.items():
        for e in rows:
            if e.get("kind") in ("run", "finish") and "enqueue_ref" not in e:
                e["unresolved"] = True
        if key[0] != "unknown":
            rows.sort(key=lambda e: e["timestamp"] if number(e["timestamp"]) else math.inf)
        result.append({"track": list(key), "rows": rows})
    return result


def aligned_timelines(tracks):
    """A boot clock is local to a single trace and device. Keep unsynced rows in their raw tracks."""
    groups = defaultdict(list)
    for track in tracks:
        for row in track["rows"]:
            if row.get("source") != "Perfetto" or not row.get("trace_id") or not number(row.get("boot_ns")):
                continue
            key = (track["track"][1], row["trace_id"])
            groups[key].append((row["boot_ns"], row["index"]))
    result = []
    for (device, trace_id), points in groups.items():
        points.sort()
        result.append({"device_id": device, "trace_id": trace_id, "origin_boot_ns": points[0][0],
                       "ordered_indices": [i for _, i in points]})
    return result


def calibrated_timeline(reports):
    """Translate only clock-bound Perfetto events, without inferring causality."""
    points = []
    for index, data in enumerate(reports):
        session = data["session"]
        anchors = session.get("clock_anchors", [])
        if not anchors:
            continue
        if not isinstance(anchors, list) or len(anchors) > 256:
            raise ValueError("invalid clock anchors")
        mapping = {}
        for anchor in anchors:
            if (not isinstance(anchor, dict) or not anchor.get("device_id")
                    or anchor["device_id"] != session.get("device_id")
                    or not isinstance(anchor.get("trace_id"), str) or not anchor["trace_id"]
                    or anchor["trace_id"] in mapping
                    or any(type(anchor.get(k)) is not int or not 0 <= anchor[k] < 2**63
                           for k in ("boot_ns", "unix_ns", "uncertainty_ns", "radius_ns"))):
                raise ValueError("invalid or ambiguous clock anchor")
            mapping[anchor["trace_id"]] = anchor
        for track in data["tracks"]:
            if track["track"][1] != session["device_id"]:
                continue
            for row in track["rows"]:
                anchor = mapping.get(row.get("trace_id"))
                if not anchor or row.get("source") != "Perfetto" or type(row.get("boot_ns")) is not int:
                    continue
                offset = row["boot_ns"] - anchor["boot_ns"]
                if abs(offset) > anchor["radius_ns"]:
                    continue
                points.append(dict(report=index, index=row["index"], device_id=session["device_id"],
                                   trace_id=row["trace_id"], unix_ns=anchor["unix_ns"] + offset,
                                   uncertainty_ns=anchor["uncertainty_ns"], kind=row.get("kind")))
    return sorted(points, key=lambda r: r["unix_ns"])


def measured_rounds(doc):
    """Derive intervals only from explicitly paired, same-instance millisecond samples."""
    runs = deepcopy(doc.get("runs", []))
    by_id = defaultdict(list)
    for event in doc["events"]:
        if event.get("event_id"):
            by_id[event["event_id"]].append(event)
    for run in runs:
        for key, ids in run.get("intervals", {}).items():
            if key not in METRICS or METRICS[key] != "ms" or key in run or len(ids) != 2:
                continue
            if not all(len(by_id[ref]) == 1 for ref in ids):
                continue
            start, end = (by_id[ref][0] for ref in ids)
            if any(not start.get(k) or start[k] != end.get(k) for k in ("process_instance_id", "clock")):
                continue
            if start.get("device_id", doc["session"].get("device_id")) != end.get("device_id", doc["session"].get("device_id")):
                continue
            if not start["clock"].endswith("_ms") or any(not number(e.get("timestamp")) for e in (start, end)):
                continue
            if end["timestamp"] >= start["timestamp"]:
                run[key] = end["timestamp"] - start["timestamp"]
    return runs


def performance(runs):
    result = {}
    for key, unit in METRICS.items():
        samples = [{"round": i, "ref": r.get("refs", {}).get(key, r.get("intervals", {}).get(key, r.get("event_id"))), "value": r[key]}
                   for i, r in enumerate(runs) if r.get("ok") is True and number(r.get(key))
                   and key not in r.get("missing", []) and r.get("complete") is not False]
        values = [s["value"] for s in samples]
        result[key] = dict(unit=unit, samples=samples, n=len(values),
                           condition="successful rounds with available finite measurements",
                           statistic="median and min/max",
                           median=median(values) if values else None,
                           range=[min(values), max(values)] if values else None)
    return result


def compatibility_matrix(documents):
    """One row per input session. Never pool different devices, cases or versions."""
    if not 1 <= len(documents) <= 128:
        raise ValueError("select 1 to 128 reports")
    return _matrix([review(doc) for doc in documents])


def _matrix(reports):
    rows = []
    keys = ("device_id", "device_type", "transport", "model", "android", "abi", "component_version",
            "case_id", "package", "version", "script", "session_id", "project_id", "process_instance_id")
    for i, report in enumerate(reports):
        session = report["session"]
        row = {key: session.get(key) for key in keys}
        missing = [key for key in keys[:12] if not row[key] or row[key] in ("unknown", "adb")]
        runs = report["runs"]
        valid = sum(r.get("ok") is True and not r.get("interrupted") and r.get("complete") is not False
                    for r in runs)
        issues = len(report["gaps"])
        status = "no_samples" if not runs else "failed" if not valid else (
            "partial" if valid != len(runs) or issues or report["integrity"] != "complete" else "complete")
        row.update(report_index=i, missing=missing, status=status, runs=len(runs), valid=valid,
                   failed_rounds=report["failed_rounds"], gaps=issues,
                   metrics={k: {f: m[f] for f in ("n", "median", "range", "unit")}
                            for k, m in report["performance"].items() if m["n"]})
        rows.append(row)
    return rows


def compare(before, after, scenario_diffs=None):
    a, b = migrate(before), migrate(after)
    differences = {}
    fields = ("package", *ENV)
    for extra in ("project_id", "transport", "device_type"):
        if any(d["session"].get(extra) for d in (a, b)):
            fields += (extra,)
    for key in fields:
        pair = [d["session"].get(key) for d in (a, b)]
        if not all(pair) or pair[0] != pair[1]:
            differences[key] = pair
    reports = [review(d) for d in (a, b)]
    delta = {}
    for key in METRICS:
        left, right = [r["performance"][key] for r in reports]
        if not differences and min(left["n"], right["n"]) >= 3:
            delta[key] = right["median"] - left["median"]
    changes = {}
    for key in ("resources", "dependencies", "embedded", "permissions"):
        left, right = (d.get("apk", {}).get(key) for d in (a, b))
        if isinstance(left, dict) and isinstance(right, dict):
            changes[key] = {"added": sorted(right.keys() - left.keys()),
                            "removed": sorted(left.keys() - right.keys()),
                            "modified": sorted(k for k in left.keys() & right.keys() if left[k] != right[k])}
        elif key == "permissions" and isinstance(left, list) and isinstance(right, list):
            changes[key] = {"added": sorted(set(right) - set(left)), "removed": sorted(set(left) - set(right))}
    packages = differences.get("package")
    graph_diff = dependencies.compare_graphs(
        a.get("dependency_graph"), b.get("dependency_graph"),
        package_changed=bool(packages and all(packages)))
    scenarios = scenario_review.summarize(scenario_diffs, a["session"], b["session"], differences)
    sizes = [(d.get("apk") or {}).get("bytes") for d in (a, b)]
    size_delta = sizes[1] - sizes[0] if all(type(n) is int and n >= 0 for n in sizes) else None
    incident_counts = {}
    for kind in ("am_crash", "am_anr"):
        incident_counts[kind] = [r["incidents"]["counts"].get(kind, 0)
                                 if isinstance((r.get("incidents") or {}).get("counts"), dict)
                                 else None for r in reports]
    return {"compatibility_matrix": _matrix(reports), "calibrated_timeline": calibrated_timeline(reports),
            "apk_bytes_delta": size_delta, "incident_counts": incident_counts,
            "scenario_changes": scenarios, "dependency_changes": graph_diff, "environment_changes_or_missing": differences, "median_delta": delta, "changes": changes,
            "static_changes": [k for k in ("bytes", "manifest", "permissions", "resources", "dependencies", "embedded")
                               if all(k in d.get("apk", {}) for d in (a, b))
                               and a["apk"][k] != b["apk"][k]],
            "versions": [d["session"].get("version") for d in (a, b)],
            "static": {k: [d.get("apk", {}).get(k) for d in (a, b)]
                       for k in ("bytes", "manifest", "permissions", "resources", "dependencies", "embedded")},
            "reports": reports}


def review(report):
    d = migrate(report)
    runs = measured_rounds(d)
    gaps = d["gaps"] + d["omissions"]
    derived_gaps = []
    receipts = []
    for row in d["events"] + d["artifacts"]:
        if row.get("attachments_complete") is False:
            derived_gaps.extend(row.get("skipped_attachments") or [{"reason": "attachment unavailable"}])
        for receipt in row.get("receipts", []) or []:
            if not isinstance(receipt, dict):
                continue
            if type(receipt.get("ok")) is bool:
                receipts.append({"ref": row.get("artifact_id") or row.get("event_id"),
                                 "receipt": normalize_receipt(receipt)})
            if receipt.get("event_capture_error") or ("event_integrity" in receipt and
                    (receipt["event_integrity"] if isinstance(receipt["event_integrity"], dict) else {}).get("complete") is not True):
                derived_gaps.append(receipt)
        if row.get("complete") is False or row.get("kind") in ("gap", "restart", "loss") or row.get("capture_error"):
            derived_gaps.append(row)
    # v2 review snapshots already include gaps derived from their own rows.
    def gap_key(value):
        if not isinstance(value, dict):
            return value
        return {k: v for k, v in value.items() if k not in {
            "clock", "timestamp", "received_at", "alignment_error_ms"}}
    if derived_gaps:
        tail = gaps[-len(derived_gaps):]
        if len(tail) != len(derived_gaps) or any(gap_key(x) != gap_key(y) for x, y in zip(tail, derived_gaps)):
            gaps.extend(derived_gaps)
    integrity = "partial" if gaps or d.get("complete") is False else (
        "complete" if d.get("complete") is True else "unknown")
    windows = d.get("windows", [])
    resources = {
        "events": len(d["events"]),
        "duration_ms": sum(w["duration_ms"] for w in windows) if windows and
                       all(number(w.get("duration_ms")) for w in windows) else None,
        "attachment_bytes": d.get("attachment_bytes"),
        "retention_days": d["session"].get("retention_days"),
    }
    if not windows:
        resources["duration_ms"] = d.get("recorded_duration_ms")
    rss = [{"event_id": e.get("event_id"), "timestamp": e.get("timestamp"), "rss_mib": e["rss_mib"]}
           for e in d["events"] if e.get("source") in ("Perfetto", "Android") and number(e.get("rss_mib"))]
    tracks = timeline(d)
    return {"schema_version": SCHEMA, "session": d["session"], "tracks": tracks,
            "aligned_timelines": aligned_timelines(tracks),
            "receipts": receipts,
            "sampled_peak_rss": max(rss, key=lambda point: point["rss_mib"], default=None),
            "packaged_evidence": dependencies.packaged_evidence(d.get("dependency_graph"), d.get("apk")),
            "dependency_graph": d.get("dependency_graph"),
            "apk": d.get("apk"), "incidents": d.get("incidents"),
            "resources": resources,
            "pending_cleanup": [entry for row in d["artifacts"] for entry in row.get("pending_cleanup", [])
                                if isinstance(entry, str)],
            "gaps": gaps, "integrity": integrity, "conclusions": d["conclusions"],
            "performance": performance(runs), "runs": runs,
            "failed_rounds": [i for i, r in enumerate(runs) if r.get("ok") is False or r.get("interrupted")]}


def plugin_compatibility(manifest, available=None):
    if not isinstance(manifest, dict) or not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        raise ValueError("invalid plugin manifest")
    for key in ("requires", "capabilities"):
        fields = manifest.get(key, [] if key == "capabilities" else None)
        if not isinstance(fields, list) or not all(isinstance(k, str) and k for k in fields):
            raise ValueError("invalid plugin manifest")
    if any(type(manifest.get(k)) is not int for k in ("min_schema", "max_schema")):
        raise ValueError("invalid plugin manifest")
    if not manifest["min_schema"] <= SCHEMA <= manifest["max_schema"]:
        return "version_mismatch"
    if available is None:
        available = ReviewPlugins.available
    if set(manifest["requires"]) - set(available) or set(manifest.get("capabilities", [])) - FEATURES:
        return "unsupported"
    return "ready"


class ReviewPlugins:
    """Explicit local registration only. Reports cannot load Python code."""
    available = frozenset({"receipts", "conclusions", "packaged_evidence", "dependency_graph", "tracks", "aligned_timelines", "performance", "gaps", "resources", "runs", "integrity"})

    def __init__(self):
        self.readers = {}

    def register(self, manifest, reader):
        status = plugin_compatibility(manifest, self.available)
        if status != "ready" or not callable(reader) or manifest["name"] in self.readers:
            raise ValueError("incompatible or duplicate reader")
        self.readers[manifest["name"]] = (tuple(manifest["requires"]), reader)

    def run(self, report):
        data = review(report)
        return {name: reader({k: deepcopy(data[k]) for k in fields})
                for name, (fields, reader) in self.readers.items()}
