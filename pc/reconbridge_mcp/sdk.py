"""Public offline review API. All analysis functions preserve caller-owned documents."""
import json
from pathlib import Path

from .workspace import Workspace
from .contracts import API_VERSION, FEATURES, negotiate, normalize_receipt
from .review import plugin_compatibility

from .imports import attach_trace
from . import dependencies
from .review import METRICS, SCHEMA, ReviewPlugins, compare, compatibility_matrix, migrate, review as analyze
from .studio import dashboard, load_report, render, render_comparison, interactive

__version__ = "1.1.0"
__all__ = ["Workspace", "API_VERSION", "execute", "negotiate", "normalize_receipt", "plugin_compatibility",
           "with_apk", "with_event_log", "__version__", "capabilities", "load", "migrate", "analyze", "compare",
           "compatibility_matrix", "interactive", "with_trace", "with_dependencies", "render", "render_comparison", "dashboard", "ReviewPlugins"]


def capabilities():
    return {
        "sdk_version": __version__, "api_version": API_VERSION,
        "local_workspace": ["overview", "checkpoint", "batch", "watch", "observe"],
        "operations": sorted(_OPERATIONS), "features": sorted(FEATURES),
        "parameters": {key: {"required": list(spec[1]), "optional": list(spec[2])}
                       for key, spec in sorted(_OPERATIONS.items())},
        "read_schemas": [1, SCHEMA],
        "write_schema": SCHEMA,
        "input_formats": ["session", "report.json", "review.json", "support-bundle.zip"],
        "metrics": dict(METRICS),
        "dependency_graph_schema": 1,
        "scenario_diff_schema": 1,
        "plugin_fields": sorted(ReviewPlugins.available),
        "optional": {"trace": ["perfetto", "protobuf", "backports.zstd (Python < 3.14)"]},
    }


def load(path):
    """Read and normalize one local session, JSON review or verified support bundle."""
    return load_report(Path(path))


def with_trace(report, path, pid):
    """Attach observations from one distinct local trace to a copy of a report."""
    doc = migrate(report)
    attach_trace(doc, Path(path), pid)
    return doc


def with_dependencies(report, graph):
    """Attach a resolved Release graph supplied as a mapping or a local JSON file."""
    if not isinstance(graph, dict):
        graph = dependencies.load_graph(graph)
    return dependencies.attach(migrate(report), graph)


def with_apk(report, path, aapt2):
    """Local Python only. The caller selects a trusted Android SDK executable."""
    from .imports import add_apk
    doc = migrate(report)
    add_apk(doc, path, aapt2)
    return doc


def with_event_log(report, path):
    from .imports import incident_summary
    doc = migrate(report)
    doc["incidents"] = incident_summary(path, doc["session"].get("package"))
    return doc


# Explicit data-only allowlist. Never dispatch arbitrary attributes, paths or callbacks.
_OPERATIONS = {
    "capabilities": (capabilities, (), ()),
    "migrate": (migrate, ("report",), ()),
    "analyze": (analyze, ("report",), ()),
    "compare": (compare, ("before", "after"), ("scenario_diffs",)),
    "matrix": (compatibility_matrix, ("documents",), ()),
    "render": (render, ("report",), ()),
    "render_comparison": (render_comparison, ("before", "after"), ("scenario_diffs",)),
    "dashboard": (dashboard, ("documents",), ()),
    "negotiate": (negotiate, ("health", "required"), ("not_loaded",)),
    "normalize_receipt": (normalize_receipt, ("receipt",), ()),
    "plugin_compatibility": (plugin_compatibility, ("manifest",), ()),
}


def failure(code, stage, message):
    receipt = normalize_receipt(dict(ok=False, stage=stage, error_code=code, message=message))
    return dict(receipt, api_version=API_VERSION)


def execute(request):
    """Dispatch a versioned JSON request without device, filesystem or plugin I/O."""
    if not isinstance(request, dict):
        return failure("INVALID_REQUEST", "validate", "request must be an object")
    if type(request.get("api_version")) is not int or request["api_version"] != API_VERSION:
        return failure("API_VERSION_MISMATCH", "validate", "expected api_version 1")
    op = request.get("operation")
    if not isinstance(op, str) or op not in _OPERATIONS:
        return failure("UNSUPPORTED_OPERATION", "validate", "unknown offline operation")
    fn, required, optional = _OPERATIONS[op]
    params = request.get("params", {})
    if (set(request) - {"api_version", "operation", "params"} or not isinstance(params, dict)
            or set(required) - params.keys() or params.keys() - set(required + optional)):
        return failure("INVALID_REQUEST", "validate", "invalid parameter names for " + op)
    if "documents" in params and not isinstance(params["documents"], list):
        return failure("INVALID_REQUEST", "validate", "documents must be an array")
    try:
        params = json.loads(json.dumps(params, allow_nan=False))
        for doc in [params.get(k) for k in ("before", "after", "report") if k in params] + params.get("documents", []):
            if isinstance(doc, dict):
                doc.pop("bundle_verified_files", None)
            if isinstance(doc, dict) and (type(doc.get("schema_version", 1)) is not int
                                         or doc.get("schema_version", 1) not in (1, SCHEMA)):
                return failure("SCHEMA_VERSION_MISMATCH", "migrate", "unsupported report version")
        result = fn(**params)
        # Match JSON wire types even for tuple-valued track identities.
        result = json.loads(json.dumps(result, allow_nan=False))
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "invalid nested data"
        return failure("INVALID_DATA", op, message[:300])
    return {"api_version": API_VERSION, "ok": True, "result": result}


def cli():
    import sys
    from .studio import main
    return main(sys.argv[1:])
