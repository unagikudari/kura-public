"""How each tagger node works over the last hours (owner 2026-12-03: 「trainerは忙しいかもしれない。ブリーフィングで他のノード
の使用率の低下が見えるのでは」 — tonight trainer yielded 20:03–22:58 behind an OOM-looping judge at GPU 0% and nobody
noticed). Stage 1: the speed history, from what is already recorded — each tagged image is one post_tag_audit row with its
host and time (tagger/worker → api/services/tagging.py, source 'auto_tag'). GPU use and the reason a worker waits are not
recorded yet (stage 2, tagger_node_sample).

post_tag_audit has no index on created_at, so the window is found from the primary key: the newest row older than the
window bounds an id range, and only that range is scanned. That relies on ids following time, which holds
because every writer takes created_at's default now() at insert (a row written later with an older time would be
missed). The answer is cached for CACHE_S and refreshed in the
background, so the dashboard never waits on the scan (the 40 ms target)."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

CACHE_S = 60
HOURS = 24
STEP_MIN = 5
RECENT_MIN = 15          # "now" = the last 15 minutes
SLOW_SHARE = 0.25        # under a quarter of the node's own 24 h pace (while working) counts as slow

_BOUNDARY = text("""SELECT id FROM post_tag_audit WHERE created_at < :cutoff ORDER BY id DESC LIMIT 1""")
_BUCKETS = text("""
    SELECT host, floor(extract(epoch FROM created_at) / :step)::bigint AS bucket, count(*) AS images, max(created_at) AS last_at
      FROM post_tag_audit
     WHERE id > :boundary AND created_at >= :cutoff AND source = 'auto_tag' AND host IS NOT NULL
     GROUP BY 1, 2
""")
_NODES = text("""
    SELECT w.host, w.description, n.release_id, n.verified, n.reported_at,
           CASE WHEN n.reported_at IS NULL THEN 'missing'
                WHEN now() - n.reported_at < interval '5 minutes' THEN 'active'
                WHEN now() - n.reported_at < interval '1 hour' THEN 'stale'
                ELSE 'dead' END AS liveness
      FROM tagger_expected_worker w LEFT JOIN tagger_node_state n ON n.host = w.host
