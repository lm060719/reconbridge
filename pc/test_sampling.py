import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from reconbridge_mcp import sampling, review


def test_memory_device_isolation(tmp_path, monkeypatch):
    calls = []
    barrier = threading.Barrier(2)
    def fake(args, **options):
        serial = args[2]
        assert args == ["adb", "-s", serial, "shell", "dumpsys", "meminfo", "org.demo"]
        assert options["timeout"] <= 5
        calls.append(serial)
        if calls.count(serial) == 1:
            barrier.wait(timeout=3)
        if serial == "bad":
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout=b"** MEMINFO in pid 14 [org.demo] **\n Java Heap: 1024\n TOTAL PSS: 1234 TOTAL RSS: 2048")
    monkeypatch.setattr(sampling.subprocess, "run", fake)
    a, b = sampling.sample_devices(["bad", "ok"], "org.demo", tmp_path, interval=.1, count=2)
    assert calls.count("bad") == 1 and calls.count("ok") == 2
    assert not a["complete"] and b["complete"] and a["gaps"][0]["first_missing"] == 0
    assert Path(a["report"]).parent != Path(b["report"]).parent
    d = json.loads(Path(b["report"]).read_bytes())
    assert d["events"][0]["java_mb"] == 1
    assert review.review(d)["performance"]["peak_memory_mb"]["median"] == 2


def test_restart_cancel_and_validation(tmp_path, monkeypatch):
    values = iter([1, 2])
    monkeypatch.setattr(sampling, "read_memory", lambda *a: {"pid":next(values), "rss_mib": 1})
    item, = sampling.sample_devices(["test"], "org.demo", tmp_path, interval=.1)
    assert item["gaps"][0]["reason"] == "process changed"
    cancel = threading.Event()
    cancel.set()
    item, = sampling.sample_devices(["test"], "org.demo", tmp_path, cancel=cancel)
    assert item["samples"] == 0 and item["gaps"][0]["reason"] == "cancelled"
    with pytest.raises(ValueError):
        sampling.sample_devices(["test", "test"], "org.demo", tmp_path)
    with pytest.raises(ValueError):
        sampling.parse_memory("** MEMINFO in pid 42 [wrong] **\nJava Heap: 1", "org.demo")


def test_subprocess_memory_not_mixed():
    sample = sampling.parse_memory("** MEMINFO in pid 9 [org.demo:sub] **\n TOTAL RSS: 999\n"
                                   "** MEMINFO in pid 1 [org.demo] **\n Java Heap: 2048", "org.demo")
    assert sample == {"java_mb": 2, "pid": 1}
