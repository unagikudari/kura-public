"""Kura's dashboard information on the MCP (/mcp): the dashboards' cards, the slow-query watch's last snapshot,
the task table's read side and, in the full deployment, the acquisition sources' breakdown — read-only tools (land acceptance 2026-12-10).

    kura_dashboards    each card's {state, line, alarms, ms} from api/routers/dashboards_index.compute_cards
    kura_slow_queries  incidents / watch / screen_requests / budgets_ms / at from the slow-query.json that
                       api/routers/client_timing.SLOW_QUERY_STATE points at
    kura_tasks         summarised kura_task list, filtered by state / owner / cause
    kura_task          one kura_task in detail, with its waits and its most recent events
    (full deployment only) the acquisition source/task read tools, registered alongside these

Read-only: the SQL issued here is SELECT only and slow-query.json is only read; no write tool is offered.
An answer is summarised JSON of at most 20,000 UTF-8 bytes in one call. Whatever had to be left out to fit
is said in the answer (truncated / *_omitted / returned against total), never dropped silently.

Canonical-only data (kura_task) is never made up on a replica: the answer is the structured unknown
{available: false, reason: "canonical_only", state: "unknown"}, distinguishable from an empty list
({available: true, total: 0}). A node with no slow-query.json answers the same way, with its reason.

A slow-query row's SQL text is not returned — literals (raw parameters) can be in it — only its queryid and
aggregates. Credentials and connection strings never appear; a failure names the exception type only.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field
from sqlalchemy import text

from api.db.session import async_session

MAX_BYTES = 20_000           # one call, UTF-8 bytes of the serialised answer
EVENTS_RETURNED = 10         # kura_task: the most recent events
_SECTIONS = ("incidents", "watch", "screen_requests")
TASK_COLS = ("id, area, title, owner, state, requested_by, note, cause, fixes_cause, kind, design_doc, "
             "created_at, updated_at, done_at, withdrawn_at, withdrawn_reason, withdrawn_superseded_by, "
             "withdrawn_why, withdrawn_by, priority")   # the columns of api/routers/tasks._COLS
WAIT_COLS = ("id, task_id, on_kind, on_ref, on_task, on_at, what, standing, created_at, created_by, "
             "settled_at, settled_by, settled_via")      # the columns of api/task_waits.COLS


def _json_default(o):
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=_json_default)


def _enc_len(obj) -> int:
    return len(_dumps(obj).encode("utf-8"))


def _trim(v, limit: int):
    return v[:limit] + "…" if isinstance(v, str) and len(v) > limit else v


def _iso(row: dict, *keys: str) -> dict:
    out = dict(row)
    for k in keys:
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


def _unknown(reason: str, detail: str, **extra) -> dict:
    """A structured unknown: this node cannot know, and says why — never an empty-looking answer."""
    return {"available": False, "reason": reason, "state": "unknown", "detail": detail, **extra}


def _canonical_unknown(**extra):
    """The replica's answer for canonical-only data, or None on the canonical node. The gate is the same one
    api/routers/dashboards_index's tasks card uses (api/routers/tasks.canonical_only, lazy like that card)."""
    from api.routers.tasks import canonical_only
    try:
        canonical_only()
    except Exception as exc:  # noqa: BLE001 - only the 503 gate is translated; anything else is a bug
        if getattr(exc, "status_code", None) != 503:
            raise
        return _unknown("canonical_only",
                        "kura_task は canonical にだけある。このノードは replica のため読めない。", **extra)
    return None


async def _fetch_all(query: str, **params) -> list[dict]:
    async with async_session() as db:
        rows = (await db.execute(text(query), params)).mappings().all()
        return [dict(r) for r in rows]


def _fit(doc: dict, steps) -> dict:
    """Apply shrink steps (each returns True when it changed the doc) until the answer fits MAX_BYTES."""
    for _ in range(500):
        if _enc_len(doc) <= MAX_BYTES:
            return doc
        if not any(step(doc) for step in steps):
            break
    return doc