""")


def shape(nodes: list[dict], rows: list[dict], now: datetime, hours: int = HOURS, step_min: int = STEP_MIN) -> dict:
    """The dashboard's answer: per node its images in each step of the window and its state now.

    state: working (images in the last RECENT_MIN), slow (working, but under SLOW_SHARE of its own window pace),
    stopped (reports, but no image in RECENT_MIN — it waits or is stuck; stage 2 says why), silent (no report for
    5 minutes or more), missing (never reported). stopped and silent are the red ones."""
    step = step_min * 60
    last_bucket = int(now.timestamp()) // step
    count = hours * 60 // step_min
    first_bucket = last_bucket - count + 1
    starts = [datetime.fromtimestamp((first_bucket + i) * step, timezone.utc).isoformat() for i in range(count)]
    by_host: dict[str, dict] = {}
    for r in rows:
        h = by_host.setdefault(r["host"], {"series": [0] * count, "last_at": None})
        i = int(r["bucket"]) - first_bucket
        if 0 <= i < count:
            h["series"][i] += int(r["images"])
        if r["last_at"] and (h["last_at"] is None or r["last_at"] > h["last_at"]):
            h["last_at"] = r["last_at"]
    hosts = {n["host"]: dict(n) for n in nodes}
    for host in by_host:
        hosts.setdefault(host, {"host": host, "description": None, "release_id": None, "verified": None,
                                "reported_at": None, "liveness": "unexpected"})
    recent_buckets = max(1, RECENT_MIN // step_min)
    out = []
    for host, n in hosts.items():
        h = by_host.get(host, {"series": [0] * count, "last_at": None})
        series = h["series"]
        recent = sum(series[-recent_buckets:]) / (recent_buckets * step_min)
        working_steps = [v for v in series if v]
        pace = (sum(working_steps) / (len(working_steps) * step_min)) if working_steps else 0.0
        if n["liveness"] == "missing":
            state = "missing"
        elif n["liveness"] in ("stale", "dead"):
            state = "silent"
        elif recent == 0:
            state = "stopped"
        elif pace and recent < SLOW_SHARE * pace:
            state = "slow"
        else:
            state = "working"
        # since when: the start of the trailing run of empty steps (stopped/silent), or None
        idle_from = None
        if state in ("stopped", "silent", "missing"):
            k = count
            while k > 0 and series[k - 1] == 0:
                k -= 1
            idle_from = starts[k] if k < count else None
            if k == 0:
                idle_from = None   # nothing in the whole window: "for more than the window"
        out.append({
            "host": host, "description": n.get("description"), "liveness": n["liveness"],
            "reported_at": n["reported_at"].isoformat() if n.get("reported_at") else None,
            "release_id": n.get("release_id"), "verified": n.get("verified"),
            "state": state, "per_min_now": round(recent, 1), "per_min_pace": round(pace, 1),
            "images_window": sum(series), "last_image_at": h["last_at"].isoformat() if h["last_at"] else None,
            "idle_from": idle_from, "idle_all_window": state in ("stopped", "silent", "missing") and not any(series),
            "series": series,
        })
    rank = {"silent": 0, "stopped": 1, "missing": 2, "slow": 3, "working": 4}
    out.sort(key=lambda x: (rank.get(x["state"], 9), x["host"]))
    return {"server_now": now.isoformat(), "hours": hours, "step_min": step_min, "starts": starts, "nodes": out,
            "source": "post_tag_audit (auto_tag); GPU use and wait reasons arrive with stage 2"}


async def read(db, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=HOURS)
    await db.execute(text("SET LOCAL statement_timeout = '20s'"))
    boundary = (await db.execute(_BOUNDARY, {"cutoff": cutoff})).scalar_one_or_none() or 0
    rows = [dict(r) for r in (await db.execute(_BUCKETS, {"boundary": boundary, "cutoff": cutoff,
                                                          "step": STEP_MIN * 60})).mappings().all()]
    nodes = [dict(r) for r in (await db.execute(_NODES)).mappings().all()]
    return shape(nodes, rows, now)


# One answer for all API workers: a refresh writes it to STATE (atomic rename) under a non-blocking lock, so the scan
# runs once a minute in total (not once per worker), and no request ever waits for it — before the first answer
# exists the API says warming and the page asks again (2026-12-03: per-worker caches made each worker's first request
# wait 0.6–0.8 s for the scan, against the 40 ms target).
import fcntl
import json
import os
from pathlib import Path

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "node-activity.json"
_task: dict = {"task": None}


def _read_state(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


async def _refresh(session_factory, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return                       # another worker is refreshing
        current = _read_state(path)
        if current and time.time() - current.get("written_at", 0) < CACHE_S:
            return                       # it just finished
        t = time.perf_counter()
        async with session_factory() as db:
            async with db.begin():
                value = await read(db)
        value.update(written_at=time.time(), query_ms=round((time.perf_counter() - t) * 1000))
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(value, default=str))
        os.replace(tmp, path)


async def cached(session_factory, path: Path | None = None) -> dict:
    """The shared answer at once; a background refresh when it is older than CACHE_S; warming before the first."""
    path = path or STATE
    value = _read_state(path)
    stale = value is None or time.time() - value.get("written_at", 0) > CACHE_S
    if stale and (_task["task"] is None or _task["task"].done()):
        _task["task"] = asyncio.create_task(_refresh(session_factory, path))
    if value is None:
        return {"warming": True, "nodes": [], "retry_ms": 2000}
    return {**value, "age_s": round(time.time() - value.get("written_at", 0))}
