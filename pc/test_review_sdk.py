import json
from pathlib import Path

import pytest

from reconbridge_mcp import profiles, sdk, studio
from reconbridge_mcp.stdio import StreamSafeFastMCP


@pytest.mark.asyncio
async def test_same_document_through_sdk_mcp_and_cli(tmp_path):
    samples = Path(__file__).parent / "samples/studio"
    paths = [samples / name for name in ("complete.json", "gap.json")]
    docs = [sdk.load(p) for p in paths]
    before = json.dumps(docs)
    app = StreamSafeFastMCP("sdk-test")
    profiles.configure(app)
    result = await app._tool_manager.call_tool("compare_reports", dict(before=docs[0], after=docs[1]))
    file = tmp_path / "diff.json"
    studio.main([str(paths[0]), "--compare", str(paths[1]), "--out", str(file)])
    assert result == sdk.compare(*docs) == json.loads(file.read_bytes())
    inventory = await app._tool_manager.call_tool("capability_inventory", {})
    assert inventory["review_sdk"] == sdk.capabilities()
    assert json.dumps(docs) == before


def test_plugin_cannot_mutate_other_reader_input():
    plugins = sdk.ReviewPlugins()
    spec = dict(name="first", min_schema=1, max_schema=2, requires=["runs"])
    plugins.register(spec, lambda data: data["runs"].clear())
    plugins.register(dict(spec, name="second"), lambda data: len(data["runs"]))
    doc = {"session": {}, "runs": [{"ok": True}]}
    assert plugins.run(doc)["second"] == 1 and len(doc["runs"]) == 1
    with pytest.raises(ValueError):
        plugins.register(dict(spec, requires="runs"), print)
    with pytest.raises(ValueError):
        plugins.register(dict(spec, name=""), print)
