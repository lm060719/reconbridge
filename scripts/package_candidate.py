"""Freeze only checked distribution members, never the entire working directory."""
import hashlib
import io
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.1.0"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def build():
    members = {}
    for name in ("pc/STUDIO.md", "pc/requirements-studio.txt", "docs/validation/studio-release.md",
                 "scripts/studio-dependencies.gradle", "LICENSE"):
        members[name] = (ROOT / name).read_text("utf-8-sig").encode()
    for folder in ("review-sdk", "studio-offline"):
        prefix = f"dist/{folder}/"
        name = prefix + "manifest.json"
        members[name] = (ROOT / name).read_bytes()
        manifest = json.loads(members[name])
        if folder == "review-sdk":
            if manifest["sdk_version"] != VERSION:
                raise ValueError("unexpected SDK version")
            files = {manifest["wheel"]: manifest["sha256"]}
        else:
            files = manifest["files"]
        for filename, sha in files.items():
            if not filename or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in filename):
                raise ValueError("invalid distribution filename")
            path = ROOT / prefix / filename
            if path.is_symlink() or not path.is_file() or path.resolve().parent != (ROOT / prefix).resolve():
                raise ValueError("expected a regular distribution member")
            data = path.read_bytes()
            if digest(data) != sha:
                raise ValueError(f"changed distribution member {filename}")
            members[prefix + filename] = data
    if json.loads(members["dist/studio-offline/sdk-response.json"])["result"]["sdk_version"] != VERSION:
        raise ValueError("Studio and SDK versions differ")
    members["SHA256SUMS"] = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(members.items())).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in sorted(members.items()):
            entry = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(buffer) as archive:
        if any(archive.read(name) != data for name, data in members.items()):
            raise RuntimeError("archive mismatch")
    payload = buffer.getvalue()
    sha = digest(payload)
    dest = ROOT / "dist" / f"ReconBridge-Studio-{VERSION}-rc1-{sha[:12]}.zip"
    for path, data in ((dest, payload), (dest.with_suffix(".zip.sha256"), f"{sha}  {dest.name}\n".encode())):
        if not path.exists():
            with path.open("xb") as out:
                out.write(data)
        if path.read_bytes() != data:
            raise RuntimeError("existing candidate differs")
    print(dest.name, len(members), sha)


if __name__ == "__main__":
    build()
