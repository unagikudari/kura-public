"""The dashboards' index: one line of state and the alarms of each area (owner 2026-12-05, #94: 入口は 1 つ、/dashboards
が目次 — docs/notes/dashboards-unification.md).

    GET /api/dashboards/summary  →  {generated_at, cards: {key: {state, line, alarms: [{signal, label, count, href}],
                                                                ms}}}

The web keeps the catalogue of screens (web/src/lib/dashboards.ts: titles, addresses, which ones are on the new build);
this answers only what each area knows about itself right now. `state` is ok | warn | alarm | unknown, always shown
with words. An alarm's `signal` is a stable key (slow_sql:incidents, backup:not_seen, …) — the same rows go out as
kura-status/1 to Review later (the note's (3)); nothing here turns them into tasks.

Each summary is a light read (a file, a GROUP BY on a small table) with a deadline: one that does not answer in time is
`unknown` with the reason, never a slow index. The whole answer is kept 30 s per worker so the index and every page's
nav strip read it freely.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import os
import time
from typing import Awaitable, Callable

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import async_session, get_db

router = APIRouter(prefix="/api/dashboards", tags=["dashboards"])

DEADLINE_S = 0.15
CACHE_S = 30.0
_cache: dict = {"at": 0.0, "doc": None}

Summary = Callable[[], Awaitable[dict]]
SUMMARIES: dict[str, Summary] = {}


def summary(key: str):
    """Register an area's summary: an async function answering {state, line, alarms}."""
    def deco(fn: Summary) -> Summary:
        SUMMARIES[key] = fn
        return fn
    return deco


def _card(state: str, line: str, alarms: list[dict] | None = None) -> dict:
    return {"state": state, "line": line, "alarms": alarms or []}


async def _rows(sql: str, **params) -> list[dict]:
    async with async_session() as db:
        return [dict(r) for r in (await db.execute(text(sql), params)).mappings().all()]


@summary("tasks")
async def _tasks() -> dict:
    from api.routers.tasks import canonical_only
    try:
        canonical_only()
    except Exception:                                   # a replica has no task table
        return _card("unknown", "タスク表は primary だけ")
    by_state = {r["state"]: r["n"] for r in await _rows("SELECT state, count(*) AS n FROM kura_task GROUP BY state")}
    causes = await _rows("SELECT c.key, c.label, count(t.id) AS n FROM kura_task_cause c "
                         "LEFT JOIN kura_task t ON t.cause = c.key GROUP BY c.key, c.label")
    fixing = {r["k"] for r in await _rows("SELECT DISTINCT fixes_cause AS k FROM kura_task WHERE fixes_cause IS NOT NULL")}
    unfixed = [c for c in causes if c["n"] >= 2 and c["key"] not in fixing]
    open_n = sum(n for s, n in by_state.items() if s != "done")
    owner_n = by_state.get("owner_waiting", 0)
    alarms = [{"signal": f"tasks:unfixed_cause:{c['key']}", "label": f"原因の型『{c['label']}』{c['n']} 回・直しのタスクなし",
               "count": c["n"], "href": "/dashboards/tasks"} for c in unfixed]
    if owner_n:
        alarms.append({"signal": "tasks:owner_waiting", "label": "owner待ち", "count": owner_n,
                       "href": "/dashboards/tasks"})
    state = "alarm" if unfixed else "warn" if owner_n else "ok"
    return _card(state, f"開いたタスク {open_n} 件・owner待ち {owner_n} 件", alarms)


@summary("age")
async def _age() -> dict:
    """The owner's age-check queue (#194): waiting posts are the owner's to answer, so they are 注意, never 異常."""
    try:
        rows = await _rows("SELECT count(*) AS n FROM age_state WHERE state = 'pending'")
    except Exception:                                   # a replica or an archive without the age tables
        return _card("unknown", "年齢の確認は primary だけ")
    n = rows[0]["n"] if rows else 0
    if not n:
        return _card("ok", "待ち 0 件")
    return _card("warn", f"owner の答え待ち {n} 件", [{"signal": "age:pending", "label": "年齢の確認待ち", "count": n,
                                                     "href": "/dashboards/age"}])


