"""No real ADB calls: all subprocess invocations are intercepted."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from reconbridge_mcp import performance as perf, review


def gfx(frames=20, jank=3, pid=45, since=1000):
    return (f"** Graphics info for pid {pid} [org.demo] **\nStats since: {since}ns\n"
            f"Total frames rendered: {frames}\nJanky frames: {jank} (10%)\n"
            "Janky frames (legacy): 123 (90%)\n")


@pytest.fixture
def fake(monkeypatch):
    calls = []
    replies = {"launch": "Status: ok\nLaunchState: COLD\nActivity: org.demo/.Main\nTotalTime: 321\n",
               "gfx": [gfx(5, 1), gfx()], "memory": "** MEMINFO in pid 45 [org.demo] **\nTOTAL RSS: 4096"}
    def run(args, **kwargs):
        assert args[:2] == ["adb", "-s"] and args[3] == "shell" and kwargs["check"]
        calls.append(args)
        if args[2] == "off":
            raise subprocess.CalledProcessError(1, args)
        cmd = args[4:]
        if cmd[0] == "getprop":
            value = "demo"
        elif cmd[0] == "pm":
            value = "package:org.demo versionCode:21"
        elif cmd[0] == "am":
            assert cmd == ["am", "start", "-W", "-n", "org.demo/.Main"]
            value = replies["launch"]
        elif cmd == ["dumpsys", "gfxinfo", "org.demo"]:
            value = replies["gfx"].pop(0)
        else:
            assert cmd == ["dumpsys", "meminfo", "org.demo"]
            value = replies["memory"]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(stdout=value.encode())
    monkeypatch.setattr(perf.subprocess, "run", run)
    return calls, replies


def read(result):
    return json.loads(Path(result["report"]).read_bytes())


def test_no_launch_by_default(fake, tmp_path):
    calls, _ = fake
    off, active = perf.sample(["off", "ok"], "org.demo", tmp_path, window=.1)
    assert not off["complete"] and active["complete"]
    assert all(call[4] != "am" for call in calls)
    assert sum(c[2] == "off" for c in calls) == 1
    data = review.review(read(active))
    assert data["performance"]["rendered_frames"]["median"] == 15
    assert data["performance"]["janky_frames"]["median"] == 2
    assert data["performance"]["dropped_frames"]["median"] is None
    assert data["performance"]["rss_mib"]["median"] == 4
    assert len(data["performance"]["jank_pct"]["samples"][0]["ref"]) == 2


def test_startup_timeout_not_replayed(fake, tmp_path):
    calls, responses = fake
    responses["launch"] = subprocess.TimeoutExpired("launch", 1)
    result, = perf.sample(["a"], "org.demo", tmp_path, activity=".Main", rounds=3)
    data = read(result)
    assert sum(c[4] == "am" for c in calls) == 1
    assert not result["complete"] and data["runs"][0]["effect_unknown"]
    assert review.review(data)["failed_rounds"] == [0]


@pytest.mark.parametrize("last", [gfx(5, 1), gfx(since=9000), gfx(3, 1)])
def test_bad_frames_keep_other_metrics(fake, tmp_path, last):
    fake[1]["gfx"][1] = last
    result, = perf.sample(["a"], "org.demo", tmp_path, window=.1, activity=".Main")
    metrics = review.review(read(result))["performance"]
    assert not result["complete"] and metrics["cold_start_ms"]["median"] == 321
    assert metrics["jank_pct"]["median"] is None and metrics["rss_mib"]["median"] == 4


@pytest.mark.parametrize("state", ["WARM", "HOT", "COLD"])
def test_launch_state(fake, state):
    output = fake[1]["launch"].replace("COLD", state)
    assert perf.parse_launch(output, "org.demo")[state.lower()+"_start_ms"] == 321
    with pytest.raises(ValueError):
        perf.parse_launch(output, "org.another")
    with pytest.raises(ValueError):
        perf.parse_launch(output.replace(state, "UNKNOWN"), "org.demo")


def test_abort_before_any_query(fake, tmp_path):
    with pytest.raises(ValueError):
        perf.sample(["a"], "org.demo", tmp_path, activity=".Main;id")
    assert fake[0] == []


def test_comparison_samples_and_links():
    import re
    from reconbridge_mcp import studio
    samples = Path(__file__).parent / "samples/studio"
    a, b = [json.loads((samples / (name+".json")).read_bytes()) for name in ("complete", "gap")]
    b["session"]["version"] = "<script>alert(1)</script>"
    page = studio.render_comparison(a, b)
    assert "<script>" not in page and "差值 +10 ms" in page and "失败轮次 4" in page
    ids = re.findall(' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert set(re.findall('href="#([^"]+)"', page)) <= set(ids)
    b["session"]["android"] = "16"
    incompatible = studio.render_comparison(a, b)
    assert "已暂停计算差值" in incompatible and "差值 +10 ms" not in incompatible


def test_missing_graphics_preserves_memory(fake, tmp_path):
    fake[1]["gfx"] = ["unsupported"]
    result, = perf.sample(["a"], "org.demo", tmp_path, window=.1)
    data = review.review(read(result))
    assert data["performance"]["rss_mib"]["median"] == 4
    assert data["performance"]["jank_pct"]["n"] == 0
    assert data["integrity"] == "partial"


def test_interrupted_round_keeps_earlier_sources(fake, tmp_path):
    fake[1]["memory"] = subprocess.TimeoutExpired("memory", 1)
    result, = perf.sample(["a"], "org.demo", tmp_path, window=.1, activity=".Main")
    data = review.review(read(result))
    assert data["failed_rounds"] == [0]
    assert data["performance"]["cold_start_ms"]["median"] == 321
    assert data["performance"]["rss_mib"]["n"] == 0


def test_launch_timeout_blocks_fresh_invocation(fake, tmp_path):
    from reconbridge_mcp.sdk import Workspace
    calls, replies = fake
    replies["launch"] = subprocess.TimeoutExpired("launch", 1)
    ws = Workspace(tmp_path)
    for _ in range(2):
        result, = perf.sample(["a"], "org.demo", tmp_path, activity=".Main", workspace=ws)
        assert not result["complete"]
    assert sum(cmd[4] == "am" for cmd in calls) == 1
    assert any(t["pending_verification"] for t in ws.overview("org.demo", "a")["tasks"])
