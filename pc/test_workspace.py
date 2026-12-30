import threading

import pytest

from reconbridge_mcp import sdk, dependencies, profiles
from reconbridge_mcp.settings import settings
from reconbridge_mcp.stdio import StreamSafeFastMCP


def create(ws, device, effect=False):
    step = dict(effect=effect, reader="check", input_summary="test", expected="ref")
    task = ws.checkpoint("p", device, "org.demo", "proc", "create", payload={"steps": [step]})
    return dict(device=device, package="org.demo", instance="proc", task_id=task["task_id"],
                revision=task["revision"], action="read")


def test_parallel_reads_and_stale_request(tmp_path):
    ws = sdk.Workspace(tmp_path)
    a, b, c = create(ws, "a"), create(ws, "b"), create(ws, "a", True)
    gate = threading.Barrier(2)
    def read(project, device, package, instance, deadline):
        gate.wait(timeout=3)
        if device == "a":
            raise OSError("private")
        return "saved"
    results = ws.batch("p", [a,b,c], readers={"check": read})
    assert [r["ok"] for r in results] == [False, True, False]
    assert results[0]["state"] == "paused" and results[1]["state"] == "done"
    assert next(t for t in ws.overview("p", "a")["tasks"] if t["task_id"] == c["task_id"])["state"] == "ready"
    assert not ws.batch("p", [dict(b, action="cancel")])[0]["ok"]
    with pytest.raises(ValueError):
        ws.batch("p", [a])
    with pytest.raises(ValueError):
        ws.batch("p", [a,a], readers={"check": read})


@pytest.mark.asyncio
async def test_mcp_batch_and_live_status(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "workdir", tmp_path)
    ws = sdk.Workspace(tmp_path / ".studio")
    items = [dict(create(ws, d), action="pause") for d in ("a", "b")]
    app = StreamSafeFastMCP("workspace")
    profiles.configure(app)
    response = await app._tool_manager.call_tool("task_batch", {"project":"p", "items":items})
    assert all(r["state"] == "paused" for r in response["results"])
    rows = []
    def offline(path):
        raise OSError("unavailable")
    assert not ws.watch("p", "a", "service", offline, rows.append, duration=1)
    assert rows[0]["tasks"][0]["state"] == "paused"
    assert len(rows[0]["tasks"]) == 1


def test_unmarked_artifact_match_and_collision():
    from pathlib import Path
    graph = dependencies.load_graph(Path(__file__).parent / "samples/studio/dependencies-before.json")
    sha = "b"*64
    nodes = list(graph["nodes"])
    graph["nodes"][nodes[0]]["artifact_sha256"] = [sha]
    apk = {"embedded":{"assets/lib.jar":sha}}
    result = dependencies.packaged_evidence(graph, apk)
    assert result["exact_files"] == {"assets/lib.jar":nodes[0]}
    graph["nodes"][nodes[1]]["artifact_sha256"] = [sha]
    result = dependencies.packaged_evidence(graph, apk)
    assert not result["matched"] and result["ambiguous_files"]
