"""Paint timings measured in the viewer's own browser (back/forward and scroll).

A headless browser on primary does not see what a long-lived desktop tab sees, so the web
client measures, in the person's browser, how long a history step or a scroll stop takes
until every thumbnail in view has loaded (web/src/lib/paintTiming.ts). Each report is
one journal line `client-timing {...}` — read them with
`journalctl --user -u kura-api | grep client-timing`.

Screens (a page load, a link, Back/Forward) are also kept as a sample in client_timing
(migration 0295): at most one per person and screen every SAMPLE_S seconds, for the timing
view on /status — per screen, p50/p95 of the slowest API answer it waited for and of the time
until every image in view was drawn, against the 40 ms target and the 200 ms line (owner
2026-11-29). Scroll stops stay in the journal only.
"""
from __future__ import annotations

import json
import os
import logging
import random
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError

router = APIRouter(prefix="/api", tags=["client-timing"])
_log = logging.getLogger("kura.client_timing")

# review: the review screen's own recoveries (a refused answer, a resend, a retried read; owner 2026-12-03)
_KINDS = {"back", "forward", "scroll", "load", "navigate", "review"}
_SCREEN_KINDS = {"back", "forward", "load", "navigate"}
_NUMBERS = ("first_frame_ms", "filled_ms", "visible", "unfilled", "longtask_ms", "longtask_max_ms",
            "heap_mb", "dom_nodes", "failed", "fetched", "held", "pending", "api_ms", "api_count",
            "status", "attempt", "ms")
_TEXTS = {"path": 300, "build": 40, "from": 300, "nav_type": 20, "entry": 8, "proto": 24, "doc_proto": 12,
          "screen": 120, "event": 40, "reason": 80}
# The sample kept for the timing view: one per person and screen this often.
SAMPLE_S = 10
_sampled: dict[tuple[str, str], float] = {}
# Rows older than this are removed now and then by the insert path (KEEP_DAYS, ~1 in PRUNE_EVERY).
KEEP_DAYS = 30
PRUNE_EVERY = 200
_INSERT = text("""INSERT INTO client_timing (screen, kind, api_ms, api_count, media_ms, timed_out, build)
                  VALUES (:screen, :kind, :api_ms, :api_count, :media_ms, :timed_out, :build)""")
_PRUNE = text("DELETE FROM client_timing WHERE at < now() - make_interval(days => :days)")
# A browser sends a handful a minute; these bound what a runaway tab (or anyone holding a
# session) can put in the journal: a small body, and per user a fixed number per minute.
MAX_BODY = 4096
PER_MINUTE = 60
_recent: dict[str, deque] = defaultdict(deque)


def _admit(user: str, now: float) -> bool:
    seen = _recent[user]
    while seen and now - seen[0] > 60:
        seen.popleft()
    if len(seen) >= PER_MINUTE:
        return False
    seen.append(now)
    return True


def _sample(user: str, screen: str, now: float) -> bool:
    key = (user, screen)
    if now - _sampled.get(key, -SAMPLE_S) < SAMPLE_S:
        return False
    _sampled[key] = now
    if len(_sampled) > 5000:   # forget the oldest half; a person's next screen is sampled again
        for k in sorted(_sampled, key=_sampled.get)[:2500]:
            del _sampled[k]
    return True


# Whether client_timing exists, looked up at most every TABLE_RECHECK_S: where it does not (a replica; the canonical
# before its migration) storing is not tried — 12-07, every sample was a failed INSERT in the server log (144 an hour).
TABLE_RECHECK_S = 600
_table: dict = {"exists": None, "at": 0.0}


async def _table_exists(db: AsyncSession, now: float) -> bool:
    if _table["exists"] is None or now - _table["at"] >= TABLE_RECHECK_S:
        found = (await db.execute(text("SELECT to_regclass('public.client_timing') IS NOT NULL"))).scalar()
        _table.update(exists=bool(found), at=now)
    return _table["exists"]


async def _keep(db: AsyncSession, line: dict) -> None:
    """Store one screen's timing; the replica (no table, read-only) and any failure only skip it."""
    try:
        if not await _table_exists(db, time.monotonic()):
            return
        await db.execute(_INSERT, {"screen": line["screen"], "kind": line["kind"], "api_ms": line.get("api_ms"),
                                   "api_count": min(int(line.get("api_count", 0)), 32767) if "api_count" in line else None,
                                   "media_ms": line["filled_ms"], "timed_out": bool(line.get("timed_out")),
                                   "build": line.get("build")})
        if random.randrange(PRUNE_EVERY) == 0:
            await db.execute(_PRUNE, {"days": KEEP_DAYS})
        await db.commit()
    except Exception as e:   # noqa: BLE001 - the journal line is already written
        await db.rollback()
        _log.info("client-timing not stored: %s", type(e).__name__)


