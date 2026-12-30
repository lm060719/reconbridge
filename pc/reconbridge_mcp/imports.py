"""Bounded read-only imports for locally supplied Android build and performance data."""
from collections import Counter, defaultdict
from bisect import bisect_left
import hashlib
import re
import subprocess
import zipfile
import zlib
from pathlib import Path

MAX_TRACE = 64 * 1024 * 1024


def apk_metadata(path, aapt2):
    path = Path(path).resolve(strict=True)
    binary = Path(aapt2).resolve(strict=True)
    if binary.name.lower() not in {"aapt2", "aapt2.exe"}:
        raise ValueError("supply the Android SDK aapt2 executable")
    if path.stat().st_size > 2**30:
        raise ValueError("APK exceeds 1 GiB")
    info = {"bytes": path.stat().st_size, "resources": {}, "dependencies": {}}
    info.update(embedded={}, maven_markers={})
    marker_budget = 4 * 1024 * 1024
    with zipfile.ZipFile(path) as apk:
        members = apk.infolist()
        if len(members) > 50000 or len({m.filename for m in members}) != len(members):
            raise ValueError("too many or duplicate archive entries")
        if sum(m.file_size for m in members) > 2**31:
            raise ValueError("unpacked APK exceeds 2 GiB")
        for member in members:
            key = member.filename
            if member.is_dir():
                continue
            if key == "resources.arsc" or key.startswith("res/"):
                group = "resources"
            elif (key.startswith("lib/") and key.endswith(".so")) or (
                    key.startswith("META-INF/") and key.endswith((".version", "/pom.properties"))):
                group = "dependencies"
            elif (key.startswith(("assets/", "res/raw/")) or key.endswith((".jar", ".aar", ".dex", ".so", ".apk"))):
                group = "embedded"
            else:
                continue
            if key.startswith("META-INF/maven/") and key.endswith("/pom.properties"):
                parts = key.split("/")
                if len(parts) != 5 or member.file_size > min(65536, marker_budget):
                    info["maven_markers"][key] = None
                else:
                    marker_budget -= member.file_size
                    props = {}
                    for line in apk.read(member).decode("latin1").splitlines():
                        name, _, value = line.partition("=")
                        name = name.strip()
                        if name in ("groupId", "artifactId", "version"):
                            props[name] = None if name in props else value.strip()
                    valid = (props.get("groupId") == parts[2] and props.get("artifactId") == parts[3]
                             and all(re.fullmatch(r"[A-Za-z0-9_.+-]{1,256}", x or "")
                                     for x in (parts[2], parts[3], props.get("version"))))
                    info["maven_markers"][key] = ({"name": ":".join(parts[2:4]), "version": props["version"]}
                                                  if valid else None)
            h = hashlib.sha256()
            with apk.open(member) as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            info[group][key] = h.hexdigest()
            if key.startswith("res/raw/"):
                info["embedded"][key] = h.hexdigest()

    def dump(*args):
        result = subprocess.run([str(binary), "dump", *args, str(path)], capture_output=True,
                                timeout=30, check=True)
        if len(result.stdout) > 4 * 1024 * 1024:
            raise ValueError("metadata exceeds 4 MiB")
        return result.stdout.decode("utf-8", errors="replace")

    badging = dump("badging")
    identity = re.search(r"^package: name='([^']+)' versionCode='([^']*)' versionName='([^']*)'", badging, re.M)
    if not identity:
        raise ValueError("missing package metadata")
    info.update(zip(("package", "version_code", "version_name"), identity.groups()))
    info["manifest"] = dump("xmltree", "--file", "AndroidManifest.xml")
    info["permissions"] = sorted(set(re.findall(r"^uses-permission[^:]*: name='([^']+)'", badging, re.M)))
    return info


def add_apk(doc, path, aapt2):
    info = apk_metadata(path, aapt2)
    session = doc.setdefault("session", {})
    if session.get("package") and session["package"] != info["package"]:
        raise ValueError("APK and session package differ")
    if session.get("version") and (info["version_name"] or info["version_code"]):
        if str(session["version"]) not in (info["version_name"], info["version_code"]):
            raise ValueError("APK and session version differ")
    session["package"] = info["package"]
    if info["version_name"] or info["version_code"]:
        session.setdefault("version", info["version_name"] or info["version_code"])
    doc["apk"] = info


def _zstd_frame(data, limit):
    try:
        from compression import zstd
    except ImportError:
        from backports import zstd
    decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 26})
    try:
        raw = decoder.decompress(data, limit + 1)
    except zstd.ZstdError as exc:
        raise zlib.error("invalid Zstandard frame") from exc
    return raw, decoder.eof, decoder.unused_data


