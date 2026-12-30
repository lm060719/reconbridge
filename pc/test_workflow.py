import json
import shlex
import sys
import zipfile
from pathlib import Path
import pytest
from reconbridge_mcp import investigation, device_tools as device, ui_workflow as ui, async_analysis as asyncs, reports, server
from reconbridge_mcp.client import ReconError
from reconbridge_mcp.resource import LimitedProcessResult

PKG = "com.example.app"
XML = b'<hierarchy rotation="0"><node package="com.example.app" resource-id="com.example.app:id/go" text="Go" class="android.widget.Button" enabled="true" clickable="true" focused="true" bounds="[10,20][110,80]"/></hierarchy>'


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(investigation, "_ROOT", tmp_path/"sessions")
    monkeypatch.setattr(investigation, "_scan_artifacts", lambda _: {"apks":[],"libs":[],"jadx_dirs":[]})
    monkeypatch.setattr(ui.client,"get_recent",lambda **kwargs:{"latest_seq":0,"stream_id":"epoch","earliest_seq":1,
        "truncated":False,"cursor_reset":False,"events":[]})
    return investigation.create(PKG)["session_id"]


def test_tools_registered():
    names = {t.name for t in server.mcp._tool_manager.list_tools()}
    assert {"capture_ui","replay_ui_steps","configure_async_trace","correlate_async_events",
            "export_investigation_report","android_tool_status","analyze_apk_metadata","capture_perfetto"} <= names


def test_device_runner_preserves_binary_and_bounds():
    assert device.run_bytes([sys.executable,"-c","import sys;sys.stdout.buffer.write(bytes([0,255,13,10]))"]) == bytes([0,255,13,10])
    with pytest.raises(ReconError,match="output limit"):
        device.run_bytes([sys.executable,"-c","print('x'*10000)"],max_bytes=100)
    with pytest.raises(ReconError,match="timed out"):
        device.run_bytes([sys.executable,"-c","import time;time.sleep(10)"],timeout=.05)
    with pytest.raises(ReconError,match="failure"):
        device.run_bytes([sys.executable,"-c","import sys;sys.stderr.write('failure');sys.exit(1)"])


def test_remote_shell_quoting(monkeypatch):
    calls=[]
    monkeypatch.setattr(device,"adb_bytes",lambda *args,**kwargs: calls.append(args) or b"")
    device.shell("input","text","a'b;$(id)&xyz")
    assert shlex.split(calls[0][1]) == ["input","text","a'b;$(id)&xyz"]


@pytest.mark.parametrize("payload", [b"<!DOCTYPE x><hierarchy/>",b"<wrong/>",b'<hierarchy><node package="other.app"/></hierarchy>'])
def test_ui_invalid_inputs(payload):
    with pytest.raises(ValueError): ui.parse_hierarchy(payload,PKG)


def test_ui_ambiguous_selector_and_plan_validation(session, monkeypatch):
    tree=ui.parse_hierarchy(XML,PKG)
    tree["nodes"] *= 2
    with pytest.raises(ValueError,match="exactly one"): ui.select_node(tree,{"text":"Go"},PKG)
    monkeypatch.setattr(ui,"snapshot",lambda *a,**k: pytest.fail("preview must not contact device"))
    assert ui.replay_ui_steps(session,[{"action":"tap","selector":{"text":"Go"}}])["executed"] is False
    with pytest.raises(ValueError): ui.replay_ui_steps(session,[{"action":"tap","selector":{"text":"Go"}},{"action":"shell"}],True)
    with pytest.raises(ValueError): ui.validate_steps([{"action":"text","selector":{"text":"Go"},"text":"%s"}])


def test_ui_record_replay_and_stop_on_stale_precondition(session,monkeypatch):
    tree=ui.parse_hierarchy(XML,PKG)
    monkeypatch.setattr(ui,"snapshot",lambda *a,**k:(tree,XML,None))
    calls=[]
    monkeypatch.setattr(device,"shell",lambda *a,**k:calls.append(a) or b"")
    result=ui.replay_ui_steps(session,[{"action":"tap","selector":{"text":"Go"}}, {"action":"assert","selector":{"text":"Go"}}],True)
    assert result["ok"] and calls == [("input","tap","60","50")]
    assert "00-before.json" in result["files"] and "01-after.json" in result["files"]
    assert "00-events.json" in result["files"] and result["receipts"][0]["event_integrity"]["complete"]
    calls.clear()
    result=ui.replay_ui_steps(session,[{"action":"tap","selector":{"text":"Go"},"expected_hierarchy_sha256":"0"*64}],True)
    assert not result["ok"] and not calls and not result["receipts"][0]["input_attempted"]


