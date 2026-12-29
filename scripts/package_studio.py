"""Build and smoke-test the device-independent Python Studio distribution."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipapp

ROOT = Path(__file__).resolve().parents[1]


def build(output):
    output.mkdir(parents=True, exist_ok=True)
    archive = output / "reconbridge-studio.pyz"
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        package = work / "src/reconbridge_mcp"
        package.mkdir(parents=True)
        for name in ("__init__", "review", "journal", "studio", "imports"):
            shutil.copyfile(ROOT / "pc/reconbridge_mcp" / (name + ".py"), package / (name + ".py"))
        (package.parent / "__main__.py").write_text(
            "from reconbridge_mcp.studio import main\nimport sys\nmain(sys.argv[1:])\n", encoding="utf-8")
        candidate = work / archive.name
        zipapp.create_archive(package.parent, candidate, compressed=True)
        samples = ROOT / "pc/samples/studio"
        page = work / "sample.html"
        dashboard = work / "sessions.html"
        comparison = work / "comparison.json"
        visual = work / "comparison.html"
        def run(*args):
            subprocess.run([sys.executable, "-I", str(candidate), *args], check=True,
                           cwd=work, timeout=30)
        run(samples / "complete.json", "--include", samples / "gap.json", "--html", "--out", dashboard)
        run(samples / "gap.json", "--html", "--out", page)
        run(samples / "complete.json", "--compare", samples / "gap.json", "--out", comparison)
        run(samples / "complete.json", "--compare", samples / "gap.json", "--html", "--out", visual)
        if "差值 +10 ms" not in visual.read_text("utf-8"):
            raise RuntimeError("missing visual comparison")
        if "recorded attachment missing" not in page.read_text("utf-8"):
            raise RuntimeError("missing attachment not reported")
        if json.loads(comparison.read_bytes())["median_delta"] != {"cold_start_ms": 10}:
            raise RuntimeError("unexpected comparison")
        files = [candidate, page, dashboard, comparison, visual, samples / "gap.json", samples / "complete.json"]
        manifest = {"schema_version": 2, "python": sys.version.split()[0], "device_tests": "deferred",
                    "files": {}}
        for file in files:
            dest = output / file.name
            shutil.copyfile(file, dest)
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            if digest != hashlib.sha256(file.read_bytes()).hexdigest():
                raise RuntimeError("copy integrity failure")
            manifest["files"][file.name] = digest
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    build(ROOT / "dist/studio-offline")
