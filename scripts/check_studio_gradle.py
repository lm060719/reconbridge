"""Offline integration check using temporary Gradle projects and a local Maven repository."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def module(repo, name, version, requires=()):
    location = repo / "example" / name / version
    location.mkdir(parents=True)
    dependencies = "".join(
        f"<dependency><groupId>example</groupId><artifactId>{child}</artifactId>"
        f"<version>{revision}</version></dependency>" for child, revision in requires)
    pom = (f"<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
           f"<artifactId>{name}</artifactId><version>{version}</version>"
           f"<dependencies>{dependencies}</dependencies></project>")
    (location / f"{name}-{version}.pom").write_text(pom, encoding="utf-8")
    with zipfile.ZipFile(location / f"{name}-{version}.jar", "w"):
        pass


def check(gradle, output):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        repo = root / "repo"
        module(repo, "base", "1")
        module(repo, "base", "2")
        module(repo, "feature", "1", [("base", "1")])
        module(repo, "extra", "1", [("base", "2")])
        (root / "settings.gradle").write_text(
            "rootProject.name='demo'\ninclude 'app'\n", encoding="utf-8")
        folder = root / "app"
        folder.mkdir()
        source = """plugins { id 'java' }
repositories { maven { url = uri('../repo') } }
configurations { releaseRuntimeClasspath { canBeResolved = true } }
dependencies { releaseRuntimeClasspath 'example:feature:1' }
if (project.hasProperty("additionalLibrary")) {
    dependencies { releaseRuntimeClasspath "example:${project.property('additionalLibrary')}:1" }
}
"""
        (folder / "build.gradle").write_text(source, encoding="utf-8")
        graphs = []
        for extra in ("", "extra", "absent"):
            flags = ["-PadditionalLibrary=" + extra] if extra else []
            subprocess.run([gradle, "--offline", "--no-daemon", "--no-configuration-cache",
                            "-I", str(ROOT / "scripts/studio-dependencies.gradle"),
                            ":app:studioReleaseDependencies", "--quiet", "-PstudioArtifactHashes=true", *flags],
                           cwd=root, check=True, timeout=120)
            graphs.append(json.loads((folder / "build/reports/studio/releaseRuntimeClasspath.json").read_bytes()))
        import hashlib
        artifact = repo / "example/base/1/base-1.jar"
        assert graphs[0]["nodes"]["example:base:1"]["artifact_sha256"] == [hashlib.sha256(artifact.read_bytes()).hexdigest()]
        sys.path.insert(0, str(ROOT / "pc"))
        from reconbridge_mcp import sdk
        reports = [sdk.with_dependencies({"session": {}}, graph) for graph in graphs]
        diff = sdk.compare(reports[0], reports[1])["dependency_changes"]
        assert diff["added"] == ["example:extra"]
        assert diff["changed"]["example:base"]["before"]["versions"] == ["1"]
        assert diff["changed"]["example:base"]["after"]["versions"] == ["2"]
        assert sdk.compare(reports[0], reports[2])["dependency_changes"]["status"] == "incomplete"
        if output:
            output.mkdir(parents=True, exist_ok=True)
            for name, graph in zip(("before", "after", "partial"), graphs):
                dest = output / ("dependencies-" + name + ".json")
                dest.write_bytes((json.dumps(graph, indent=2, sort_keys=True) + "\n").encode())
        print("Verified offline Gradle resolution, transitive version selection and missing dependency")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("gradle", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    check(str(args.gradle.resolve(strict=True)), args.output)