def test_ui_uncertain_input_is_not_retried(session,monkeypatch):
    tree=ui.parse_hierarchy(XML,PKG)
    monkeypatch.setattr(ui,"snapshot",lambda *a,**k:(tree,XML,None))
    calls=[]
    def fail(*args,**kwargs):
        calls.append(args); raise ReconError("timeout")
    monkeypatch.setattr(device,"shell",fail)
    result=ui.replay_ui_steps(session,[{"action":"tap","selector":{"text":"Go"}}]*2,True)
    assert len(calls)==1 and result["receipts"][0]["effect_unknown"]
    assert result["receipts"][0]["error_code"] == "INPUT_CONFIRMATION_TIMEOUT"
    assert result["receipts"][0]["retryable"] is False


def test_snapshot_screenshot_and_cleanup(session,monkeypatch):
    calls=[]
    def shell(*args, **kwargs):
        calls.append(args)
        return XML if args[0] == "sh" else b""
    monkeypatch.setattr(device, "shell", shell)
    monkeypatch.setattr(device,"adb_bytes",lambda *a,**k: b"\x89PNG\r\n\x1a\npayload")
    result=ui.capture_ui(session)
    assert result["ok"] and "screenshot.png" in result["files"]
    assert calls[-1][:2] == ("rm","-f")


@pytest.mark.parametrize("outputs, expected_stage, taps", [
    ([XML, b"", XML], None, 1),
    ([XML, b"", b""], "after_snapshot", 1),
    ([b"", b""], "before_snapshot", 0),
    ([b"<broken"], "before_snapshot", 0),
])
def test_hierarchy_retry_never_repeats_input(session, monkeypatch, outputs, expected_stage, taps):
    reads = iter(outputs)
    calls = []

    def shell(*args, **kwargs):
        calls.append(args)
        return next(reads) if args[0] == "sh" else b""

    monkeypatch.setattr(device, "shell", shell)
    result = ui.replay_ui_steps(session, [{"action": "tap", "selector": {"text": "Go"}}],
                                execute=True, capture_events=False)
    receipt = result["receipts"][0]
    assert result["ok"] == (expected_stage is None)
    assert receipt.get("failure_stage") == expected_stage
    assert receipt["input_sent"] == bool(taps)
    assert sum(call[0] == "input" for call in calls) == taps
    dumps = [call[-1] for call in calls if call[0] == "uiautomator"]
    assert len(set(dumps)) == len(dumps) == len(outputs)
    assert dumps == [call[-1] for call in calls if call[0] == "rm"]
    if expected_stage is None:
        after = Path(result["artifact_dir"]) / "00-after.json"
        assert json.loads(after.read_text(encoding="utf-8"))["hierarchy_attempts"] == 2
    elif outputs[-1] == b"":
        assert "no hierarchy XML in 2 attempts" in receipt["error"]
        assert receipt["effect_unknown"] == bool(taps)


def test_perfetto_capture_and_cleanup(session,monkeypatch):
    calls=[]
    monkeypatch.setattr(device,"shell",lambda *a,**k:calls.append((a,k)) or b"")
    monkeypatch.setattr(device,"adb_bytes",lambda *a,**k:b"trace")
    result=device.capture_perfetto(session,seconds=2)
    assert result["ok"] and "trace.perfetto-trace" in result["files"]
    assert calls[0][0][0]=="perfetto" and calls[-1][0][:2]==("rm","-f")
    with pytest.raises(ValueError): device.capture_perfetto(session,seconds=61)


def event(span,role,phase="after",instance="instance",**extra):
    return {"package":PKG,"pid":42,"process_instance":instance,"seq":int(span),"stream_id":"epoch","phase":phase,
        "correlation":{"version":1,"span_id":span,"async":{"role":role,"namespace":"tasks","task_id":"ticket",**extra}}}


def test_async_explicit_identity_not_timestamps(session):
    enqueue=event("1","enqueue",enqueue_returned_successfully=True)
    execute=event("2","execute",status="matched",enqueue_span_id="1")
    result=asyncs.correlate_async_events(session,[execute,enqueue])
    assert result["edge_count"]==1 and result["analysis"]["complete"] is None
    execute["process_instance"]="other-process"
    assert not asyncs.correlate([enqueue,execute],PKG)["edges"]
    execute["process_instance"]="instance"
    execute["correlation"]["async"]["status"]="ambiguous"
    assert len(asyncs.correlate([enqueue,execute],PKG)["unresolved"])==1
    execute["correlation"]["async"]["status"]="matched"
    enqueue["correlation"]["async"]["enqueue_returned_successfully"]=False
    assert not asyncs.correlate([enqueue,execute],PKG)["edges"]


