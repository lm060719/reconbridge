"""Android FrameTimeline and main-thread scheduling from a single, PID-filtered trace."""
from functools import lru_cache
from itertools import accumulate
from statistics import median


@lru_cache(maxsize=1)
def frame_message():
    """Minimal wire-compatible view of the optional Android TracePacket extension."""
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    schema = descriptor_pb2.FileDescriptorProto(name="studio_surface.proto", syntax="proto2")
    field = descriptor_pb2.FieldDescriptorProto
    surface = schema.message_type.add(name="Surface")
    for number, name in ((1, "cookie"), (2, "token"), (3, "display_token"), (4, "pid"), (6, "present_type")):
        surface.field.add(name=name, number=number, type=field.TYPE_INT64, label=field.LABEL_OPTIONAL)
    display = schema.message_type.add(name="Display")
    for number, name in ((1, "cookie"), (2, "token"), (3, "pid"), (4, "present_type")):
        display.field.add(name=name, number=number, type=field.TYPE_INT64, label=field.LABEL_OPTIONAL)
    frame = schema.message_type.add(name="Frame")
    frame.field.add(name="actual_display", number=2, type=field.TYPE_MESSAGE,
                    type_name=".Display", label=field.LABEL_OPTIONAL)
    frame.field.add(name="actual_surface", number=4, type=field.TYPE_MESSAGE,
                    type_name=".Surface", label=field.LABEL_OPTIONAL)
    pool = descriptor_pool.DescriptorPool()
    pool.Add(schema)
    return message_factory.GetMessageClass(pool.FindMessageTypeByName("Frame"))


def read_frame(packet, pid, clock, emit, issues, displays):
    from google.protobuf.unknown_fields import UnknownFieldSet

    if "frame_timeline_event" in packet.DESCRIPTOR.fields_by_name:
        if not packet.HasField("frame_timeline_event"):
            return
        encoded = [packet.frame_timeline_event.SerializeToString()]
    else:
        encoded = [f.data for f in UnknownFieldSet(packet) if f.field_number == 76 and f.wire_type == 2]
    for data in encoded:
        frame = frame_message().FromString(data)
        display = frame.actual_display
        if display.HasField("token") and display.token > 0:
            if display.token in displays:
                displays[display.token] = None
            elif packet.HasField("timestamp") and display.HasField("cookie"):
                displays[display.token] = (packet.timestamp, clock, display)
            else:
                displays[display.token] = None
        surface = frame.actual_surface
        if not surface.HasField("pid") or surface.pid != pid:
            continue
        if not packet.HasField("timestamp") or not surface.HasField("cookie"):
            issues["incomplete SurfaceFrame identity"] += 1
            continue
        emit(packet.timestamp, clock, "surface_frame", trace_type="surface",
             cookie=surface.cookie, token=surface.token if surface.HasField("token") else None,
             display_token=surface.display_token if surface.display_token > 0 else None,
             present_type=surface.present_type)


def read_schedule(bundle, pid, emit, issues):
    """Decode both scheduler encodings without retaining other threads' names."""
    cpu = bundle.cpu if bundle.HasField("cpu") else None
    clock = bundle.ftrace_clock
    clock_key = f"ftrace_{clock}"
    if clock in (1, 3):
        clock_key += f"_cpu{cpu}"

    def record(timestamp, kind, **details):
        emit(timestamp, clock_key, kind, tid=pid, cpu=cpu, trace_type="scheduler",
             comparable=clock not in (1, 3), **details)

    for row in bundle.event:
        if not row.HasField("timestamp"):
            continue
        if row.HasField("sched_waking") and row.sched_waking.pid == pid:
            record(row.timestamp, "waking")
        elif row.HasField("sched_switch"):
            switch = row.sched_switch
            if switch.next_pid == pid:
                record(row.timestamp, "switch_in")
            elif switch.prev_pid == pid:
                record(row.timestamp, "switch_out",
                       prev_state=switch.prev_state if switch.HasField("prev_state") else None)
        elif row.HasField("sched_blocked_reason") and row.sched_blocked_reason.pid == pid:
            reason = row.sched_blocked_reason
            if reason.HasField("io_wait"):
                emit(row.timestamp, clock_key, "blocked_reason", tid=pid, cpu=cpu,
                     trace_type="blocked_reason", io_wait=bool(reason.io_wait))
        elif row.HasField("sched_process_exit") and row.sched_process_exit.pid == pid:
            record(row.timestamp, "exit")
    if bundle.HasField("compact_sched"):
        compact = bundle.compact_sched
        for timestamps, tids, kind in (
            (compact.waking_timestamp, compact.waking_pid, "waking"),
            (compact.switch_timestamp, compact.switch_next_pid, "switch_in"),
        ):
            if len(timestamps) != len(tids):
                issues["incomplete compact scheduler arrays"] += 1
                continue
            for ts, tid in zip(accumulate(timestamps), tids):
                if tid == pid:
                    record(ts, kind)


