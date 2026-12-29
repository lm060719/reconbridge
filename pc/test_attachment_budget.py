from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

import pytest
from reconbridge_mcp import device_tools, investigation, reports, review, studio, ui_workflow
from reconbridge_mcp import workflow_artifacts as artifacts
from reconbridge_mcp.journal import Journal


@pytest.fixture
def bound(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path / "inv")
    monkeypatch.setattr(reports.settings, "workdir", tmp_path)
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[]})
    monkeypatch.setattr(reports.external, "toolchain_status", lambda: {})
    doc = {"session": investigation.create("org.demo")}
    journal = Journal(tmp_path / ".studio")
    def configure(limit):
        journal.annotate(doc, {"attachment_budget_bytes":limit})
        return doc["session"]["session_id"]
    return configure


def test_competing_writers_and_incomplete_receipt(bound):
    sid = bound(10)
    first = artifacts.create(sid, "ui_snapshot")
    second = artifacts.create(sid, "ui_snapshot")
    gate = threading.Barrier(2)
    def attempt(pair):
        gate.wait(timeout=3)
        return artifacts.write(*pair, "sample.json", b'{"x":1}')
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, (first, second))) == [False, True]
    doc = reports.preview_report(sid)["report"]
    assert len([i for i in doc["omissions"] if i["reason"] == "workflow pending or interrupted"]) == 2
    results = [artifacts.finish(*pair) for pair in (first, second)]
    assert sum(r["attachment_bytes"] for r in results) == 7
    reviewed = review.review(reports.preview_report(sid)["report"])
    assert reviewed["integrity"] == "partial"
    assert reviewed["gaps"][0]["reason"] == "attachment_budget_bytes"
    assert reviewed["gaps"][0]["used"] == 7


def test_capture_before_input_stops_on_full_budget(bound, monkeypatch):
    sid = bound(0)
    monkeypatch.setattr(ui_workflow, "snapshot", lambda *_: ({"hierarchy_sha256":"a"*64}, b"", None))
    monkeypatch.setattr(device_tools, "shell", lambda *a, **kw: pytest.fail("unexpected input"))
    result = ui_workflow.replay_ui_steps(sid, [{"action":"key","key":"ENTER"}], True, False)
    assert not result["ok"] and not result["receipts"][0]["input_attempted"]
    assert result["attachment_bytes"] == 0
    assert json.loads((Path(result["artifact_dir"]) / "record.json").read_bytes())["skipped_attachments"]


def test_oversized_perfetto_and_unconfirmed_cleanup(bound, monkeypatch):
    sid = bound(3)
    def shell(*args, **kw):
        if args[0] == "rm":
            raise OSError("transport gone")
        return b""
    monkeypatch.setattr(device_tools, "shell", shell)
    monkeypatch.setattr(device_tools, "adb_bytes", lambda *a, **kw: b"trace")
    result = device_tools.capture_perfetto(sid)
    assert not result["ok"] and not result["files"]
    assert result["remote_cleanup"] == "unconfirmed"
    doc = reports.preview_report(sid)["report"]
    assert review.review(doc)["pending_cleanup"] == result["pending_cleanup"]
    assert result["pending_cleanup"][0] in studio.render(doc)


def test_negative_budget_rejected(bound):
    with pytest.raises(ValueError):
        bound(-1)
