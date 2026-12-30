"""Compare resolved Gradle component graphs independently of the APK file inventory."""
from collections import defaultdict, deque
from copy import deepcopy
import json
from pathlib import Path
import re

ROOT = "@root"


def load_graph(path):
    with Path(path).open("rb") as stream:
        data = stream.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("dependency report exceeds 8 MiB")
    return validate(json.loads(data.decode("utf-8-sig")))


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 2048


def validate(graph):
    if not isinstance(graph, dict) or graph.get("schema_version") != 1:
        raise ValueError("unsupported dependency report")
    config = graph.get("configuration")
    if not _text(config) or not re.fullmatch(r"(?:release|[A-Za-z][A-Za-z0-9_]*Release)RuntimeClasspath", config):
        raise ValueError("expected a Release runtime classpath")
    nodes, edges, issues = (graph.get(key) for key in ("nodes", "edges", "issues"))
    if (not _text(graph.get("module")) or not isinstance(nodes, dict) or len(nodes) > 20000
            or not isinstance(edges, list) or len(edges) > 100000
            or not isinstance(issues, list) or len(issues) > 20000 or ROOT in nodes):
        raise ValueError("invalid dependency graph shape or size")
    for ref, component in nodes.items():
        if (not _text(ref) or not isinstance(component, dict) or not _text(component.get("name"))
                or component.get("version") is not None and not _text(component["version"])):
            raise ValueError("invalid dependency component")
        hashes = component.get("artifact_sha256", [])
        if not isinstance(hashes, list) or len(hashes) > 256 or any(
                not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in hashes):
            raise ValueError("invalid artifact digest")
    for e in edges:
        if (not isinstance(e, dict) or not _text(e.get("parent")) or not _text(e.get("target"))
                or e["parent"] != ROOT and e["parent"] not in nodes
                or e["target"] != ROOT and e["target"] not in nodes
                or not _text(e.get("requested")) or type(e.get("constraint")) is not bool):
            raise ValueError("unresolved dependency edge reference")
    if any(not isinstance(issue, dict) or not _text(issue.get("reason")) for issue in issues):
        raise ValueError("invalid resolution issue")
    return graph


def inventory(graph):
    validate(graph)
    children = defaultdict(set)
    incoming = defaultdict(set)
    versions = defaultdict(set)
    for edge in graph["edges"]:
        if not edge["constraint"] and edge["target"] != ROOT:
            children[edge["parent"]].add(edge["target"])
    pending = deque([ROOT])
    reached = {ROOT}
    nodes = graph["nodes"]
    while pending:
        parent = pending.popleft()
        for ref in children[parent]:
            name = nodes[ref]["name"]
            incoming[name].add(ROOT if parent == ROOT else nodes[parent]["name"])
            if nodes[ref].get("version") is not None:
                versions[name].add(nodes[ref]["version"])
            if ref not in reached:
                pending.append(ref)
                reached.add(ref)
    return {name: {"versions": sorted(versions[name]), "direct": ROOT in parents,
                   "parents": sorted(parents)} for name, parents in sorted(incoming.items())}


def compare_graphs(before, after, *, package_changed=False):
    if before is None and after is None:
        return None
    result = {"status": "incomplete", "reasons": [], "added": [], "removed": [], "changed": {}}
    for side, graph in (("before", before), ("after", after)):
        if graph is None:
            result["reasons"].append(side + " graph missing")
        else:
            validate(graph)
            if graph["issues"]:
                result["reasons"].append(side + " unresolved dependencies")
    if package_changed:
        result["reasons"].append("package differs")
    if before and after:
        for field in ("configuration", "module"):
            if before[field] != after[field]:
                result["reasons"].append(field + " differs")
    if result["reasons"]:
        return result
    left, right = inventory(before), inventory(after)
    result.update(status="compared", added=sorted(right.keys() - left.keys()),
                  removed=sorted(left.keys() - right.keys()))
    for key in sorted(left.keys() & right.keys()):
        if left[key] != right[key]:
            result["changed"][key] = {"before": left[key], "after": right[key]}
    return result


def attach(doc, graph):
    doc["dependency_graph"] = deepcopy(validate(graph))
    return doc


def packaged_evidence(graph, apk):
    """A missing marker cannot distinguish shrinking from omitted metadata."""
    if not graph or not apk or not any(k in apk for k in ("maven_markers", "embedded", "dependencies")):
        return None
    inventory_by_name = inventory(graph)
    observed = defaultdict(set)
    invalid = []
    owners = defaultdict(set)
    for ref, node in graph["nodes"].items():
        for sha in node.get("artifact_sha256", []):
            owners[sha].add(ref)
    exact, shared = {}, {}
    for key in ("embedded", "dependencies", "resources"):
        for path, sha in apk.get(key, {}).items():
            refs = owners.get(sha) if isinstance(sha, str) else None
            if refs:
                if len(refs) == 1:
                    ref = next(iter(refs))
                    node = graph["nodes"][ref]
                    exact[path] = ref
                    if node.get("version"):
                        observed[node["name"]].add(node["version"])
                else:
                    shared[path] = sha
    for path, marker in apk.get("maven_markers", {}).items():
        if marker is None:
            invalid.append(path)
        elif isinstance(marker, dict) and _text(marker.get("name")) and _text(marker.get("version")):
            observed[marker["name"]].add(marker["version"])
        else:
            raise ValueError("invalid APK component marker")
    result = {"exact_files": exact, "ambiguous_files": shared, "matched": [], "version_mismatch": {}, "unconfirmed": [], "apk_only": [],
              "invalid_markers": sorted(invalid), "resolution_complete": not graph["issues"]}
    for name, item in inventory_by_name.items():
        if not observed.get(name):
            result["unconfirmed"].append(name)
        elif set(item["versions"]) == observed[name]:
            result["matched"].append(name)
        else:
            result["version_mismatch"][name] = {"resolved": item["versions"], "packaged": sorted(observed[name])}
    result["apk_only"] = sorted(observed.keys() - inventory_by_name.keys())
    return result
