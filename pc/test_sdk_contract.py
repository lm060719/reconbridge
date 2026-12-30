"""Wire contract checks using synthetic local documents only."""
import json
from pathlib import Path

import pytest

from reconbridge_mcp import profiles, sdk, studio
from reconbridge_mcp.stdio import StreamSafeFastMCP


SAMPLES = Path(__file__).parent / "samples/studio"


def request(operation, **params):
    return {"api_version": 1, "operation": operation, "params": params}


@pytest.mark.asyncio
async def test_all_offline_operations(tmp_path, monkeypatch):
    monkeypatch.setenv("RECONBRIDGE_PROFILE", "lite")
    app = StreamSafeFastMCP("offline-contract")
    profiles.configure(app)
    left, right = [json.loads((SAMPLES / name).read_bytes()) for name in ("complete.json", "gap.json")]
    docs = [left, right]
    params = dict(before=left, after=right)
    requests = [
        request("capabilities"), request("analyze", report=left), request("migrate", report=right),
        request("matrix", documents=docs), request("compare", **params),
        request("render", report=left), request("render_comparison", **params),
        request("dashboard", documents=docs),
        request("plugin_compatibility", manifest={"name":"count", "min_schema":1, "max_schema":2,
                                                   "requires":["runs"], "capabilities":["review"]}),
        request("normalize_receipt", receipt={"ok":False, "input_attempted":True, "retryable":True}),
        request("negotiate", health={"capabilities":{"demo":1}}, required={"demo":2}),
    ]
    assert sorted(row["operation"] for row in requests) == sdk.capabilities()["operations"]
    for i, req in enumerate(requests + [request("analyze", report={"events": [], "schema_version":99}),
                                       request("load", path="no"), request("compare")]):
        original = json.dumps(req)
        result = sdk.execute(req)
        assert result["ok"] == (i < len(requests))
        assert json.dumps(req) == original
        assert await app._tool_manager.call_tool("sdk_request", {"request":req}) == result
        path = tmp_path / f"req{i}.json"
        out = tmp_path / f"response{i}.json"
        path.write_text(original, "utf8")
        args = ["--request", str(path), "--out", str(out)]
        if result["ok"]:
            studio.main(args)
        else:
            with pytest.raises(SystemExit) as exc:
                studio.main(args)
            assert exc.value.code == 2
        assert json.loads(out.read_bytes()) == result


def test_legacy_receipt_unknown_effect_and_round_trip():
    step = dict(ok=False, input_attempted=True, failure_stage="input", error="timeout", retryable=True)
    doc = dict(schema_version=1, session={"session_id":"old"}, artifacts=[
        dict(artifact_id="a", kind="ui_replay", receipts=[step])])
    result = sdk.analyze(doc)
    receipt = result["receipts"][0]["receipt"]
    assert receipt["effect_unknown"] and not receipt["retryable"]
    assert receipt["stage"] == "input" and receipt["message"] == "timeout"
    assert result == sdk.analyze(result)
    assert "禁止自动重试" in sdk.render(result)
    assert step["retryable"]
    with pytest.raises(ValueError):
        sdk.normalize_receipt({"ok":True, "no_effect":True})


def test_negotiation_plugin_scope():
    reqs = {"a":1, "b":1, "c":2, "d":1, "e":1}
    assert sdk.negotiate({"capabilities":{"a":1,"c":1,"d":2,"e":True}}, reqs, ["d"]) == {
        "a":"ready","b":"unsupported","c":"version_mismatch","d":"not_loaded","e":"version_mismatch"}
    spec = dict(name="test", min_schema=1, max_schema=2, requires=["receipts"], capabilities=["receipts"])
    assert sdk.plugin_compatibility(spec) == "ready"
    assert sdk.plugin_compatibility(dict(spec, max_schema=1)) == "version_mismatch"
    bad = dict(spec, capabilities=["future"])
    assert sdk.plugin_compatibility(bad) == "unsupported"
    plugins = sdk.ReviewPlugins()
    with pytest.raises(ValueError):
        plugins.register(bad, print)
    plugins.register(spec, lambda data: sorted(data))
    assert plugins.run({"session":{}}) == {"test":["receipts"]}


@pytest.mark.parametrize("req,code", [
    ({"api_version": True}, "API_VERSION_MISMATCH"),
    (request("analyze", report={"schema_version":True}), "SCHEMA_VERSION_MISMATCH"),
    (request("render", report={"session":None}), "INVALID_DATA"),
    (request("migrate", report={"session":{}, "events":[None]}), "INVALID_DATA"),
    (request("migrate", report={"session":{}, "tracks":[{}]}), "INVALID_DATA"),
    (request("matrix", documents="path"), "INVALID_REQUEST"),
    (request("with_apk", path="x"), "UNSUPPORTED_OPERATION"),
    (request("render", report={}, callback="x"), "INVALID_REQUEST"),
])
def test_bad_wire_requests(req, code):
    result = sdk.execute(req)
    assert not result["ok"] and result["error_code"] == code
    assert not result["retryable"] and not result["input_attempted"]


def test_cli_bad_json_and_exclusive_write(tmp_path):
    request_file, output = tmp_path / "request", tmp_path / "out"
    request_file.write_bytes(b"{")
    args = ["--request", str(request_file), "--out", str(output)]
    with pytest.raises(SystemExit):
        studio.main(args)
    assert json.loads(output.read_bytes())["error_code"] == "INVALID_JSON"
    with pytest.raises(FileExistsError):
        studio.main(args)