@summary("slow_sql")
async def _slow_sql() -> dict:
    from api.routers.client_timing import SLOW_QUERY_STATE
    try:
        doc = json.loads(await asyncio.to_thread(SLOW_QUERY_STATE.read_text))
    except FileNotFoundError:
        return _card("unknown", "遅い SQL の見張りがまだ書いていない")
    except (OSError, ValueError):
        return _card("unknown", "遅い SQL の記録を読めない")
    incidents = [q for q in doc.get("incidents") or [] if not q.get("background")]
    watch = doc.get("watch") or []
    screens = doc.get("screen_requests") or []
    age = time.time() - doc["at"] if isinstance(doc.get("at"), (int, float)) else None
    alarms = []
    if incidents:
        alarms.append({"signal": "slow_sql:incidents", "label": "200ms 超の SQL", "count": len(incidents),
                       "href": "/dashboards/slow-sql"})
    if screens:
        alarms.append({"signal": "slow_sql:screen_requests", "label": "200ms 超の画面の要求", "count": len(screens),
                       "href": "/dashboards/slow-sql"})
    if watch:
        alarms.append({"signal": "slow_sql:watch", "label": "40〜200ms の SQL", "count": len(watch),
                       "href": "/dashboards/slow-sql"})
    stale = age is not None and age > 3 * 600
    state = "alarm" if incidents or screens else "warn" if watch or stale else "ok"
    line = f"200ms 超 {len(incidents)}・追跡 {len(watch)}" + (f"・記録が {round(age / 60)} 分前" if stale else "")
    return _card(state, line, alarms)


QUIET_INTAKE_S = 6 * 3600   # intake runs all day (hundreds an hour): six quiet hours is worth a look, not an alarm


@summary("status")
async def _status() -> dict:
    """the intake: the newest post's age and the last hour's count, both on ix_post_creation_time"""
    rows = await _rows("""SELECT (SELECT max(creation_time) FROM post) AS latest,
                                 (SELECT count(*) FROM post
                                  WHERE creation_time >= (now() AT TIME ZONE 'utc') - interval '1 hour') AS h1""")
    latest, h1 = rows[0]["latest"], rows[0]["h1"]
    if latest is None:
        return _card("unknown", "まだ画像がない")
    from datetime import datetime
    age = (datetime.utcnow() - latest).total_seconds()
    quiet = age > QUIET_INTAKE_S
    alarms = [{"signal": "status:intake_quiet", "label": "取り込みが止まっている", "count": 1, "href": "/status"}] if quiet else []
    line = f"取り込み {h1:,} / 1 時間" + (f"・最後の取り込みが {round(age / 3600)} 時間前" if quiet else "")
    gaps, fell = await _viewing_copy_alarms()
    if gaps:
        alarms.append({"signal": "status:viewing_copy_gaps", "label": "閲覧用の写しの無い post", "count": gaps,
                       "href": "/status"})
        line += f"・写しの無い post {gaps:,}"
    if fell:
        alarms.append({"signal": "status:viewing_fallthrough", "label": "閲覧が原本へ落ちた post (24 時間)",
                       "count": fell, "href": "/status"})
    unrecorded = await _unrecorded_self_made()
    if unrecorded:
        alarms.append({"signal": "status:self_made_unrecorded", "label": "来歴の無い自作の出力", "count": unrecorded,
                       "href": "/status"})
        line += f"・来歴の無い自作 {unrecorded:,}"
    return _card("alarm" if unrecorded or gaps or fell else "warn" if quiet else "ok", line, alarms)


async def _viewing_copy_alarms() -> tuple[int, int]:
    """#309: (shown posts without a viewing copy, from the 30-minute statistic; posts the viewing route answered with
    the original in the last 24 h). The statistic is read, not counted here."""
    from api.services import dashboard_stats, viewing_copy
    async with async_session() as db:
        value, _at = await dashboard_stats.read(db, "viewing_copy_gaps")
    return viewing_copy.gap_total(value), viewing_copy.fallthroughs()