def _annotated_waits(events):
    """Only explicit TrackEvent slices on a main thread, including nested slices."""
    names = {"lock_wait": "main_lock_wait_max_ms", "io_wait": "main_io_wait_max_ms"}
    stacks, pairs, invalid = {}, {}, set()
    for e in events:
        if e.get("event_type") not in (1, 2) or not e.get("tid") or e["tid"] != e["pid"]:
            continue
        key = (e["trace_id"], e["track_uuid"], e["tid"])
        stack = stacks.setdefault(key, [])
        if e["event_type"] == 1:
            stack.append(e)
        elif stack:
            start = stack.pop()
            metric = names.get(start["kind"])
            if not metric:
                continue
            if start["clock"] != e["clock"] or e["timestamp"] <= start["timestamp"]:
                invalid.add(metric)
                continue
            pair = {"ms": (e["timestamp"] - start["timestamp"]) / 1e6,
                    "refs": [start["event_id"], e["event_id"]]}
            pairs.setdefault(metric, []).append(pair)
    for stack in stacks.values():
        invalid.update(names[e["kind"]] for e in stack if e["kind"] in names)
    return pairs, invalid


def _blocked_intervals(events):
    """Require a sleep switch-out, one kernel reason and a subsequent waking event."""
    start, reasons, intervals = None, [], []
    for row in sorted((e for e in events if e.get("trace_type") in ("scheduler", "blocked_reason")),
                      key=lambda e: e["timestamp"]):
        kind = row["kind"]
        if kind == "blocked_reason":
            if start is not None:
                reasons.append(row)
            continue
        if kind == "waking" and start is not None and row["timestamp"] > start["timestamp"]:
            reason = reasons[0] if len(reasons) == 1 else None
            io = bool(reason and reason["clock"] == start["clock"] and reason["io_wait"])
            intervals.append({"ms": (row["timestamp"] - start["timestamp"]) / 1e6,
                              "cause": "io_wait" if io else "unknown",
                              "refs": [start["event_id"]] + ([reason["event_id"]] if io else [])
                                      + [row["event_id"]]})
        start = row if kind == "switch_out" and row.get("prev_state") in (1, 2) else None
        reasons = []
    return intervals


