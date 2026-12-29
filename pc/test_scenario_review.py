import json
from pathlib import Path

import pytest

from reconbridge_mcp import profiles, sdk, studio
from reconbridge_mcp.stdio import StreamSafeFastMCP

SAMPLES = Path(__file__).parent / "samples/studio"
A, B, DIFF = [SAMPLES / name for name in ("complete.json", "gap.json", "scenario-diffs.json")]


@pytest.fixture
def inputs():
    return sdk.load(A), sdk.load(B), json.loads(DIFF.read_bytes())


@pytest.mark.asyncio
async def test_all_interfaces(tmp_path, inputs):
    left, right, bundle = inputs
    app = StreamSafeFastMCP("scenario-test")
    profiles.configure(app)
    result = await app._tool_manager.call_tool("compare_reports", dict(
        before=left, after=right, scenario_diffs=bundle))
    out = tmp_path / "out.json"
    studio.main([str(A), "--compare", str(B), "--scenario-diffs", str(DIFF), "--out", str(out)])
    assert result == sdk.compare(*inputs) == json.loads(out.read_bytes())
    assert result["scenario_changes"]["graph"]["counts"]["only_edges_b"] == 1
    assert result["scenario_changes"]["methods"]["counts"]["differing_args"] == 1
    assert result["median_delta"] == {"cold_start_ms": 10}


@pytest.mark.parametrize("field", ["case_id", "session_id", "script", "version", "package", "device_id", "abi"])
def test_stale_bindings(inputs, field):
    inputs[0]["session"][field] = "other"
    result = sdk.compare(*inputs)["scenario_changes"]
    assert result["status"] == "incomplete" and "methods" not in result


@pytest.mark.parametrize("field,value", [("hook_fingerprint_a", "new"), ("graph_fingerprint_b", ""),
                                        ("comparable", False), ("package", "other"), ("a", "second")])
def test_scope_mismatch(inputs, field, value):
    inputs[2]["graph"][field] = value
    result = sdk.compare(*inputs)["scenario_changes"]
    assert result["status"] == "partial" and "counts" not in result["graph"]
    assert result["methods"]["status"] == "compared"


def test_no_raw_values_or_markup(inputs):
    bundle = inputs[2]
    bundle["methods"]["differing_args"][0]["only_in_a_values"] = ["secret-raw-value"]
    bundle["before"]["methods"] = bundle["methods"]["a"] = "<script>bad</script>"
    page = sdk.render_comparison(*inputs)
    assert "&lt;script&gt;" in page and "<script>bad</script>" not in page
    assert "secret-raw-value" not in page + json.dumps(sdk.compare(*inputs))
    del bundle["graph"]
    bundle["after"]["methods_complete"] = False
    assert sdk.compare(*inputs)["scenario_changes"]["status"] == "incomplete"


def test_empty_observations(inputs):
    inputs[2]["methods"].update(in_both=[], differing_args=[])
    assert sdk.compare(*inputs)["scenario_changes"]["methods"]["status"] == "incomplete"


def test_invalid_inputs(inputs, tmp_path):
    inputs[2]["methods"]["only_in_a"] = "bad"
    with pytest.raises(ValueError):
        sdk.compare(*inputs)
    with pytest.raises(SystemExit):
        studio.main([str(A), "--scenario-diffs", str(DIFF), "--out", str(tmp_path / "out")])


def test_existing_offline_diff_outputs(inputs, monkeypatch, tmp_path):
    from reconbridge_mcp import server

    left, _, bundle = inputs
    package = left["session"]["package"]
    for name in ("first", "second"):
        (tmp_path / name).write_text('{"events": [{"class":"Demo","method":"load"}], "count": 1}')
    monkeypatch.setattr(server, "_scenario_path", lambda name: tmp_path / name)
    monkeypatch.setattr(server.investigation, "load", lambda sid: {"package": package})
    monkeypatch.setattr(server.investigation, "add_discovery", lambda *args: None)
    monkeypatch.setattr(server.investigation, "load_call_scenario", lambda sid, name: {
        "name": name, "graph_fingerprint": "graph", "hook_fingerprint": "scope",
        "analysis": {"method_hits": [{"node_id": 1, "hits": 1}]}})
    bundle["methods"] = server.diff_scenarios("first", "second")
    bundle["graph"] = server.diff_call_graph_scenarios("test", "first", "second")
    result = sdk.compare(*inputs)["scenario_changes"]
    assert result["status"] == "compared"
    assert result["graph"]["counts"]["common_nodes"] == 1