async def _unrecorded_self_made() -> int:
    """#298: self-made images taken in after the backfill (0260 read every earlier one out of post.source) that came
    without the maker's generation record (docs/notes/upload-generation.md). Self-made = a comfy source or the tag
    comfyui / ai-generated. Only ids past the backfill are read, on the post primary key."""
    rows = await _rows("""
        WITH since AS (SELECT coalesce(max(post_id), 0) AS id FROM post_generation WHERE read_from <> 'writer'),
        made AS (
          SELECT p.id FROM post p, since
           WHERE p.id > since.id
             AND (p.source ~* 'comfy' OR EXISTS (
                   SELECT 1 FROM post_tag pt JOIN tag_name n ON n.tag_id = pt.tag_id
                    WHERE pt.post_id = p.id AND n.name IN ('comfyui', 'ai-generated'))))
        SELECT count(*) AS n FROM made
         WHERE NOT EXISTS (SELECT 1 FROM post_generation g WHERE g.post_id = made.id AND g.read_from = 'writer')""")
    return int(rows[0].get("n") or 0) if rows else 0


BACKUP_RUN = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura/status/kura-library-recovery.json"
BACKUP_SEEN = Path.home() / ".local/state/kura-library-backup/status.json"
BACKUP_MAX_AGE_S = 8 * 86400   # weekly backups: a verified one older than 8 days means a week was missed


