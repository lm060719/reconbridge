"""Check local release artifacts against each other without contacting a device."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PC = ROOT / "pc"


def verify(path, digest):
    if path.name != digest[0] or hashlib.sha256(path.read_bytes()).hexdigest() != digest[1]:
        raise ValueError(f"invalid distribution member {path.name}")


def check():
    studio = ROOT / "dist/studio-offline/reconbridge-studio.pyz"
    sdk = ROOT / "dist/review-sdk"
    manifest = json.loads((sdk / "manifest.json").read_bytes())
    wheel = sdk / Path(manifest["wheel"]).name
    verify(wheel, (manifest["wheel"], manifest["sha256"]))
    files = json.loads(studio.with_name("manifest.json").read_bytes())["files"]
    if studio.name not in files:
        raise ValueError("missing Studio archive digest")
    for name, sha in files.items():
        verify(studio.with_name(name), (name, sha))

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--no-deps", "--no-index",
                        "--target", tmp, str(wheel)], check=True, stdout=subprocess.DEVNULL)
        a, b = [json.loads((PC / "samples/studio" / (name + ".json")).read_bytes())
                for name in ("complete", "gap")]
        launch = ("import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
                  "runpy.run_module('reconbridge_sdk',run_name='__main__')")
        commands = [[sys.executable, "-I", "-S", str(studio)],
                    [sys.executable, "-I", "-S", "-c", launch, tmp],
                    [sys.executable, "-m", "reconbridge_mcp", "--review"]]
        cases = [("capabilities", {}, 0), ("analyze", {"report": a}, 0),
                 ("render_comparison", {"before": a, "after": b}, 0),
                 ("analyze", {"report": {"schema_version": 30}}, 2)]
        for i, (op, params, code) in enumerate(cases):
            request = folder / f"in{i}.json"
            request.write_text(json.dumps(dict(api_version=1, operation=op, params=params)), "utf8")
            results = []
            for j, command in enumerate(commands):
                output = folder / f"out{i}-{j}.json"
                result = subprocess.run([*command, "--request", str(request), "--out", str(output)],
                                        cwd=PC, timeout=60)
                if result.returncode != code:
                    raise RuntimeError(f"{op} exit code mismatch for command {j}")
                results.append(output.read_bytes())
            if len(set(results)) != 1 or json.loads(results[0])["ok"] != (code == 0):
                raise RuntimeError(f"{op} response mismatch")
            print(op, code, len(results[0]), "identical")


if __name__ == "__main__":
    check()
