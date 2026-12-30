"""Run ASY-03 or ASY-04 on the installed test APK and save the device evidence."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pc"))
from reconbridge_mcp import async_analysis, investigation

PACKAGE = "com.reconbridge.asyncfixture"
PROCESSES = {PACKAGE, PACKAGE + ":worker"}
NAMESPACES = {"first", "second"}


def adb(serial, *args):
    return subprocess.check_output(["adb", "-s", serial, *args], timeout=90, text=True,
                                   encoding="utf-8").strip()


def instrument(serial, probe, key):
    adb(serial, "shell", "am", "force-stop", PACKAGE)
    response = adb(serial, "shell", "am", "instrument", "-w", PACKAGE + "/." + probe)
    marker = f"INSTRUMENTATION_RESULT: {key}="
    if "INSTRUMENTATION_CODE: -1" not in response:
        raise RuntimeError(response)
    return json.loads(next(line[len(marker):] for line in response.splitlines()
                           if line.startswith(marker)))


def validate_batch(events):
    expected = {(p, n, r, phase) for p in PROCESSES for n in NAMESPACES
                for r in ("enqueue", "execute") for phase in ("before", "after")}
    observed = Counter((e["package"], e["correlation"]["async"]["namespace"],
                        e["correlation"]["async"]["role"], e["phase"]) for e in events)
    assert observed == Counter(expected)
    identities = {}
    for process in PROCESSES:
        rows = [e for e in events if e["package"] == process]
        identity, = {(e["pid"], e["process_instance"]) for e in rows}
        identities[process] = identity
        for namespace in NAMESPACES:
            ends = {e["correlation"]["async"]["role"]: e for e in rows if e["phase"] == "after"
                    and e["correlation"]["async"]["namespace"] == namespace}
            origin = ends["enqueue"]["correlation"]["async"]
            execution = ends["execute"]["correlation"]["async"]
            assert origin["enqueue_returned_successfully"] is True and execution["status"] == "matched"
            assert origin["task_id"] == execution["task_id"]
            assert ends["enqueue"]["tid"] != ends["execute"]["tid"]
    assert len({pid for pid, _ in identities.values()}) == len(PROCESSES)
    return identities


def span(row):
    return (row["process_instance"], str(row["pid"]), row["correlation"]["span_id"])


def validate_replay(session, events):
    # Compute the oracle from observed process, namespace and fixture role,
    # independently of the execution record's claimed parent span or task ID.
    ends = {}
    for row in events:
        link = row["correlation"]["async"]
        if row["phase"] == "after":
            ends.setdefault((row["process_instance"], link["namespace"]), {})[link["role"]] = span(row)
    expected_edges = {(pair["enqueue"], pair["execute"], ns) for (_, ns), pair in ends.items()
                      if "enqueue" in pair}
    expected_unresolved = {pair["execute"] for pair in ends.values() if "enqueue" not in pair}
    analysis = async_analysis.correlate_async_events(session, events)["analysis"]
    actual_edges = [(tuple(edge["from"]), tuple(edge["to"]), edge["namespace"])
                    for edge in analysis["edges"]]
    assert Counter(actual_edges) == Counter(expected_edges)
    assert Counter(tuple(row["span"]) for row in analysis["unresolved"]) == Counter(expected_unresolved)
    assert analysis["complete"] is None and analysis["upstream_loss"] == "unknown"
    return {"edges": analysis["edges"], "unresolved": analysis["unresolved"],
            "complete": analysis["complete"], "upstream_loss": analysis["upstream_loss"]}


def replay_check(serial):
    batches = [instrument(serial, "ReplayProbe", "events") for _ in range(2)]
    instances = [validate_batch(batch) for batch in batches]
    assert len({instance for batch in instances for _, instance in batch.values()}) == 4
    mixed = list(reversed(batches[1])) + list(reversed(batches[0]))
    # Omit enqueue-after from two different processes and namespaces across the restart.
    omit = {(instances[1][PACKAGE][1], "first"), (instances[0][PACKAGE + ":worker"][1], "second")}
    partial = []
    for row in mixed:
        link = row["correlation"]["async"]
        if (row["process_instance"], link["namespace"]) in omit and link["role"] == "enqueue" and row["phase"] == "after":
            continue
        partial.append(row)
    assert len(mixed) == 32 and len(partial) == 30
    with tempfile.TemporaryDirectory() as tmp, patch.object(investigation, "_ROOT", Path(tmp)):
        session = investigation.create(PACKAGE)["session_id"]
        full_result = validate_replay(session, mixed)
        partial_result = validate_replay(session, partial)
    print(f"{len(mixed)} events, {len(full_result['edges'])} full edges; "
          f"{len(partial_result['edges'])} partial edges, {len(partial_result['unresolved'])} unresolved")
    return {"batches": batches, "mixed_replay": full_result, "omitted_enqueue_after": sorted(omit),
            "partial_replay": partial_result}


def limits_check(serial):
    result = instrument(serial, "LimitsProbe", "limits")
    assert result["submitted"] == 2049 and result["evicted"] == 1
    for name in ("oldest", "wrapper", "expired"):
        assert result[name]["status"] == "unmatched" and "enqueue_span_id" not in result[name]
    for name, parent in (("second_oldest", "1"), ("newest", "2048"),
                         ("retained_control", "retained"), ("original", "original")):
        assert result[name]["status"] == "matched" and result[name]["enqueue_span_id"] == parent
    assert result["weak_reference_enqueued"] and result["delay_ms"] > 60000 and result["runnable_calls"] == 2
    print(f"Delay {result['delay_ms']} ms, {result['submitted']} submissions, "
          f"{result['evicted']} eviction, weak reference collected")
    return {"measurements": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial")
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", choices=("ASY-03", "ASY-04"), default="ASY-04")
    args = parser.parse_args()
    if (args.serial.startswith("emulator-") or
            any(adb(args.serial, "shell", "getprop", prop) == "1" for prop in ("ro.kernel.qemu", "ro.boot.qemu"))):
        parser.error("A physical device is required")
    installed, = adb(args.serial, "shell", "pm", "path", PACKAGE).splitlines()
    apk = installed.removeprefix("package:")
    apk_sha = adb(args.serial, "shell", "sha256sum", apk).split()[0]
    local_apk = Path(__file__).parent / "build/outputs/apk/debug/async-fixture-debug.apk"
    if hashlib.sha256(local_apk.read_bytes()).hexdigest() != apk_sha:
        raise RuntimeError("Installed fixture differs from the locally built debug APK")
    result = {"case": args.case, "model": adb(args.serial, "shell", "getprop", "ro.product.model"),
              "android": adb(args.serial, "shell", "getprop", "ro.build.version.release"),
              "fixture_apk_sha256": apk_sha, "tracker_source_sha256": hashlib.sha256(
                  (Path(__file__).resolve().parents[2] / "m5/tracer/app/src/main/java/com/reconbridge/tracer/AsyncCorrelation.kt").read_bytes()
              ).hexdigest(), "source": "Self-instrumented fixture using Tracer task tracking directly"}
    result.update(limits_check(args.serial) if args.case == "ASY-03" else replay_check(args.serial))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
