"""Verify the source installer in a clean checkout and an isolated client profile."""
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import tomllib


def main():
    root = Path(__file__).resolve().parents[1]
    windows = os.name == "nt"
    python = root / "pc/.venv" / ("Scripts/python.exe" if windows else "bin/python")
    if (root / "pc/.venv").exists():
        raise SystemExit("Run this installation check in a clean checkout without pc/.venv")
    with tempfile.TemporaryDirectory(prefix="rb-install-") as temp:
        profile = Path(temp) / "测试 profile"
        codex = profile / ".codex/config.toml"
        claude = profile / ".claude.json"
        codex.parent.mkdir(parents=True)
        codex.write_text('# fixture\n[mcp_servers.neighbor]\ncommand = "neighbor"\n', encoding="utf-8")
        claude.write_text('{"theme":"dark","mcpServers":{"neighbor":{"command":"neighbor"}}}', encoding="utf-8")
        env = dict(os.environ, HOME=str(profile), PYTHONPATH=str(root / "pc"),
                   PYTHONUTF8="1", RECONBRIDGE_WORKDIR=str(profile / "work"))
        if windows:
            env.update(USERPROFILE=str(profile), LOCALAPPDATA=str(profile / "Local"),
                       APPDATA=str(profile / "Roaming"))

        def configs():
            a = json.loads(claude.read_text(encoding="utf-8"))
            b = tomllib.loads(codex.read_text(encoding="utf-8"))
            assert a["theme"] == "dark" and "# fixture" in codex.read_text(encoding="utf-8")
            entries = [a["mcpServers"], b["mcp_servers"]]
            assert all(x["neighbor"] == {"command": "neighbor"} for x in entries)
            return entries

        for transport in ("adb", "wifi"):
            if windows:
                command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(root / "install.ps1"), "-Transport", transport, "-Target", "both"]
            else:
                command = [str(root / "install.sh"), transport, "both"]
            subprocess.run(command, cwd=root, env=env, check=True)
            for entries in configs():
                current = entries["reconbridge"]
                assert current["command"] == str(python) and current["args"] == ["-m", "reconbridge_mcp"]
                assert current["env"]["RECONBRIDGE_TRANSPORT"] == transport
            for client in (".claude", ".codex"):
                assert (profile / client / "skills/reconbridge/SKILL.md").is_file()
        sentinel = profile / "work/keep.txt"
        sentinel.parent.mkdir(exist_ok=True)
        sentinel.write_bytes(b"keep")
        subprocess.run([str(python), "-m", "reconbridge_mcp", "--unregister", "--target", "both"],
                       cwd=root, env=env, check=True)
        assert all("reconbridge" not in x for x in configs())
        assert all(not (profile / c / "skills/reconbridge").exists() for c in (".claude", ".codex"))
        assert sentinel.read_bytes() == b"keep"
        installed_python = subprocess.check_output([str(python), "--version"], env=env, text=True).strip()
        print(json.dumps({"platform": platform.platform(), "python": installed_python,
                          "installed": True, "reregistered": True, "unregistered": True,
                          "neighbor_configs_preserved": True, "work_preserved": True}))


if __name__ == "__main__":
    main()
