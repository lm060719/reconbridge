"""Build the standalone offline SDK and verify an isolated installation without network access."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "pc/reconbridge_mcp"
SAMPLES = ROOT / "pc/samples/studio"

PROJECT = """[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "reconbridge-sdk"
dynamic = ["version"]
description = "Offline Android session review and performance comparisons"
requires-python = ">=3.10"
license = "MIT"
license-files = ["LICENSE"]

[project.scripts]
reconbridge-review = "reconbridge_sdk.sdk:cli"

[project.optional-dependencies]
trace = ["perfetto==0.60.0", "protobuf>=6.31.1,<8", "backports.zstd>=1,<2; python_version < '3.14'"]

[tool.setuptools]
packages = ["reconbridge_sdk"]

[tool.setuptools.dynamic]
version = {attr = "reconbridge_sdk.sdk.__version__"}
"""

CHECK = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import reconbridge_sdk as sdk
samples = Path(sys.argv[2])
a = sdk.load(samples / "complete.json")
b = sdk.load(samples / "gap.json")
assert sdk.analyze(sdk.analyze(a)) == sdk.analyze(a)
assert sdk.compatibility_matrix([a,b]) == sdk.compare(a,b)["compatibility_matrix"]
assert sdk.compare(a, b)["median_delta"] == {"cold_start_ms": 10}
left = sdk.with_dependencies(a, samples / "dependencies-before.json")
right = sdk.with_dependencies(b, samples / "dependencies-after.json")
assert sdk.compare(left, right)["dependency_changes"]["added"] == ["example:extra"]
scenarios = json.loads((samples / "scenario-diffs.json").read_bytes())
assert sdk.compare(a, b, scenarios)["scenario_changes"]["status"] == "compared"
assert "recorded attachment missing" in sdk.render(b)
plugins = sdk.ReviewPlugins()
plugins.register({"name":"count", "min_schema":1, "max_schema":2, "requires":["resources"]},
                 lambda data: data["resources"]["events"])
assert plugins.run(a)["count"] == 4
assert sdk.execute({"api_version": 1, "operation": "analyze", "params": {"report": a}})["result"] == sdk.analyze(a)
assert sdk.execute({"api_version": 1, "operation": "load"})["error_code"] == "UNSUPPORTED_OPERATION"
import tempfile
with tempfile.TemporaryDirectory() as d:
    ws = sdk.Workspace(d)
    assert ws.overview("test","dev") == {"tasks": [], "resources": []}
assert "mcp" not in sys.modules and "perfetto" not in sys.modules
print(json.dumps(sdk.capabilities()))
"""


def build(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        package = root / "reconbridge_sdk"
        package.mkdir()
        for name in ("sdk", "contracts", "workspace", "journal", "monitor", "studio", "review", "imports", "trace_metrics", "dependencies", "scenario_review"):
            source = (SOURCE / f"{name}.py").read_text(encoding="utf-8-sig")
            (package / f"{name}.py").write_bytes(source.encode("utf-8"))
        (package / "__init__.py").write_bytes(b"from .sdk import *\n")
        (package / "__main__.py").write_bytes(
            b"from .studio import main\nimport sys\nmain(sys.argv[1:])\n")
        (root / "pyproject.toml").write_bytes(PROJECT.encode("utf-8"))
        (root / "LICENSE").write_bytes((ROOT / "LICENSE").read_text(encoding="utf-8-sig").encode("utf-8"))
        env = dict(os.environ, SOURCE_DATE_EPOCH="1704067200", PIP_DISABLE_PIP_VERSION_CHECK="1")
        def run(*args):
            return subprocess.check_output([sys.executable, "-I", *args], cwd=root, env=env)

        run("-m", "pip", "wheel", "--no-index", "--no-deps", "--no-build-isolation",
            "--wheel-dir", "wheels", ".")
        wheel, = (root / "wheels").glob("*.whl")
        run("-m", "pip", "install", "--no-deps", "--no-index", "--target", "installed", str(wheel))
        info = json.loads(run("-S", "-c", CHECK, str(root / "installed"), str(SAMPLES)))
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        target = output / wheel.name
        shutil.copyfile(wheel, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise RuntimeError("wheel integrity mismatch")
        info.update(wheel=target.name, sha256=digest)
        (output / "manifest.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        print(target.name, digest)


if __name__ == "__main__":
    build(ROOT / "dist/review-sdk")
