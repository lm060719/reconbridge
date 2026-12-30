"""Build and smoke-test the device-independent Python Studio distribution."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def build(output):
    output.mkdir(parents=True, exist_ok=True)
    archive = output / "reconbridge-studio.pyz"
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        package = work / "src/reconbridge_mcp"
        package.mkdir(parents=True)
        for name in ("__init__", "sdk", "contracts", "review", "journal", "monitor", "workspace", "studio", "imports", "trace_metrics", "dependencies", "scenario_review"):
            source = (ROOT / "pc/reconbridge_mcp" / (name + ".py")).read_text(encoding="utf-8-sig")
            (package / (name + ".py")).write_bytes(source.encode("utf-8"))
        (package.parent / "__main__.py").write_text(
            "from reconbridge_mcp.studio import main\nimport sys\nmain(sys.argv[1:])\n", encoding="utf-8")
        candidate = work / archive.name
        with zipfile.ZipFile(candidate, "w") as archive_file:
            for path in sorted(package.parent.rglob("*.py")):
                entry = zipfile.ZipInfo(path.relative_to(package.parent).as_posix())
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive_file.writestr(entry, path.read_text(encoding="utf-8").encode("utf-8"),
                                      compress_type=zipfile.ZIP_DEFLATED)
        samples = ROOT / "pc/samples/studio"
        page = work / "sample.html"
        dashboard = work / "sessions.html"
        scheduling = work / "scheduling.html"
        comparison = work / "comparison.json"
        visual = work / "comparison.html"
        def run(*args):
            subprocess.run([sys.executable, "-I", str(candidate), *args], check=True,
                           cwd=work, timeout=30)
        run(samples / "complete.json", "--include", samples / "gap.json", "--html", "--out", dashboard)
        run(samples / "scheduling.json", "--html", "--out", scheduling)
        if "12 ms" not in scheduling.read_text("utf-8"):
            raise RuntimeError("missing scheduler intervals")
        run(samples / "gap.json", "--html", "--out", page)
        run(samples / "complete.json", "--compare", samples / "gap.json", "--out", comparison)
        run(samples / "complete.json", "--compare", samples / "gap.json", "--html", "--out", visual)
        if "差值 +10 ms" not in visual.read_text("utf-8"):
            raise RuntimeError("missing visual comparison")
        if "recorded attachment missing" not in page.read_text("utf-8"):
            raise RuntimeError("missing attachment not reported")
        if json.loads(comparison.read_bytes())["median_delta"] != {"cold_start_ms": 10}:
            raise RuntimeError("unexpected comparison")
        graphs = [samples / f"dependencies-{side}.json" for side in ("before", "after")]
        dependency_page = work / "dependency-comparison.html"
        run(samples / "complete.json", "--dependencies", graphs[0], "--compare", samples / "gap.json",
            "--compare-dependencies", graphs[1], "--html", "--out", dependency_page)
        content = dependency_page.read_text("utf-8")
        if not all(name in content for name in ("example:base", "example:extra")):
            raise RuntimeError("missing dependency changes")
        scenario_page = work / "scenario-comparison.html"
        scenarios = samples / "scenario-diffs.json"
        run(samples / "complete.json", "--compare", samples / "gap.json", "--scenario-diffs",
            scenarios, "--html", "--out", scenario_page)
        if "参数有变化的共同方法 1 个" not in scenario_page.read_text("utf-8"):
            raise RuntimeError("missing scenario comparison")
        live = work / "interactive.html"
        run(samples / "complete.json", "--include", samples / "gap.json", "--include",
            samples / "scheduling.json", "--interactive", "--out", live)
        if "script-src 'sha256-" not in live.read_text("utf-8"):
            raise RuntimeError("missing interactive Studio")
        matrix = work / "compatibility.json"
        run(samples / "complete.json", "--include", samples / "gap.json", "--include",
            samples / "scheduling.json", "--matrix", "--out", matrix)
        rows = json.loads(matrix.read_bytes())["rows"]
        if len(rows) != 3 or rows[2]["metrics"]["main_lock_wait_max_ms"]["median"] != 7:
            raise RuntimeError("missing session diagnostics")
        request = work / "sdk-request.json"
        response = work / "sdk-response.json"
        request.write_text(json.dumps({"api_version": 1, "operation": "capabilities"}), encoding="utf-8")
        run("--request", request, "--out", response)
        if json.loads(response.read_bytes())["result"]["api_version"] != 1:
            raise RuntimeError("SDK request contract mismatch")
        files = [request, response, matrix, live, scenario_page, scenarios, dependency_page, *graphs, candidate, page, dashboard, comparison, visual, scheduling, samples / "scheduling.json", samples / "gap.json", samples / "complete.json"]
        manifest = {"schema_version": 2, "python": sys.version.split()[0], "device_tests": "deferred",
                    "files": {}}
        for file in files:
            dest = output / file.name
            content = file.read_bytes() if file == candidate else file.read_text(encoding="utf-8-sig").encode("utf-8")
            dest.write_bytes(content)
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            if digest != hashlib.sha256(content).hexdigest():
                raise RuntimeError("copy integrity failure")
            manifest["files"][file.name] = digest
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    build(ROOT / "dist/studio-offline")
