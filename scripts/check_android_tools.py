"""Compare ReconBridge APK metadata with the Android SDK on this host."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc"))
from reconbridge_mcp.device_tools import analyze_apk_metadata, find_apkanalyzer
from reconbridge_mcp.settings import settings

SECTIONS = {
    "summary": ("apk", "summary"),
    "manifest": ("manifest", "print"),
    "permissions": ("manifest", "permissions"),
    "files": ("files", "list"),
}


def native_output(tool, section, cwd):
    # The reference always sees an ASCII relative APK name, even on Windows.
    run = subprocess.run(
        [str(tool), *SECTIONS[section], "input.apk"], cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
    )
    if run.returncode:
        raise RuntimeError(f"SDK reference failed for {section}: {run.stdout[-2000:]!r}")
    return run.stdout


def content(text):
    banners = ("Picked up JAVA_TOOL_OPTIONS:", "NOTE: Picked up JDK_JAVA_OPTIONS:")
    return "\n".join(line for line in text.splitlines() if not line.startswith(banners))


def check_apk(source, package, sdk, folder):
    reference = folder / "input.apk"
    shutil.copyfile(source, reference)
    target = folder / "中文 路径.apk"
    shutil.copyfile(reference, target)
    sections = {}
    for section in SECTIONS:
        expected = content(native_output(sdk, section, folder).decode("utf-8"))
        result = analyze_apk_metadata(str(target), section)
        if not result["ok"] or content(result["output_tail"]) != expected:
            raise AssertionError(f"{package} {section} differs from SDK: {result!r}")
        if section in ("summary", "manifest") and package not in expected:
            raise AssertionError(f"Unexpected package for {source.name}: {expected}")
        if section == "files" and "AndroidManifest.xml" not in expected:
            raise AssertionError(f"Missing manifest in file list for {source.name}")
        sections[section] = hashlib.sha256(expected.encode()).hexdigest()
    return {"apk_sha256": hashlib.sha256(reference.read_bytes()).hexdigest(),
            "normalized_output_sha256": sections}


def check_limits_and_errors(sdk, folder):
    target = folder / "input.apk"
    # Extend the disposable copy with enough ASCII names to exceed the log bound.
    with zipfile.ZipFile(target, "a") as archive:
        for index in range(1000):
            archive.writestr(f"assets/sdk-check/item-{index:04}.txt", b"")
    expected = native_output(sdk, "files", folder)
    limit = 16 * 1024
    with patch.object(settings, "process_log_tail_kb", 16):
        tail = analyze_apk_metadata(str(target), "files")
    if (not tail["ok"] or len(expected) <= limit or "tail" not in tail["output_scope"]
            or tail["output_tail"] != expected[-limit:].decode("utf-8", errors="replace")):
        raise AssertionError("File listing did not return the expected 16 KiB suffix")

    target.write_bytes(b"not a ZIP archive")
    damaged = analyze_apk_metadata(str(target), "summary")
    if damaged["ok"] or damaged["timed_out"] or not damaged["exit_code"] or not content(damaged["output_tail"]).strip():
        raise AssertionError(f"Expected an SDK diagnostic for damaged APK: {damaged!r}")
    with patch.dict(os.environ, {"RECONBRIDGE_APKANALYZER": str(folder / "absent-tool")}):
        missing = analyze_apk_metadata(str(target), "summary")
    if missing.get("ok") or missing.get("error") != "apkanalyzer missing" or not missing.get("hint"):
        raise AssertionError(f"Expected missing-tool diagnostic: {missing!r}")
    return {"full_listing_bytes": len(expected), "exact_suffix_bytes": limit,
            "damaged_apk_exit": damaged["exit_code"], "missing_tool": missing["error"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path, help="Tracer APK")
    parser.add_argument("--demo", type=Path, help="Also compare the UI demo APK")
    parser.add_argument("--reference", type=Path, help="Stock apkanalyzer launcher for comparison")
    args = parser.parse_args()
    tool = find_apkanalyzer()
    if not tool:
        parser.error("Install the Android SDK or set RECONBRIDGE_APKANALYZER")
    tool = tool.resolve()
    sdk = (args.reference or tool).resolve()
    result = {"platform": platform.platform(), "python": platform.python_version(),
              "sdk": str(tool), "reference_sdk": str(sdk)}
    version_file = tool.parents[1] / "source.properties"
    if version_file.is_file():
        result["sdk_version"] = next((line.split("=", 1)[1] for line in
                                      version_file.read_text().splitlines()
                                      if line.startswith("Pkg.Revision=")), None)
    with tempfile.TemporaryDirectory(prefix="rb-sdk-") as tmp:
        folder = Path(tmp)
        result["tracer"] = check_apk(args.apk, "com.reconbridge.tracer", sdk, folder)
        if args.demo:
            result["demo"] = check_apk(args.demo, "com.reconbridge.uidemo", sdk, folder)
        result.update(check_limits_and_errors(sdk, folder))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