# the calls, without the MCP decorator, so tests drive them with fakes (api/mcp_library.py's pattern)
async def dashboards() -> dict:
    """Every area's card ({state, line, alarms, ms}) from compute_cards — the aggregation GET
    /api/dashboards/summary serves. A card that cannot be read is already `unknown` with its reason there."""
    from api.routers.dashboards_index import compute_cards
    try:
        cards = await compute_cards()
    except Exception as exc:  # noqa: BLE001 - the type name only: a message can carry a connection string
        return _unknown("unreadable", f"ダッシュボード集計を読めない ({type(exc).__name__})", cards={})
    out = {}
    for key, card in (cards or {}).items():
        alarms = [{k: _trim(v, 300) for k, v in (a or {}).items()} if isinstance(a, dict) else a
                  for a in (card.get("alarms") or [])]
        out[key] = {"state": card.get("state"), "line": _trim(card.get("line"), 300),
                    "ms": card.get("ms"), "alarms": alarms}
    total_cards = len(out)
    doc: dict = {"available": True, "cards": out, "count": total_cards, "truncated": False}

    def drop_alarm(d):
        changed = False
        for c in d["cards"].values():
            if len(c["alarms"]) > 1:
                c["alarms_omitted"] = c.get("alarms_omitted", 0) + len(c["alarms"]) - 1
                del c["alarms"][1:]
                changed = True
        d["truncated"] = d["truncated"] or changed
        return changed

    def trim_lines(d):
        changed = False
        for c in d["cards"].values():
            if isinstance(c.get("line"), str) and len(c["line"]) > 120 and not c.get("line_truncated"):
                c["line"] = c["line"][:120] + "…"
                c["line_truncated"] = True
                changed = True
        d["truncated"] = d["truncated"] or changed
        return changed

    def drop_card(d):
        if not d["cards"]:
            return False
        d["cards"].pop(next(reversed(d["cards"])))
        d["count"] = len(d["cards"])
        d["cards_omitted"] = d.get("cards_omitted", 0) + 1
        d["truncated"] = True
        return True

    doc = _fit(doc, [drop_alarm, trim_lines, drop_card])
    if _enc_len(doc) > MAX_BYTES:   # unreachable in practice; the byte promise still holds
        doc = {"available": True, "cards": {}, "count": 0, "cards_total": total_cards, "truncated": True}
    return doc


def _stmt_row(r) -> dict | None:
    """One incidents/watch row without its SQL text: queryid and aggregates only (no raw parameters)."""
    if not isinstance(r, dict):
        return None
    return {"queryid": r.get("queryid"), "mean_ms": r.get("mean_ms"), "calls": r.get("calls"),
            "total_s": r.get("total_s"), "background": bool(r.get("background")),
            "callers": [_trim(c, 64) for c in (r.get("callers") or [])][:5]}


def _screen_row(r) -> dict | None:
    if not isinstance(r, dict):
        return None
    return {"at": r.get("at"), "method": r.get("method"), "route": _trim(r.get("route"), 200),
            "ms": r.get("ms"), "busy": r.get("busy"), "load1": r.get("load1")}