def test_async_replay_isolates_restarts_namespaces_and_partial_batches(session):
    old_enqueue = event("1", "enqueue", instance="old", enqueue_returned_successfully=True)
    old_execute = event("2", "execute", instance="old", status="matched", enqueue_span_id="1")
    new_enqueue = event("1", "enqueue", phase="before", enqueue_returned_successfully=True)
    new_execute = event("2", "execute", status="matched", enqueue_span_id="1")
    other_namespace = event("3", "execute", instance="old", namespace="other",
                            status="matched", enqueue_span_id="1")
    child_execute = event("2", "execute", instance="child", status="matched", enqueue_span_id="1")
    child_execute["pid"] = 43
    child_execute["package"] = PKG + ":worker"
    events = [new_execute, old_execute, child_execute, old_enqueue, other_namespace, new_enqueue]
    result = asyncs.correlate_async_events(session, events)["analysis"]
    assert [(e["from"], e["to"]) for e in result["edges"]] == [
        (["old", "42", "1"], ["old", "42", "2"])]
    assert {tuple(row["span"]) for row in result["unresolved"]} == {
        ("instance", "42", "2"), ("old", "42", "3"), ("child", "43", "2")}
    assert result["complete"] is None and result["upstream_loss"] == "unknown"


@pytest.mark.parametrize("field", ["task_id", "namespace"])
@pytest.mark.parametrize("value", [None, ""])
def test_async_partial_identity_remains_unresolved(field, value):
    enqueue = event("1", "enqueue", enqueue_returned_successfully=True)
    execute = event("2", "execute", status="matched", enqueue_span_id="1")
    for row in (enqueue, execute):
        link = row["correlation"]["async"]
        if value is None:
            del link[field]
        else:
            link[field] = value
    analysis = asyncs.correlate([execute, enqueue], PKG)
    assert analysis["edges"] == []
    assert [row["span"] for row in analysis["unresolved"]] == [["instance", "42", "2"]]


def test_async_config_is_explicit_append(monkeypatch):
    calls=[]
    monkeypatch.setattr(asyncs.client,"post_json",lambda path,body: calls.append((path,body)) or {"ok":True})
    result=asyncs.configure_async_trace(PKG,{"class":"app.Queue","method":"enqueue","task":"arg:0"},{"class":"app.Task","method":"run"})
    assert calls[0][1]["mode"]=="append" and calls[0][1]["targets"][1]["async_link"]["task"]=="this"
    assert result["runtime_effect_confirmed"] is False
    with pytest.raises(ValueError): asyncs.configure_async_trace(PKG,{"class":"A","method":"x","task":"ret"},{"class":"B","method":"run"})


def test_apkanalyzer_discovery_and_fixed_commands(tmp_path,monkeypatch):
    executable=tmp_path/"apkanalyzer"; executable.write_text("fixture")
    apk=tmp_path/"sample.apk"; apk.write_bytes(b"apk")
    monkeypatch.setenv("RECONBRIDGE_APKANALYZER",str(executable))
    calls=[]
    monkeypatch.setattr(device,"run_limited",lambda command,**kwargs:calls.append(command) or LimitedProcessResult(0,"manifest",False,False))
    assert device.analyze_apk_metadata(str(apk),"manifest")["ok"]
    assert calls[0][1:3]==["manifest","print"]
    with pytest.raises(ValueError): device.analyze_apk_metadata(str(apk),"shell")


def test_report_redaction_escaping_hashes_and_binary_exclusion(session,monkeypatch):
    folder=investigation._session_path(session).with_suffix(".workflow")/"example"
    folder.mkdir(parents=True)
    (folder/"record.json").write_text(json.dumps({"kind":"<script>alert(1)</script>","token":"secret","args":["private"],"ok":True}))
    (folder/"screenshot.png").write_bytes(b"raw secret")
    monkeypatch.setattr(reports.external,"toolchain_status",lambda:{"ready":True})
    result=reports.export_investigation_report(session)
    page=Path(result["report_html"]).read_text(encoding="utf-8")
    assert "<script>alert" not in page and "&lt;script&gt;" in page
    with zipfile.ZipFile(result["support_bundle"]) as archive:
        assert not any(name.endswith(".png") for name in archive.namelist())
        saved=archive.read("workflow/example/record.json").decode()
        assert "secret" not in saved and "private" not in saved
        manifest=json.loads(archive.read("manifest.json"))
        import hashlib
        for name,entry in manifest["files"].items(): assert hashlib.sha256(archive.read(name)).hexdigest()==entry["sha256"]
    assert result["uploaded"] is False and result["complete"] is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SDK launcher compatibility")
