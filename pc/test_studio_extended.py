import base64
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
import zipfile

import pytest
from reconbridge_mcp import imports, sdk, studio

S = Path(__file__).parent / "samples/studio"


def test_interactive_is_opt_in(tmp_path):
    output = tmp_path / "out.html"
    studio.main([str(S / "gap.json"), "--interactive", "--out", str(output)])
    page = output.read_text("utf8")
    script, = re.findall("<script>(.*?)</script>", page, re.S)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in page
    assert "<script>" not in sdk.render(sdk.load(S / "gap.json"))
    assert "<script>bad" not in sdk.interactive(sdk.render({"session": {"package": "<script>bad"}}))


def test_clock_domain_and_radius():
    def doc(device, unix):
        anchor = dict(device_id=device, trace_id="t", boot_ns=100, unix_ns=unix,
                      radius_ns=20, uncertainty_ns=10)
        return dict(session=dict(device_id=device, clock_anchors=[anchor]), events=[
            dict(source="Perfetto", trace_id="t", boot_ns=90, kind="x"),
            dict(source="Perfetto", trace_id="t", boot_ns=121),
            dict(source="Perfetto", trace_id="t", boot_ns=110, device_id="other")])
    a, b = doc("a", 300), doc("b", 200)
    timeline = sdk.compare(a, b)["calibrated_timeline"]
    assert [p["unix_ns"] for p in timeline] == [190, 290]
    for page in (sdk.dashboard([a,b]), sdk.render_comparison(a,b)):
        assert "校准时间线" in page
        assert set(re.findall('href="#([^"]+)"', page)) <= set(re.findall(' id="([^"]+)"', page))
    a["session"]["clock_anchors"] *= 2
    with pytest.raises(ValueError, match="anchor"):
        sdk.compare(a, b)


def test_packaged_markers(tmp_path, monkeypatch):
    binary = tmp_path / "aapt2.exe"
    binary.touch()
    monkeypatch.setattr(imports.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=b"package: name='org.demo' versionCode='1' versionName='1'"))
    docs = []
    for version in ("1", "2"):
        path = tmp_path / (version + ".apk")
        with zipfile.ZipFile(path, "w") as z:
            for name in ("classes.dex", "assets/x.jar", "res/raw/a.bin"):
                z.writestr(name, version)
            z.writestr("META-INF/maven/example/base/pom.properties",
                       "groupId=example\nartifactId=base\nversion=" + version)
            z.writestr("META-INF/maven/example/feature/pom.properties", "version=2")
        docs.append(sdk.with_dependencies(dict(session={}, apk=imports.apk_metadata(path, binary)),
                                          S / "dependencies-before.json"))
    result = sdk.compare(*docs)
    assert len(result["changes"]["embedded"]["modified"]) == 3
    first, second = [r["packaged_evidence"] for r in result["reports"]]
    assert first["matched"] == ["example:base"] and first["invalid_markers"]
    assert second["unconfirmed"] == ["example:feature"]
    assert second["version_mismatch"]["example:base"]["packaged"] == ["2"]


def test_scenario_metadata_conflict():
    docs = [sdk.load(S / name) for name in ("complete.json", "gap.json")]
    bundle = json.loads((S / "scenario-diffs.json").read_bytes())
    for doc, key in zip(docs, ("before", "after")):
        source = bundle[key]
        doc["session"]["scenario_refs"] = {"methods": dict(source, name=source["methods"], complete=True)}
    result = sdk.compare(*docs, bundle)["scenario_changes"]
    assert result["methods"]["binding"] == "matched_session_refs"
    assert result["graph"]["binding"] == "declared"
    docs[1]["session"]["scenario_refs"]["methods"]["version"] = "other"
    result = sdk.compare(*docs, bundle)["scenario_changes"]
    assert result["status"] == "partial" and "counts" not in result["methods"]


def test_compare_incident_markers_and_project(tmp_path):
    path = tmp_path / "events"
    path.write_text("am_crash: [0,12,org.example.demo,hidden]")
    out = tmp_path / "out"
    studio.main([str(S / "complete.json"), "--compare", str(S / "gap.json"),
                 "--compare-event-log", str(path), "--out", str(out)])
    result = json.loads(out.read_bytes())
    assert result["incident_counts"] == {"am_crash": [None, 1], "am_anr": [None, 0]}
    a, b = result["reports"]
    a["session"]["project_id"] = "unrelated"
    assert not sdk.compare(a, b)["median_delta"]
    assert "hidden" not in out.read_text("utf8")


@pytest.mark.asyncio
async def test_matrix_consistent_across_interfaces(tmp_path):
    from reconbridge_mcp import profiles
    from reconbridge_mcp.stdio import StreamSafeFastMCP

    app = StreamSafeFastMCP("compatibility")
    profiles.configure(app)
    paths = [S / "complete.json", S / "gap.json"]
    docs = [sdk.load(path) for path in paths]
    result = await app._tool_manager.call_tool("compatibility_matrix", {"reports": docs})
    out = tmp_path / "coverage.json"
    studio.main([str(paths[0]), "--matrix", "--include", str(paths[1]), "--out", str(out)])
    assert json.loads(out.read_bytes()) == result == {"rows": sdk.compatibility_matrix(docs)}
    assert result["rows"][1]["failed_rounds"] == [3]
    assert result["rows"][1]["valid"] == 3
    docs[0]["session"]["transport"] = "usb"
    docs[1]["session"]["transport"] = "wireless_adb"
    assert not sdk.compare(*docs)["median_delta"]
    docs[0]["session"]["device_type"] = "<script>demo</script>"
    assert "<script>" not in sdk.dashboard(docs)
    with pytest.raises(ValueError):
        sdk.compatibility_matrix([])