def _trace_packets(trace, issues, depth=0, budget=None):
    """Share one expansion budget across siblings, nesting levels and codecs."""
    from google.protobuf.message import DecodeError

    if budget is None:
        budget = [MAX_TRACE]
    for packet in trace.packet:
        zstandard = packet.HasField("zstd_compressed_packets")
        if not zstandard and not packet.HasField("compressed_packets"):
            yield packet
            continue
        if packet.previous_packet_dropped:
            issues["producer reported packet loss"] += 1
        if depth >= 4:
            issues["compressed packets not decoded"] += 1
            continue
        remaining = budget[0]
        try:
            if zstandard:
                raw, eof, unused = _zstd_frame(packet.zstd_compressed_packets, remaining)
            else:
                decoder = zlib.decompressobj()
                raw = decoder.decompress(packet.compressed_packets, remaining + 1)
                eof, unused = decoder.eof, decoder.unused_data
            budget[0] -= len(raw)
            if budget[0] < 0:
                raise ValueError("expanded trace exceeds 64 MiB")
            if not eof or unused:
                issues["compressed packets not decoded"] += 1
                continue
            nested = type(trace).FromString(raw)
            yield from _trace_packets(nested, issues, depth + 1, budget)
        except ImportError:
            issues["Zstandard decoder unavailable"] += 1
        except (zlib.error, DecodeError):
            issues["compressed packets not decoded"] += 1


def import_trace(path, pid, limit=50000, *, package=None):
    """Decode supported Perfetto protobuf packets. Never start an external processor."""
    from perfetto.protos.perfetto.trace.perfetto_trace_pb2 import Trace
    from .trace_metrics import read_frame, read_schedule

    if not isinstance(pid, int) or pid <= 0 or not 1 <= limit <= 50000:
        raise ValueError("explicit positive pid and bounded event budget required")
    with Path(path).open("rb") as f:
        payload = f.read(MAX_TRACE + 1)
    if len(payload) > MAX_TRACE:
        raise ValueError("trace exceeds 64 MiB")
    events, issues = [], Counter()
    packets = []
    for packet in _trace_packets(Trace.FromString(payload), issues):
        if len(packets) >= 500000:
            raise ValueError("trace exceeds 500000 packets")
        packets.append(packet)
    prefix = hashlib.sha256(payload).hexdigest()[:16]
    anchors, descriptors, defaults = defaultdict(list), {}, {}
    interned = defaultdict(dict)
    lifetimes, machines = set(), set()
    for p in packets:
        machines.add(p.machine_id)
        if p.HasField("process_tree"):
            for proc in p.process_tree.processes:
                if proc.pid != pid:
                    continue
                if proc.HasField("process_start_from_boot"):
                    lifetimes.add(proc.process_start_from_boot)
                if package and proc.cmdline and not proc.cmdline_is_comm:
                    if proc.cmdline[0].split(":", 1)[0] != package:
                        raise ValueError("trace PID does not match report package")
        if p.HasField("ftrace_events"):
            bundle = p.ftrace_events
            if (bundle.ftrace_clock in (2, 4) and bundle.HasField("boot_timestamp")
                    and bundle.HasField("ftrace_timestamp")):
                anchors[f"ftrace_{bundle.ftrace_clock}"].append((
                    bundle.ftrace_timestamp, bundle.boot_timestamp - bundle.ftrace_timestamp))
        if p.HasField("clock_snapshot"):
            clocks = {c.clock_id: c.timestamp * (c.unit_multiplier_ns or 1)
                      for c in p.clock_snapshot.clocks if not c.is_incremental and c.clock_id < 64}
            if 6 in clocks:
                for clock, stamp in clocks.items():
                    anchors[clock].append((stamp, clocks[6] - stamp))

    if len(machines) > 1:
        raise ValueError("select a single-machine trace before importing")
    if len(lifetimes) > 1:
        issues["multiple process lifetimes"] += 1

    spreads = {}
    for clock, points in anchors.items():
        points.sort()
        spreads[clock] = max(x[1] for x in points) - min(x[1] for x in points)

    def emit(ts, clock, kind, **fields):
        if len(events) >= limit:
            issues["event budget"] += 1
            return
        event = dict(source="Perfetto", pid=pid, trace_id=prefix, timestamp=ts, clock=f"perfetto_{prefix}_{clock}_ns",
                     event_id=f"{prefix}-{len(events)}", kind=kind, **fields)
        if clock in (6, "ftrace_0"):
            event.update(boot_ns=ts, alignment_error_ms=0, alignment_method="boot clock")
        elif anchors.get(clock):
            points = anchors[clock]
            index = bisect_left(points, (ts,))
            anchor, offset = min(points[max(0, index - 1):index + 1], key=lambda pair: abs(pair[0] - ts))
            event["boot_ns"] = ts + offset
            event["alignment_method"] = "nearest snapshot" if isinstance(clock, int) else "ftrace clock pair"
            event["anchor_distance_ns"] = abs(anchor - ts)
            event["offset_spread_ns"] = spreads[clock]
        if event.get("trace_type") == "display":
            event.update(pid=event["compositor_pid"], associated_app_pid=pid)
        events.append(event)

    displays = {}
    for p in packets:
        sequence = p.trusted_packet_sequence_id
        if p.sequence_flags & 1 or p.previous_packet_dropped or p.incremental_state_cleared:
            defaults.pop(sequence, None)
            interned.pop(sequence, None)
        for item in p.interned_data.event_names:
            if item.iid and item.name:
                interned[sequence][item.iid] = item.name
        if p.HasField("trace_packet_defaults"):
            defaults[sequence] = p.trace_packet_defaults
        default = defaults.get(sequence)
        clock = p.timestamp_clock_id or (default.timestamp_clock_id if default else None) or 6
        if clock >= 64:
            clock = f"sequence_{sequence}_{clock}"
        read_frame(p, pid, clock, emit, issues, displays)
        if p.HasField("track_descriptor"):
            track = p.track_descriptor
            descriptors[track.uuid] = track
        if p.previous_packet_dropped:
            issues["producer reported packet loss"] += 1
        if p.HasField("track_event"):
            t = p.track_event
            uuid = t.track_uuid or (default.track_event_defaults.track_uuid if default else None)
            desc = descriptors.get(uuid)
            if not desc or not p.HasField("timestamp"):
                issues["track or timestamp unavailable"] += 1
                continue
            if (desc.thread.pid or desc.process.pid) != pid:
                continue
            name = t.name or interned[sequence].get(t.name_iid)
            if t.name_iid and not name:
                issues["interned event name unavailable"] += 1
            emit(p.timestamp, clock, name or f"track_event_{t.type}",
                 tid=desc.thread.tid or None, track_uuid=uuid, event_type=t.type)
        elif p.HasField("process_stats"):
            for proc in p.process_stats.processes:
                if proc.pid == pid and proc.HasField("vm_rss_kb") and p.HasField("timestamp"):
                    emit(p.timestamp, clock, "rss", rss_mib=proc.vm_rss_kb / 1024)
        elif p.HasField("ftrace_events"):
            bundle = p.ftrace_events
            if bundle.lost_events:
                issues["ftrace event loss"] += 1
            if bundle.error or bundle.broken_abi_trace_page:
                issues["ftrace data errors"] += 1
            read_schedule(bundle, pid, emit, issues)
            for row in bundle.event:
                if not row.HasField("print") or not row.HasField("timestamp"):
                    continue
                parts = row.print.buf.strip().split("|", 2)
                if row.pid == pid or len(parts) == 3 and parts[1] == str(pid):
                    # Do not include free-form marker payloads or assume the trace clock.
                    emit(row.timestamp, f"ftrace_{bundle.ftrace_clock}", "atrace", tid=row.pid)
    tokens = {e["display_token"] for e in events if e.get("display_token")}
    for token in sorted(tokens):
        item = displays.get(token)
        if item is None:
            issues["missing or ambiguous display frame"] += 1
            continue
        ts, clock, display = item
        emit(ts, clock, "display_frame", trace_type="display", display_token=token,
             cookie=display.cookie, present_type=display.present_type,
             compositor_pid=display.pid if display.HasField("pid") else None)
    if not events:
        issues["no supported records for requested pid"] += 1
    return events, [{"reason": key, "count": n, "source": "Perfetto"} for key, n in issues.items()]


