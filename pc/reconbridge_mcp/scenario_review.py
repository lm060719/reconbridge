"""Summarize existing offline scenario comparisons without copying argument values."""
import json
from pathlib import Path


def load_diffs(path):
    limit = 8 * 1024 * 1024
    with Path(path).open("rb") as source:
        payload = source.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("scenario comparison exceeds 8 MiB")
    return json.loads(payload.decode("utf-8-sig"))


def _name(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 512


def _counts(data, keys):
    result = {}
    for key in keys:
        rows = data.get(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("invalid scenario rows: " + key)
        result[key] = len(rows)
    return result


def _summarize(kind, data, sides):
    if not isinstance(data, dict):
        raise ValueError("expected a scenario result object")
    names = [side.get(kind) for side in sides]
    if (not all(map(_name, names)) or names[0] == names[1]
            or names != [data.get("a"), data.get("b")]):
        return {"status": "incomplete", "reason": "scenario order or name mismatch"}
    if any(side.get(kind + "_complete") is not True for side in sides):
        return {"status": "incomplete", "reason": "incomplete scenario capture"}
    if data.get("error") or data.get("ok", True) is not True:
        return {"status": "incomplete", "reason": "source comparison failed"}
    if kind == "methods":
        counts = _counts(data, ("only_in_a", "only_in_b", "in_both", "differing_args"))
        if counts["differing_args"] > counts["in_both"]:
            raise ValueError("inconsistent shared method count")
    else:
        if (data.get("comparable") is not True or data.get("package") != sides[0]["package"]
                or any(not _name(data.get(key + "_a")) or data[key + "_a"] != data.get(key + "_b")
                       for key in ("graph_fingerprint", "hook_fingerprint"))):
            return {"status": "incomplete", "reason": "graph scope or package mismatch"}
        counts = _counts(data, ("only_in_a", "only_in_b", "only_edges_a", "only_edges_b"))
        common = data.get("common_nodes")
        if type(common) is not int or common < 0:
            raise ValueError("invalid common node count")
        counts["common_nodes"] = common
    if not (counts.get("in_both") or counts.get("common_nodes")
            or (counts["only_in_a"] and counts["only_in_b"])):
        return {"status": "incomplete", "reason": "empty scenario observations"}
    return {"status": "compared", "scenarios": names, "counts": counts}


def summarize(bundle, before, after, differences):
    if bundle is None:
        return None
    if not isinstance(bundle, dict) or bundle.get("schema_version") != 1:
        raise ValueError("expected scenario comparison schema 1")
    sides = [bundle.get(k) for k in ("before", "after")]
    kinds = [k for k in ("methods", "graph") if k in bundle]
    if not kinds or not all(isinstance(s, dict) for s in sides):
        raise ValueError("missing scenario comparison or bindings")
    reasons = ["environment differs or missing: " + key for key in differences]
    for side, session in zip(sides, (before, after)):
        for key in ("session_id", "package", "case_id", "script", "version"):
            if not _name(side.get(key)) or side[key] != session.get(key):
                reasons.append("report binding mismatch: " + key)
    if reasons:
        return {"status": "incomplete", "reasons": sorted(set(reasons))}
    results = {kind: _summarize(kind, bundle[kind], sides) for kind in kinds}
    for kind, item in results.items():
        refs = [session.get("scenario_refs", {}).get(kind) for session in (before, after)]
        if all(ref is None for ref in refs):
            item["binding"] = "declared"
            continue
        if not all(isinstance(ref, dict) and ref.get("name") == side.get(kind)
                   and all(ref.get(key) == side[key] for key in ("session_id", "version", "case_id", "package", "script"))
                   and ref.get("complete") is True for ref, side in zip(refs, sides)):
            results[kind] = {"status": "incomplete", "reason": "session scenario reference mismatch"}
        else:
            item["binding"] = "matched_session_refs"
    valid = sum(item["status"] == "compared" for item in results.values())
    status = "compared" if valid == len(kinds) else "partial" if valid else "incomplete"
    return {"status": status, **results}