@summary("backup")
async def _backup() -> dict:
    """The library backup (#273, 12-06: every run since 12-01 failed and nothing here said so). Red when the last run
    failed, when the newest verified backup is older than 8 days, or when no backup can be seen at all."""
    def read(path: Path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None
    run, seen = await asyncio.to_thread(read, BACKUP_RUN), await asyncio.to_thread(read, BACKUP_SEEN)
    alarms, parts = [], []
    row = ((run or {}).get("rows") or [{}])[0]
    if row.get("state") == "error":
        alarms.append({"signal": "backup:last_run_failed", "label": "最後の backup が失敗", "count": 1,
                       "detail": (row.get("detail") or "")[:300], "href": "/settings/backup"})
        parts.append("最後の回が失敗")
    elif row.get("state") == "warn":
        parts.append(f"実行中 ({row.get('phase') or '?'})")
    backup = (seen or {}).get("backup") or {}
    verified = backup.get("verified_at")
    if (seen or {}).get("state") == "verified" and verified:
        age = time.time() - datetime.fromisoformat(verified).timestamp()
        parts.append(f"検証済み {round(age / 86400, 1)} 日前")
        if age > BACKUP_MAX_AGE_S:
            alarms.append({"signal": "backup:verified_too_old", "label": "検証済みの backup が 8 日より古い",
                           "count": 1, "href": "/settings/backup"})
    else:
        alarms.append({"signal": "backup:not_seen", "label": "検証済みの backup が見えない", "count": 1,
                       "detail": f"reader state: {(seen or {}).get('state', 'no report')}",
                       "href": "/settings/backup"})
        parts.append("検証済みが見えない")
    return _card("alarm" if alarms else "ok", "backup: " + "・".join(parts), alarms)




@summary("tagger")
async def _tagger() -> dict:
    from api.routers.pools import _dashboard_nodes
    async with async_session() as db:
        nodes, unexpected = await _dashboard_nodes(db)
    by = {}
    for n in nodes:
        by[n["liveness"] or "missing"] = by.get(n["liveness"] or "missing", 0) + 1
    down = by.get("dead", 0) + by.get("missing", 0)
    stale = by.get("stale", 0)
    alarms = []
    if down:
        alarms.append({"signal": "tagger:nodes_down", "label": "1 時間以上報告のないノード", "count": down,
                       "href": "/tagger-dashboard#nodes"})
    if stale:
        alarms.append({"signal": "tagger:nodes_stale", "label": "報告が古いノード", "count": stale,
                       "href": "/tagger-dashboard#nodes"})
    if unexpected:
        alarms.append({"signal": "tagger:nodes_unexpected", "label": "未登録ノードからの報告", "count": len(unexpected),
                       "href": "/tagger-dashboard#nodes"})
    state = "alarm" if down else "warn" if stale or unexpected else "ok"
    return _card(state, f"ノード 稼働 {by.get('active', 0)} / {len(nodes)}" + (f"・停止 {down}" if down else ""), alarms)


async def _one(key: str, fn: Summary, deadline: float = DEADLINE_S) -> dict:
    t = time.perf_counter()
    try:
        card = await asyncio.wait_for(fn(), deadline)
    except asyncio.TimeoutError:
        card = _card("unknown", f"要約が {int(deadline * 1000)}ms で答えない")
    except Exception as exc:  # noqa: BLE001 - one area's failure is that card's state, not the index's
        card = _card("unknown", f"要約を読めない ({type(exc).__name__})")
    card["ms"] = round((time.perf_counter() - t) * 1000, 1)
    return card


async def compute_cards(deadline: float = DEADLINE_S) -> dict:
    """Every area's card, core and installed extensions, each under its deadline (the index's 150 ms; the status
    writer, which serves no page and starts with no open connection, gives each more)."""
    from api import extension_hooks
    areas = {**SUMMARIES, **{k: fn for k, fn in extension_hooks.dashboard_summaries().items() if k not in SUMMARIES}}
    keys = list(areas)
    cards = await asyncio.gather(*(_one(k, areas[k], deadline) for k in keys))
    return dict(zip(keys, cards))


# The cards the 2-minute stats timer computes for Review's status (scripts/dashboard_stats_refresh.py) are kept as a
# dashboard_stat row, and the index reads that: an open screen read every minute does not recompute every area (one
# read could hold the database for a second; 01:17-02:17 on 12-07 an open tab read this 671 times). Older than
# CARDS_FRESH_S (the timer has stopped) or absent (before its first run), the index computes as before.
CARDS_KEY = "dashboard_cards"
CARDS_FRESH_S = 600


@router.get("/summary")
async def dashboards_summary(response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    from api.services import dashboard_stats
    stored, at = await dashboard_stats.read(db, CARDS_KEY)
    if stored and at is not None and time.time() - at.timestamp() <= CARDS_FRESH_S:
        return {"generated_at": at.timestamp(), "cards": stored}
    now = time.time()
    if _cache["doc"] is None or now - _cache["at"] > CACHE_S:
        _cache["doc"] = {"generated_at": now, "cards": await compute_cards()}
        _cache["at"] = now
    return _cache["doc"]


# ── the same alarms as kura-status/1 rows for Review (the note's (3); kawalead 2026-12-05: the row's fields stay
# host・kind・name・declared・observed・state (+ href), kind dashboard_alarm; state is ok | warn | error only — warn is
# shown on Review's Console, error is also pushed once to the row's owner_lane; a row carries counts, never a work's or a
# person's name: the href's screen shows those). Kura writes, Review reads; nothing here becomes a task.
# owner_lane (kuralead 12-05): each signal kind's owner is declared as data (kura_signal_owner, 0244 — the longest
# declared prefix of the signal wins, the empty prefix catches what nobody declared); no lane name is written here.
STATUS_SCHEMA = "kura-status/1"
_STATUS_STATE = {"alarm": "error", "warn": "warn", "ok": "ok"}   # an area that cannot be read is warn: look, not broken
_WORST = ("ok", "warn", "error")


def owner_of(signal: str, owners: dict[str, str]) -> str | None:
    """The lane declared for this signal: the longest declared prefix it starts with."""
    best = max((p for p in owners if signal.startswith(p)), key=len, default=None)
    return owners[best] if best is not None else None


def status_doc(cards: dict, *, host: str, at: str, owners: dict[str, str] | None = None) -> dict:
    """kura-status/1 for the dashboards: one row per alarm (its signal is the row's name, its count what is observed
    against a declared 0), and one per area whose summary could not be read (warn)."""
    rows = []
    for area, card in cards.items():
        if card.get("state") not in _STATUS_STATE:
            rows.append({"host": host, "kind": "dashboard_alarm", "name": f"{area}:unreadable", "declared": "readable",
                         "observed": "unreadable", "state": "warn", "area": area})
        else:
            state = _STATUS_STATE[card["state"]]
            for a in card.get("alarms") or []:
                rows.append({"host": host, "kind": "dashboard_alarm", "name": a["signal"], "declared": 0,
                             "observed": a["count"], "state": state, "href": a.get("href"), "label": a.get("label"),
                             "area": area})
    for row in rows:
        lane = owner_of(row["name"], owners or {})
        if lane:
            row["owner_lane"] = lane
    worst = max((r["state"] for r in rows), key=_WORST.index, default="ok")
    return {"schema": STATUS_SCHEMA, "app": "kura-dashboards", "host": host, "project": "kura", "at": at,
            "state": worst, "rows": rows}