def summarize(events, gaps):
    """Count observed surface presentations and pair unambiguous waking/switch-in records."""
    surfaces = [e for e in events if e.get("trace_type") == "surface"]
    schedule = [e for e in events if e.get("trace_type") == "scheduler"]
    pairs, invalid = _annotated_waits(events)
    if not surfaces and not schedule and not pairs and not invalid:
        return None
    reasons = {g["reason"] for g in gaps}
    common = reasons & {"producer reported packet loss", "compressed packets not decoded",
                        "Zstandard decoder unavailable", "event budget", "multiple process lifetimes"}
    frames_blocked = common | (reasons & {"incomplete SurfaceFrame identity"})
    wait_blocked = common | (reasons & {"ftrace event loss", "incomplete compact scheduler arrays",
                                        "ftrace data errors"})
    seen = set()
    dropped = []
    for event in surfaces:
        if event["cookie"] in seen:
            frames_blocked.add("duplicate SurfaceFrame cookie")
        seen.add(event["cookie"])
        if event["present_type"] == 4:
            dropped.append(event["event_id"])
        elif event["present_type"] not in (1, 2, 3):
            frames_blocked.add("unknown presentation state")

    waits = []
    unpaired = 0
    if len({e["clock"] for e in schedule}) > 1 or any(not e["comparable"] for e in schedule):
        wait_blocked.add("incompatible scheduler clocks")
    ordered = sorted(schedule, key=lambda e: e["timestamp"])
    if any(e["kind"] == "exit" for e in ordered[:-1]):
        wait_blocked.add("multiple process lifetimes")
        frames_blocked.add("multiple process lifetimes")
    if not wait_blocked:
        pending = None
        for event in ordered:
            kind = event["kind"]
            if kind == "waking":
                if pending is not None:
                    wait_blocked.add("ambiguous repeated wakeup")
                    break
                pending = event
            elif pending is not None:
                if kind == "switch_in" and event["timestamp"] > pending["timestamp"]:
                    waits.append({"ms": (event["timestamp"] - pending["timestamp"]) / 1e6,
                                  "refs": [pending["event_id"], event["event_id"]]})
                else:
                    unpaired += 1
                pending = None
        unpaired += int(pending is not None)
    if unpaired:
        wait_blocked.add("unpaired wakeup")
    if not surfaces:
        frames_blocked.add("no actual SurfaceFrame records")
    if not waits and not wait_blocked:
        wait_blocked.add("no paired wakeup and switch-in")
    summary = {"surface_count": len(surfaces), "observed_drop_refs": dropped,
               "frame_issues": sorted(frames_blocked), "scheduler_issues": sorted(wait_blocked),
               "paired_wakeups": len(waits), "unpaired_wakeups": unpaired}
    metrics, refs = {}, {}
    if not frames_blocked:
        metrics["dropped_surface_frames"] = len(dropped)
        refs["dropped_surface_frames"] = dropped or list(dict.fromkeys([surfaces[0]["event_id"], surfaces[-1]["event_id"]]))
    if not wait_blocked:
        blocked = _blocked_intervals(events)
        if blocked:
            summary["longest_sleep_intervals"] = sorted(blocked, key=lambda r: -r["ms"])[:5]
            for cause, key in (("io_wait", "kernel_io_wait_max_ms"), ("unknown", "unclassified_sleep_max_ms")):
                selected = [r for r in blocked if r["cause"] == cause]
                if selected:
                    peak = max(selected, key=lambda r: r["ms"])
                    metrics[key], refs[key] = peak["ms"], peak["refs"]
        ordered_waits = sorted(waits, key=lambda w: w["ms"])
        summary["longest_wakeups"] = ordered_waits[-5:][::-1]
        middle = len(waits) // 2
        center = ordered_waits[(len(waits)-1)//2:middle+1]
        metrics["main_wakeup_median_ms"] = median(w["ms"] for w in center)
        metrics["main_wakeup_max_ms"] = ordered_waits[-1]["ms"]
        refs["main_wakeup_median_ms"] = [ref for w in center for ref in w["refs"]]
        refs["main_wakeup_max_ms"] = ordered_waits[-1]["refs"]
    display_events = [e for e in events if e.get("trace_type") == "display"]
    if display_events or any(e.get("display_token") for e in surfaces):
        problems = set(frames_blocked)
        if any(not e.get("display_token") for e in surfaces) or "missing or ambiguous display frame" in reasons:
            problems.add("incomplete display linkage")
        if any(e["present_type"] not in (1, 2, 3, 4) for e in display_events):
            problems.add("unknown display presentation state")
        if len({e["cookie"] for e in display_events}) != len(display_events):
            problems.add("duplicate display cookie")
        summary.update(display_count=len(display_events), display_issues=sorted(problems))
        if not problems and display_events:
            lost = [e["event_id"] for e in display_events if e["present_type"] == 4]
            metrics["dropped_display_frames"] = len(lost)
            refs["dropped_display_frames"] = lost or [display_events[0]["event_id"]]
    if pairs or invalid:
        if common or "multiple process lifetimes" in wait_blocked or reasons.intersection(
                {"interned event name unavailable", "track or timestamp unavailable"}):
            invalid.update(pairs)
        summary["annotation_issues"] = ["invalid or incomplete " + name for name in sorted(invalid)]
        for name, spans in pairs.items():
            if name not in invalid:
                longest = max(spans, key=lambda w: w["ms"])
                metrics[name] = longest["ms"]
                refs[name] = longest["refs"]
    return {"ok": bool(metrics), "trace_summary": summary, "refs": refs, **metrics}
