import json
from pathlib import Path

import pytest

from reconbridge_mcp import dependencies, profiles, sdk, studio
from reconbridge_mcp.stdio import StreamSafeFastMCP

SAMPLES = Path(__file__).parent / "samples/studio"


def graph(side="before"):
    return dependencies.load_graph(SAMPLES / f"dependencies-{side}.json")


@pytest.mark.asyncio
async def test_gradle_reports(tmp_path):
    docs = [sdk.load(SAMPLES / name) for name in ("complete.json", "gap.json")]
    graphs = [SAMPLES / f"dependencies-{side}.json" for side in ("before", "after")]
    left, right = [sdk.with_dependencies(d, g) for d, g in zip(docs, graphs)]
    assert not docs[0].get("dependency_graph")
    assert sdk.analyze(sdk.analyze(left))["dependency_graph"] == graph()
    app = StreamSafeFastMCP("graph-test")
    profiles.configure(app)
    result = await app._tool_manager.call_tool("compare_reports", dict(before=left, after=right))
    out = tmp_path / "diff.json"
    studio.main([str(SAMPLES / "complete.json"), "--dependencies", str(graphs[0]),
                 "--compare", str(SAMPLES / "gap.json"), "--compare-dependencies", str(graphs[1]),
                 "--out", str(out)])
    assert sdk.compare(left, right) == result == json.loads(out.read_bytes())
    diff = result["dependency_changes"]
    assert diff["added"] == ["example:extra"]
    assert diff["changed"]["example:base"]["after"] == {
        "direct": False, "parents": ["example:extra", "example:feature"], "versions": ["2"]}
    assert sdk.compare(right, left)["dependency_changes"]["removed"] == ["example:extra"]
    right["session"]["package"] = "different"
    assert sdk.compare(left, right)["dependency_changes"]["status"] == "incomplete"


def test_incomplete_graphs():
    a = graph("after")
    for other in (None, graph("partial"), dict(graph(), module=":lib"),
                  dict(graph(), configuration="demoReleaseRuntimeClasspath")):
        diff = dependencies.compare_graphs(a, other)
        assert diff["status"] == "incomplete" and diff["reasons"]
        assert not diff["removed"] and not diff["changed"] and not diff["added"]


def test_cycles_constraints_and_directness():
    a = graph()
    a["edges"].append(dict(a["edges"][0], parent="example:base:1"))
    edge = dict(a["edges"][1], parent="@root", constraint=True)
    a["edges"].append(edge)
    assert not dependencies.inventory(a)["example:base"]["direct"]
    edge["constraint"] = False
    assert dependencies.inventory(a)["example:base"]["direct"]
    edge["target"] = "unknown"
    with pytest.raises(ValueError):
        dependencies.validate(a)
    with pytest.raises(ValueError):
        dependencies.validate(dict(graph(), configuration="debugRuntimeClasspath"))


def test_escaping_and_copy():
    a = graph()
    a["nodes"]["example:base:1"]["name"] = "<script>x</script>"
    left = sdk.with_dependencies({"session": {}}, a)
    a["nodes"].clear()
    right = sdk.with_dependencies({"session": {}}, graph())
    for page in (sdk.render(left), sdk.render_comparison(left, right)):
        assert "<script>x</script>" not in page and "&lt;script&gt;" in page