@router.post("/client-timing", status_code=204)
async def client_timing(request: Request, user: User = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)) -> None:
    # Count what actually arrives (a chunked body has no Content-Length to trust).
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise KuraError(413, "timing_too_large", context={"max_bytes": MAX_BODY},
                            fix="Send one timing per request; web/src/lib/paintTiming.ts sends well under the limit.")
    try:
        body = json.loads(raw)
    except ValueError:
        raise KuraError(422, "timing_not_json", fix="Send a JSON object (see web/src/lib/paintTiming.ts).")
    if not isinstance(body, dict):
        raise KuraError(422, "timing_not_json", fix="Send a JSON object (see web/src/lib/paintTiming.ts).")
    if not _admit(user.name, time.monotonic()):
        raise KuraError(429, "too_many_timings", context={"per_minute": PER_MINUTE},
                        fix="Timings are dropped until the minute passes; nothing else is affected.")
    kind = body.get("kind")
    if kind not in _KINDS:
        raise KuraError(422, "unknown_timing_kind", context={"kinds": sorted(_KINDS)},
                        fix="Send kind as one of the listed values.")
    line: dict = {"kind": kind, "user": user.name}
    for key in _NUMBERS:
        value = body.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e9:
            line[key] = round(value, 1)
    for key, limit in _TEXTS.items():
        value = body.get(key)
        if isinstance(value, str):
            line[key] = value[:limit]
    for flag in ("timed_out", "partial"):
        if body.get(flag) is True:
            line[flag] = True
    # WARNING so it reaches the journal under the API's default log level; it is a record, not an alarm.
    _log.warning("client-timing %s", json.dumps(line, ensure_ascii=False, sort_keys=True))
    if kind in _SCREEN_KINDS and line.get("screen") and "filled_ms" in line \
            and _sample(user.name, line["screen"], time.monotonic()):
        await _keep(db, line)


_SCREENS = text("""
    SELECT screen, count(*) AS n,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY api_ms) AS api_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY api_ms) AS api_p95,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY media_ms) AS media_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY media_ms) AS media_p95,
           count(*) FILTER (WHERE timed_out) AS timed_out,
           max(at) AS last_at
      FROM client_timing
     WHERE at >= now() - make_interval(days => :days)
     GROUP BY screen
     ORDER BY count(*) DESC, screen
     LIMIT 100
""")


@router.get("/client-timing/screens")
async def screens(days: int = Query(7, ge=1, le=KEEP_DAYS), user: User = Depends(get_current_user),
                  db: AsyncSession = Depends(get_db)) -> dict:
    """Per screen over the last `days`: p50/p95 of the slowest API answer each visit waited for
    (api_ms) and of the time until every image in view was drawn (media_ms), in the viewer's browser."""
    try:
        rows = (await db.execute(_SCREENS, {"days": days})).mappings().all()
    except Exception as e:   # noqa: BLE001 - the replica has no table (0295 is canonical-only)
        await db.rollback()
        return {"days": days, "available": False, "reason": type(e).__name__, "target_ms": 40, "issue_ms": 200, "screens": []}
    r1 = lambda v: None if v is None else round(float(v), 1)
    return {"days": days, "available": True, "target_ms": 40, "issue_ms": 200,
            "screens": [{"screen": r["screen"], "n": r["n"], "timed_out": r["timed_out"],
                         "api_p50": r1(r["api_p50"]), "api_p95": r1(r["api_p95"]),
                         "media_p50": r1(r["media_p50"]), "media_p95": r1(r["media_p95"]),
                         "last_at": r["last_at"].isoformat() if r["last_at"] else None} for r in rows]}


# ── slow SQL, as kura-cc-tagger's slow-query watch writes it (1.449.0; kuralead 2026-12-04) ──────────────────────────
SLOW_QUERY_STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "slow-query.json"


@router.get("/client-timing/slow-queries")
async def slow_queries(user: User = Depends(get_current_user)) -> dict:
    """The slow-query watch's last snapshot (schema kura-slow-query/1, refreshed every 10 min on the canonical node):
    statements over the 200 ms incident line and between 40 and 200 ms, with their mean since the previous run. A
    missing or unreadable file is said as such (available: false), never as "no slow queries"."""
    try:
        doc = json.loads(SLOW_QUERY_STATE.read_text())
    except FileNotFoundError:
        return {"available": False, "reason": "not_written"}
    except (OSError, ValueError):
        return {"available": False, "reason": "unreadable"}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-slow-query/1":
        return {"available": False, "reason": "unknown_schema"}
    at = doc.get("at")
    return {"available": True, **doc, "age_s": round(time.time() - at) if isinstance(at, (int, float)) else None}
