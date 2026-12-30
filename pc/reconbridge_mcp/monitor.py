"""Bounded resource history. Poll only an existing, explicitly selected service."""
import argparse
from contextlib import closing
import json
import shutil
import sqlite3
import time

from .journal import Journal
from .contracts import negotiate

KEEP = 1440


def history(store, project, device, limit=60):
    with closing(sqlite3.connect(store.path)) as db:
        rows = db.execute("""SELECT body FROM journal WHERE kind='resource' AND project=?
            AND device=? ORDER BY id DESC LIMIT ?""", (project, device, limit))
        return [json.loads(row[0]) for row in rows][::-1]


def record(store, project, device, sample):
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        store.append(db, "resource", project, device, "-", sample)
        db.execute("""DELETE FROM journal WHERE id IN (SELECT id FROM journal WHERE kind='resource'
            AND project=? AND device=? ORDER BY id DESC LIMIT -1 OFFSET ?)""", (project, device, KEEP))


def _number(value):
    return value if type(value) is int and value >= 0 else None


def observe(get, instance):
    first = get("/health")
    if first.get("status") != "ok" or negotiate(first, {"resource_status": 1})["resource_status"] != "ready":
        return {"gap": "unsupported resource protocol"}
    if first.get("service_instance_id") != instance:
        return {"gap": "service instance changed", "stop": True}
    events = get("/event_stream/status?limit=0")
    if get("/health").get("service_instance_id") != instance:
        return {"gap": "service restarted during observation", "stop": True}
    resources = first.get("resources") or {}
    row = {k: _number(resources.get(k)) for k in ("cpu_us", "rss_bytes", "threads")}
    row.update({k: _number(events.get(k)) for k in
                ("latest_seq", "retained", "overwritten_total", "subscriber_dropped_total")})
    queues = events.get("subscribers")
    if isinstance(queues, list) and all(_number(q.get("queued")) is not None for q in queues):
        row.update(subscribers=len(queues), queued=sum(q["queued"] for q in queues))
    if None in row.values() or "queued" not in row:
        row["gap"] = "partial resource data"
    return row


def monitor(store, project, device, instance, get, duration, interval, phase, emit):
    if not all((project, device, instance)) or not 0 < duration <= 604800 or not 1 <= interval <= 3600:
        raise ValueError("explicit binding and bounded duration and interval required")
    start = time.monotonic()
    last = None
    ok = True
    while True:
        tick = time.monotonic()
        try:
            row = observe(get, instance)
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            row = {"gap": type(exc).__name__}
        tasks = store.overview(project, device)
        row["tasks"] = [{"id": t["task_id"], "state": t["state"], "cursor": t["cursor"], "total": t["total"],
                         "verify": t["pending_verification"], "cleanup": len(t["pending_cleanup"])}
                        for t in tasks if t["state"] not in ("done", "expired", "cancelled")
                        or t["pending_verification"] or t["pending_cleanup"]][:64]
        row.update(at=time.time(), project=project, device=device, phase=phase, service_instance_id=instance)
        try:
            row["host_free_bytes"] = shutil.disk_usage(store.root).free
        except OSError:
            row["host_free_bytes"] = None
            row.setdefault("gap", "host disk information unavailable")
        if last and not row.get("gap") and not last[1].get("gap") and tick > last[0]:
            delta = row["cpu_us"] - last[1]["cpu_us"]
            if delta >= 0:
                row["cpu_pct"] = round(delta / ((tick - last[0]) * 10000), 3)
            else:
                row["gap"] = "CPU counter reset"
        if row.get("gap"):
            ok = False
        last = (tick, row)
        try:
            record(store, project, device, row)
        except sqlite3.Error:
            emit(dict(row, gap="history write failed", stop=True))
            return False
        emit(row)
        if row.get("stop") or time.monotonic() + interval >= start + duration:
            return ok
        time.sleep(interval)


def main(args):
    import httpx
    from .settings import settings
    parser = argparse.ArgumentParser()
    for key in ("project", "device", "instance"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--phase", choices=["idle", "capture", "burst", "reconnect", "cleanup"], required=True)
    opts = parser.parse_args(args)
    if not settings.url or not settings.token:
        parser.error("set RECONBRIDGE_URL and RECONBRIDGE_TOKEN for the existing service")
    store = Journal(settings.workdir / ".studio")
    with httpx.Client(base_url=settings.url, headers={"X-Token": settings.token},
                      timeout=5, trust_env=False) as client:
        def get(path):
            try:
                return client.get(path).raise_for_status().json()
            except httpx.HTTPError as exc:
                raise OSError("health request failed") from exc

        ok = monitor(store, opts.project, opts.device, opts.instance, get, opts.duration,
                     opts.interval, opts.phase, lambda row: print(json.dumps(row), flush=True))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