def attach_trace(doc, path, pid):
    from .trace_metrics import summarize

    available = 100000 - len(doc["events"])
    if available <= 0:
        raise ValueError("combined trace budget exceeded")
    events, gaps = import_trace(path, pid, limit=min(50000, available), package=doc["session"].get("package"))
    existing = {str(e["event_id"]) for e in doc["events"] if "event_id" in e}
    if any(e["event_id"] in existing for e in events):
        raise ValueError("trace already attached or duplicate event ID")
    result = summarize(events, gaps)
    if result is not None:
        result["trace_id"] = events[0]["event_id"].split("-")[0]
        result["pid"] = pid
        doc.setdefault("runs", []).append(result)
        for key in ("frame_issues", "scheduler_issues", "display_issues", "annotation_issues"):
            for reason in result["trace_summary"].get(key, []):
                if not any(g["reason"] == reason for g in gaps):
                    gaps.append({"source": "Perfetto", "reason": reason})
    doc["events"].extend(events)
    doc["gaps"].extend(gaps)
    if doc.get("complete") is not False:
        doc["complete"] = None


def incident_summary(path, package):
    """Only count explicit app-scoped Android event-log markers. Never return log lines."""
    if not package or not re.fullmatch(r"[A-Za-z0-9_.]+", package):
        raise ValueError("session package required for incident summaries")
    with Path(path).open("rb") as stream:
        contents = stream.read(4 * 1024 * 1024 + 1)
    if len(contents) > 4 * 1024 * 1024:
        raise ValueError("event log exceeds 4 MiB")
    records = []
    for index, line in enumerate(contents.decode("utf-8", "replace").splitlines(), 1):
        match = re.search(r"\b(am_crash|am_anr)(?:\s*\(\s*\d+\))?\s*:\s*\[\s*\d+,\s*(\d+),\s*([^,]+),", line)
        if match and match[3].strip().split(":", 1)[0] == package:
            records.append({"kind": match[1], "pid": int(match[2]), "line": index})
    return {"scope": "matching am_crash and am_anr markers only", "matched": len(records),
            "counts": dict(Counter(r["kind"] for r in records)), "records": records[:100],
            "omitted": max(0, len(records) - 100)}
