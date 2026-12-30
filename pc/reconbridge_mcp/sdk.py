"""Public offline review API. All analysis functions preserve caller-owned documents."""
from pathlib import Path

from .imports import attach_trace
from . import dependencies
from .review import METRICS, SCHEMA, ReviewPlugins, compare, compatibility_matrix, migrate, review as analyze
from .studio import dashboard, load_report, render, render_comparison, interactive

__version__ = "0.5.0"
__all__ = ["__version__", "capabilities", "load", "migrate", "analyze", "compare",
           "compatibility_matrix", "interactive", "with_trace", "with_dependencies", "render", "render_comparison", "dashboard", "ReviewPlugins"]


def capabilities():
    return {
        "sdk_version": __version__,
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