def test_windows_legacy_sdk_paths(tmp_path, monkeypatch):
    sdk = tmp_path / "Android SDK" / "cmdline-tools" / "13.0"
    tool = sdk / "bin" / "apkanalyzer.bat"
    jar = sdk / "lib" / "apkanalyzer-classpath.jar"
    jar.parent.mkdir(parents=True)
    jar.touch()
    tool.parent.mkdir()
    main = "com.android.tools.apk.analyzer.ApkAnalyzerCli"
    tool.write_text("set DEFAULT_JVM_OPTS=-Dcom.android.sdklib.toolsdir=%~dp0\\..\n" + main)
    apk = tmp_path / "有空格 的应用.apk"
    apk.write_bytes(b"fixture")
    monkeypatch.setenv("RECONBRIDGE_APKANALYZER", str(tool))
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "Java Home"))
    folders = []

    def check(argv, *, cwd, **kwargs):
        folders.append(Path(cwd))
        assert (Path(cwd) / argv[-1]).read_bytes() == apk.read_bytes()
        assert argv == [str(tmp_path / "Java Home/bin/java.exe"), f"-Dcom.android.sdklib.toolsdir={sdk}",
                        "-classpath", str(jar), main, "manifest", "permissions", "input.apk"]
        return LimitedProcessResult(0, "ok", False, False)

    monkeypatch.setattr(device, "run_limited", check)
    assert device.analyze_apk_metadata(str(apk), "permissions")["ok"]
    assert not folders[0].exists()


@pytest.mark.parametrize("scenario", ["file_count", "single_size", "total_size", "scan_count", "links_missing"])
def test_report_attachment_limits(session, tmp_path, scenario):
    workflow = investigation._session_path(session).with_suffix(".workflow")
    workflow.mkdir()
    mib = 1024 * 1024
    if scenario == "file_count":
        for i in range(101):
            (workflow / f"{i}.json").write_text("0")
    elif scenario == "single_size":
        (workflow / "fits.json").write_bytes(b'"' + b"a" * (2*mib - 2) + b'"')
        (workflow / "large.json").write_bytes(b'"' + b"a" * (2*mib - 1) + b'"')
        # Pretty-printing a compact JSON array can exceed the per-file limit.
        (workflow / "expands.json").write_bytes(b"[" + b"0," * 450000 + b"0]")
    elif scenario == "total_size":
        for i in range(9):
            (workflow / f"{i}.json").write_bytes(b'"' + b"a" * (2*mib - 2) + b'"')
    elif scenario == "scan_count":
        for i in range(501):
            (workflow / f"{i}.png").touch()
    else:
        outside = tmp_path / "outside"
        outside.mkdir()
        target = outside / "sentinel.json"
        target.write_text('{"sentinel":true}')
        try:
            (workflow / "file-link.json").symlink_to(target)
            (workflow / "dir-link").symlink_to(outside, target_is_directory=True)
            (workflow / "dangling.json").symlink_to(outside / "absent.json")
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows account lacks symbolic link privileges")
            raise
        record = {"files": {"removed.json": {}, "present.json": {}}}
        (workflow / "record.json").write_text(json.dumps(record))
        (workflow / "present.json").write_text("{}")

    result = reports.export_investigation_report(session)
    with zipfile.ZipFile(result["support_bundle"]) as archive:
        entries = {i.filename: i.file_size for i in archive.infolist() if i.filename.startswith("workflow/")}
    omissions = result["omissions"]
    assert result["ok"] and result["complete"] is None and not result["uploaded"]
    if scenario == "file_count":
        assert len(entries) == 100 and len(omissions) == 1
    elif scenario == "single_size":
        assert entries == {"workflow/fits.json": 2*mib}
        assert {o["path"] for o in omissions} == {"large.json", "expands.json"}
    elif scenario == "total_size":
        assert len(entries) == 8 and sum(entries.values()) == 16*mib and len(omissions) == 1
    elif scenario == "scan_count":
        reasons = [o["reason"] for o in omissions]
        assert not entries and reasons.count("raw/binary excluded") == 500 and reasons.count("file scan budget") == 1
    else:
        assert set(entries) == {"workflow/record.json", "workflow/present.json"}
        assert {o["path"]: o["reason"] for o in omissions} == {
            "removed.json": "recorded attachment missing", "file-link.json": "symlink/outside session",
            "dir-link": "symlink/outside session", "dangling.json": "symlink/outside session",
        }