async def slow_queries(limit: int = 5) -> dict:
    """The slow-query watch's last snapshot (kura-slow-query/1): incidents over the 200 ms line, the
    40-200 ms watch, slow screen requests, the budgets and when it was taken. A node the watch has not
    written to (a replica) or a file it cannot read is a structured unknown, never "no slow queries"."""
    from api.routers.client_timing import SLOW_QUERY_STATE
    limit = max(0, min(int(limit), 20))
    empty = {k: [] for k in _SECTIONS}
    zeros = {k: 0 for k in _SECTIONS}
    try:
        raw = await asyncio.to_thread(SLOW_QUERY_STATE.read_text)
    except FileNotFoundError:
        return _unknown("not_written",
                        "遅い SQL の見張り (slow-query.json) がこのノードではまだ書かれていない。", **empty, counts=zeros)
    except OSError:
        return _unknown("unreadable", "slow-query.json を読めない。", **empty, counts=zeros)
    try:
        doc_in = json.loads(raw)
    except ValueError:
        return _unknown("unreadable", "slow-query.json を読めない。", **empty, counts=zeros)
    if not isinstance(doc_in, dict) or doc_in.get("schema") != "kura-slow-query/1":
        return _unknown("unknown_schema", "slow-query.json の schema が kura-slow-query/1 ではない。", **empty, counts=zeros)
    sections = {"incidents": [r for r in (_stmt_row(x) for x in doc_in.get("incidents") or []) if r],
                "watch": [r for r in (_stmt_row(x) for x in doc_in.get("watch") or []) if r],
                "screen_requests": [r for r in (_screen_row(x) for x in doc_in.get("screen_requests") or []) if r]}
    totals = {k: len(v) for k, v in sections.items()}
    budgets_in = doc_in.get("budgets_ms") if isinstance(doc_in.get("budgets_ms"), dict) else {}
    budgets = {k: budgets_in.get(k) for k in ("aim", "incident", "background")}
    at = doc_in.get("at")
    doc: dict = {"available": True, "at": at,
                 "age_s": round(time.time() - at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                 "budgets": budgets, "budgets_ms": budgets, "counts": totals,
                 **{k: v[:limit] for k, v in sections.items()},
                 "truncated": any(len(v) > limit for v in sections.values())}

    def drop_entry(d):
        lists = {k: d[k] for k in _SECTIONS if d.get(k)}
        if not lists:
            return False
        d[max(lists, key=lambda k: len(lists[k]))].pop()
        d["truncated"] = True
        return True

    doc = _fit(doc, [drop_entry])
    if _enc_len(doc) > MAX_BYTES:
        doc = {"available": True, "at": at, "budgets": budgets, "budgets_ms": budgets,
               "counts": totals, **empty, "truncated": True}
    return doc


_TASK_SUMMARY_COLS = ("id, area, title, owner, state, requested_by, cause, fixes_cause, kind, design_doc, "
                      "priority, created_at, updated_at")


async def tasks(state: str | None = None, owner: str | None = None, cause: str | None = None,
                limit: int = 20) -> dict:
    """Summarised kura_task list, filtered by state / owner / cause. `state` takes the same words as the API
    (requested/working/testing/waiting/owner_waiting/done/withdrawn or 依頼/作業中/…); owner and cause match
    exactly. Ordered by id like GET /api/tasks, so a filtered answer is that list's matching prefix."""
    unknown = _canonical_unknown(tasks=[], count=0)
    if unknown is not None:
        return unknown
    from api.routers.tasks import STATES, state_key
    try:
        want_state = state_key(state) if state else None
    except ValueError as exc:
        return {"error": "unknown_state", "detail": str(exc), "known_states": list(STATES)}
    limit = max(1, min(int(limit), 50))
    # Only the filters actually given become parameters: binding NULL for an
    # absent filter fails on the live driver (it cannot infer the type —
    # ProgrammingError, found by the 2026-12-10 live verification), so an
    # unfiltered call binds nothing but the limit.
    clauses, params = [], {}
    if want_state is not None:
        clauses.append("state = :state"); params["state"] = want_state
    if owner is not None:
        clauses.append("owner = :owner"); params["owner"] = owner
    if cause is not None:
        clauses.append("cause = :cause"); params["cause"] = cause
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        total = int((await _fetch_all(
            f"SELECT count(*) AS n FROM kura_task{where}", **params))[0]["n"])
        rows = await _fetch_all(
            f"SELECT {_TASK_SUMMARY_COLS} FROM kura_task{where} ORDER BY id LIMIT :limit",
            **params, limit=limit)
    except Exception as exc:  # noqa: BLE001 - type name only; a replica without the table lands here too
        return _unknown("unreadable", f"タスク表を読めない ({type(exc).__name__})", tasks=[], count=0)
    doc: dict = {"available": True,
                 "filters": {"state": want_state, "owner": owner, "cause": cause},
                 "tasks": [_iso(r, "created_at", "updated_at") for r in rows],
                 "count": len(rows), "total": total, "truncated": len(rows) < total}

    def drop_row(d):
        if not d["tasks"]:
            return False
        d["tasks"].pop()
        d["count"] = len(d["tasks"])
        d["truncated"] = True
        return True

    doc = _fit(doc, [drop_row])
    if _enc_len(doc) > MAX_BYTES:
        doc = {"available": True, "filters": doc["filters"], "tasks": [], "count": 0,
               "total": total, "truncated": True}
    return doc


async def task_detail(task_id: int) -> dict:
    """One kura_task in detail: the row itself (the columns GET /api/tasks/{id} returns), its waits, and its
    most recent events in time order. Three endings stay apart: found (found: true), no such id on a readable
    canonical (found: false), and not readable here at all (found: null, a structured unknown)."""
    unknown = _canonical_unknown(task_id=task_id, found=None)
    if unknown is not None:
        return unknown
    try:
        rows = await _fetch_all(f"SELECT {TASK_COLS} FROM kura_task WHERE id = :id", id=task_id)
    except Exception as exc:  # noqa: BLE001
        return _unknown("unreadable", f"タスク表を読めない ({type(exc).__name__})", task_id=task_id, found=None)
    if not rows:
        return {"available": True, "found": False, "error": "no_task", "task_id": task_id,
                "detail": "その id のタスクは canonical のタスク表に無い。"}
    task = _iso(rows[0], "created_at", "updated_at", "done_at", "withdrawn_at")
    try:   # a database before 0246 has no wait table; the task list does not break on it either
        task["waits"] = [_iso(w, "on_at", "created_at", "settled_at") for w in await _fetch_all(
            f"SELECT {WAIT_COLS} FROM kura_task_wait WHERE task_id = :id ORDER BY id", id=task_id)]
        waits_available = True
    except Exception:  # noqa: BLE001
        task["waits"], waits_available = [], False
    events_available = True
    try:
        events_total = int((await _fetch_all(
            "SELECT count(*) AS n FROM kura_task_event WHERE task_id = :id", id=task_id))[0]["n"])
        recent = await _fetch_all(
            "SELECT id, at, actor, via, kind, change FROM kura_task_event WHERE task_id = :id "
            "ORDER BY id DESC LIMIT :n", id=task_id, n=EVENTS_RETURNED)
        task["events"] = [_iso(e, "at") for e in reversed(recent)]
    except Exception:  # noqa: BLE001 - said as events_available: false below, not hidden
        task["events"], events_total, events_available = [], None, False
    doc: dict = {"available": True, "found": True, "task": task, "waits_available": waits_available,
                 "events_available": events_available, "events_total": events_total,
                 "events_returned": len(task["events"]),
                 "truncated": not events_available or events_total is None or len(task["events"]) < events_total}

    def drop_settled_wait(d):
        waits = d["task"]["waits"]
        settled = [i for i, w in enumerate(waits) if w.get("standing") != "pending"]
        if not settled:
            return False
        del waits[settled[-1]]
        d["task"]["waits_omitted"] = d["task"].get("waits_omitted", 0) + 1
        d["truncated"] = True
        return True

    def drop_oldest_event(d):
        events = d["task"]["events"]
        if not events:
            return False
        events.pop(0)
        d["events_returned"] = len(events)
        d["truncated"] = True
        return True

    def trim_note(d):
        note = d["task"].get("note")
        if not isinstance(note, str) or len(note) <= 300 or d["task"].get("note_truncated"):
            return False
        d["task"]["note"] = note[:300] + "…"
        d["task"]["note_truncated"] = True
        d["truncated"] = True
        return True

    doc = _fit(doc, [drop_settled_wait, drop_oldest_event, trim_note])
    if _enc_len(doc) > MAX_BYTES:
        doc = {"available": True, "found": True, "truncated": True,
               "task": {"id": task.get("id"), "state": task.get("state"), "title": _trim(task.get("title"), 120),
                        "owner": task.get("owner"), "area": task.get("area"), "waits": [], "events": []}}
    return doc


def _url_path(url):
    """The path only of a source URL: scheme/host/query/fragment dropped (a fragment can carry a key),
    trimmed to 300 chars. A malformed URL keeps only what precedes any ? or #."""
    if not isinstance(url, str):
        return url
    try:
        path = urlsplit(url).path
    except ValueError:
        path = url.split("#", 1)[0].split("?", 1)[0]
        if "://" in path:
            rest = path.split("://", 1)[1]
            path = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
    return path[:300]



def register(mcp) -> None:
    @mcp.tool()
    async def kura_dashboards() -> str:
        """ダッシュボード各エリアの今の状態 (state/line/alarms/ms)。読めないエリアは unknown と理由が出る。"""
        return _dumps(await dashboards())

    @mcp.tool()
    async def kura_slow_queries(limit: Annotated[int, Field(ge=1, le=20)] = 5) -> str:
        """遅い SQL の見張りの直近スナップショット: incidents (200ms 超)・watch (40〜200ms)・画面要求・予算・at。SQL 本文は出ない。無いノードでは available=false と理由。"""
        return _dumps(await slow_queries(limit))

    @mcp.tool()
    async def kura_tasks(state: str | None = None, owner: str | None = None, cause: str | None = None,
                         limit: Annotated[int, Field(ge=1, le=50)] = 20) -> str:
        """kura_task の要約一覧 (state/owner/cause で絞る)。replica では捏造せず canonical_only の unknown を返す。"""
        return _dumps(await tasks(state, owner, cause, limit))

    @mcp.tool()
    async def kura_task(task_id: int) -> str:
        """kura_task 1 件の詳細 (waits と直近の events)。無い id は found=false、replica は found=null の unknown。"""
        return _dumps(await task_detail(task_id))

