"""The dashboard-information tools on /mcp (land acceptance 2026-12-10): four read-only
tools — kura_dashboards (compute_cards), kura_slow_queries (slow-query.json), kura_tasks and kura_task
(kura_task). Driven with fakes like tests/test_mcp_library.py: no database is opened, every statement the
tools issue is captured and must be a SELECT, and the slow-query file must come through byte-identical.
Canonical-only data on a replica is a structured unknown, never an invented empty answer; every answer
serialises to at most 20,000 UTF-8 bytes, with any omission said in the answer."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from api import mcp_dashboard as dash
from api.routers import client_timing, dashboards_index, tasks as tasks_router

AT = datetime(2026, 12, 10, 1, 2, 3, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def nbytes(doc) -> int:
    return len(dash._dumps(doc).encode("utf-8"))


def assert_fits(doc):
    assert nbytes(doc) <= 20_000, nbytes(doc)
    json.loads(dash._dumps(doc))   # must stay valid JSON however much was trimmed


class FakeFetch:
    """Stands in for mcp_dashboard._fetch_all: canned rows by query shape, every call recorded."""

    def __init__(self, *, total=0, rows=(), row=None, waits=(), events_total=0, events_desc=(), raise_on=None,
                 grab_by_status=(), grab_dead_kinds=(), grab_total=0, grab_rows=(),
                 nf_by_domain=(), nf_by_scope=(), nf_total=0, nf_rows=()):
        self.total, self.rows, self.row = total, list(rows), row
        self.waits, self.events_total, self.events_desc = list(waits), events_total, list(events_desc)
        self.raise_on, self.calls = raise_on, []
        self.grab_by_status, self.grab_dead_kinds = list(grab_by_status), list(grab_dead_kinds)
        self.grab_total, self.grab_rows = grab_total, list(grab_rows)
        self.nf_by_domain, self.nf_by_scope = list(nf_by_domain), list(nf_by_scope)
        self.nf_total, self.nf_rows = nf_total, list(nf_rows)

    async def __call__(self, query, **params):
        self.calls.append((query, params))
        if self.raise_on and self.raise_on in query:
            raise RuntimeError(f"boom dsn password=hunter2 ({query[:20]})")
        if "GROUP BY walk_status" in query:
            return [dict(r) for r in self.grab_by_status]
        if "GROUP BY kind" in query:
            return [dict(r) for r in self.grab_dead_kinds]
        if "count(*) AS n FROM grab_source" in query:
            return [{"n": self.grab_total}]
        if "FROM grab_source" in query:
            return [dict(r) for r in self.grab_rows]
        if "GROUP BY domain" in query:
            return [dict(r) for r in self.nf_by_domain]
        if "GROUP BY scope" in query:
            return [dict(r) for r in self.nf_by_scope]
        if "count(*) AS n FROM grab_task" in query:
            return [{"n": self.nf_total}]
        if "FROM grab_task" in query:
            off, lim = params.get("offset", 0), params.get("limit")
            return [dict(r) for r in self.nf_rows[off:off + lim if lim else None]]
        if "count(*) AS n FROM kura_task_event" in query:
            return [{"n": self.events_total}]
        if "ORDER BY id DESC" in query:
            return list(self.events_desc)
        if "FROM kura_task_wait" in query:
            return [dict(w) for w in self.waits]
        if "count(*) AS n FROM kura_task" in query:
            return [{"n": self.total}]
        if "FROM kura_task WHERE id = :id" in query:
            return [dict(self.row)] if self.row else []
        if "ORDER BY id LIMIT" in query:
            return [dict(r) for r in self.rows]
        raise AssertionError(f"unexpected query: {query}")

    def assert_select_only(self):
        assert self.calls, "the fake saw no query at all"
        for q, _ in self.calls:
            assert q.lstrip().upper().startswith("SELECT"), q


_REAL_CANONICAL_ONLY = tasks_router.canonical_only


def canonical(monkeypatch):
    monkeypatch.setenv("KURA_DB_ROLE", "canonical")
    monkeypatch.setattr(tasks_router, "canonical_only", _REAL_CANONICAL_ONLY)


def replica(monkeypatch):
    def gate():
        raise HTTPException(503, "The task table is on the canonical Kura server only")
    monkeypatch.setattr(tasks_router, "canonical_only", gate)


def task_row(**over):
    row = {"id": 7, "area": "mcp", "title": "ダッシュボード情報tool", "owner": "mcp-seat",
           "state": "working", "requested_by": "lead", "note": "メモ", "cause": "slow_sql",
           "fixes_cause": None, "kind": "feature", "design_doc": "docs/notes/kura-mcp-tools.md",
           "created_at": AT, "updated_at": AT, "done_at": None, "withdrawn_at": None,
           "withdrawn_reason": None, "withdrawn_superseded_by": None, "withdrawn_why": None,
           "withdrawn_by": None, "priority": 50}
    return {**row, **over}


def summary_row(**over):
    row = task_row(**over)
    return {k: row[k] for k in ("id", "area", "title", "owner", "state", "requested_by", "cause",
                                 "fixes_cause", "kind", "design_doc", "priority", "created_at", "updated_at")}


def wait_row(wid=1, standing="pending", **over):
    row = {"id": wid, "task_id": 7, "on_kind": "task", "on_ref": "43", "on_task": 43, "on_at": None,
           "what": "land の検収", "standing": standing, "created_at": AT, "created_by": "lead",
           "settled_at": None, "settled_by": None, "settled_via": None}
    return {**row, **over}


def event_row(eid):
    return {"id": eid, "at": AT, "actor": "lead", "via": "token", "kind": "set",
            "change": {"state": "working"}}


# ── kura_dashboards ───────────────────────────────────────────────────────────────

def test_dashboards_returns_each_card_state_line_alarms_ms(monkeypatch):
    async def fake_cards(deadline=0.15):
        return {"slow_sql": {"state": "alarm", "line": "200ms 超 1・追跡 2",
                             "alarms": [{"signal": "slow_sql:incidents", "label": "200ms 超の SQL", "count": 1,
                                         "href": "/dashboards/slow-sql"},
                                        {"signal": "slow_sql:watch", "label": "40〜200ms の SQL", "count": 2,
                                         "href": "/dashboards/slow-sql"}],
                             "ms": 3.2},
                "tasks": {"state": "unknown", "line": "タスク表は canonical だけ", "alarms": [], "ms": 0.5}}
    monkeypatch.setattr(dashboards_index, "compute_cards", fake_cards)
    doc = run(dash.dashboards())
    assert doc["available"] is True and doc["count"] == 2 and doc["truncated"] is False
    assert doc["cards"] == {"slow_sql": {"state": "alarm", "line": "200ms 超 1・追跡 2", "ms": 3.2,
                                         "alarms": [{"signal": "slow_sql:incidents", "label": "200ms 超の SQL",
                                                     "count": 1, "href": "/dashboards/slow-sql"},
                                                    {"signal": "slow_sql:watch", "label": "40〜200ms の SQL",
                                                     "count": 2, "href": "/dashboards/slow-sql"}]},
                            "tasks": {"state": "unknown", "line": "タスク表は canonical だけ", "ms": 0.5, "alarms": []}}
    assert_fits(doc)


def test_dashboards_overflow_stays_valid_json_within_20kb_and_says_what_was_omitted(monkeypatch):
    async def huge_cards(deadline=0.15):
        return {f"area{i}": {"state": "warn", "line": "あ" * 250, "ms": 1.0,
                             "alarms": [{"signal": f"s{j}", "label": "あ" * 250, "count": j, "href": "/x"}
                                        for j in range(20)]}
                for i in range(30)}
    monkeypatch.setattr(dashboards_index, "compute_cards", huge_cards)
    doc = run(dash.dashboards())
    assert_fits(doc)
    assert doc["truncated"] is True
    assert doc.get("cards_omitted", 0) + sum(c.get("alarms_omitted", 0) for c in doc["cards"].values()) > 0
    assert doc["count"] == len(doc["cards"])


# ── kura_slow_queries ─────────────────────────────────────────────────────────────

def slow_doc(**over):
    doc = {"schema": "kura-slow-query/1", "at": 1_700_000_000.0, "interval_s": 600,
           "budgets_ms": {"aim": 40.0, "incident": 200.0, "background": 500.0},
           "incidents": [{"queryid": "111", "mean_ms": 250.0, "calls": 10, "total_s": 2.5, "background": False,
                          "query": "SELECT * FROM post WHERE token = 'SECRET_LITERAL'", "callers": ["kura-api"]}],
           "watch": [{"queryid": "222", "mean_ms": 80.0, "calls": 100, "total_s": 8.0, "background": False,
                       "query": "SELECT 1 WHERE pw = 'SECRET_LITERAL2'", "callers": []}],
           "screen_requests": [{"at": 1_700_000_000.0, "method": "GET", "route": "/api/post/123", "ms": 300,
                                 "busy": [1, 2], "load1": 0.5, "cookie": "SECRET_COOKIE"}],
           "notified": {"111": 1_700_000_000}}
    return {**doc, **over}


def test_slow_queries_projects_without_sql_text_and_does_not_touch_the_file(monkeypatch, tmp_path):
    state = tmp_path / "slow-query.json"
    state.write_text(json.dumps(slow_doc()), encoding="utf-8")
    before = (state.read_bytes(), state.stat().st_mtime_ns)
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", state)
    doc = run(dash.slow_queries())
    assert (state.read_bytes(), state.stat().st_mtime_ns) == before   # read-only, literally
    assert doc["available"] is True and doc["at"] == 1_700_000_000.0
    assert doc["budgets"] == doc["budgets_ms"] == {"aim": 40.0, "incident": 200.0, "background": 500.0}
    assert doc["counts"] == {"incidents": 1, "watch": 1, "screen_requests": 1}
    assert doc["incidents"] == [{"queryid": "111", "mean_ms": 250.0, "calls": 10, "total_s": 2.5,
                                  "background": False, "callers": ["kura-api"]}]
    assert set(doc["screen_requests"][0]) == {"at", "method", "route", "ms", "busy", "load1"}
    assert "notified" not in doc and "query" not in doc["incidents"][0]
    wire = dash._dumps(doc)
    assert "SECRET_LITERAL" not in wire and "SECRET_COOKIE" not in wire and "SELECT" not in wire
    assert doc["truncated"] is False
    assert_fits(doc)


def test_slow_queries_missing_unreadable_unknown_schema_are_unknown_not_empty(monkeypatch, tmp_path):
    state = tmp_path / "slow-query.json"
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", state)
    missing = run(dash.slow_queries())
    assert missing["available"] is False and missing["reason"] == "not_written" and missing["state"] == "unknown"
    assert missing["incidents"] == [] and missing["counts"] == {"incidents": 0, "watch": 0, "screen_requests": 0}
    state.write_text("{not json", encoding="utf-8")
    assert run(dash.slow_queries())["reason"] == "unreadable"
    state.write_text(json.dumps({"schema": "kura-slow-query/2", "at": 1}), encoding="utf-8")
    assert run(dash.slow_queries())["reason"] == "unknown_schema"
    # ...and an empty-but-real snapshot is available-disjoint from all three:
    state.write_text(json.dumps(slow_doc(incidents=[], watch=[], screen_requests=[])), encoding="utf-8")
    empty = run(dash.slow_queries())
    assert empty["available"] is True and empty["counts"]["incidents"] == 0 and empty["truncated"] is False


def test_slow_queries_limit_counts_totals_and_overflow_trims_explicitly(monkeypatch, tmp_path):
    state = tmp_path / "slow-query.json"
    rows = [{"queryid": "あ" * 500, "mean_ms": 250.0, "calls": 1, "total_s": 1.0, "background": False,
             "query": "SELECT SECRET_LITERAL", "callers": ["kura-api"]} for _ in range(20)]
    screens = [{"at": 1.0, "method": "GET", "route": "あ" * 200, "ms": 300, "busy": [], "load1": 0.1}
               for _ in range(20)]
    state.write_text(json.dumps(slow_doc(incidents=rows, watch=rows, screen_requests=screens)), encoding="utf-8")
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", state)
    doc = run(dash.slow_queries(limit=20))
    assert_fits(doc)
    assert doc["truncated"] is True                       # trimmed to fit, and said so
    assert doc["counts"] == {"incidents": 20, "watch": 20, "screen_requests": 20}   # totals stay honest
    assert "SECRET_LITERAL" not in dash._dumps(doc)


# ── kura_tasks / kura_task ────────────────────────────────────────────────────────

def test_tasks_filters_by_state_owner_cause_and_matches_the_api_rows(monkeypatch):
    canonical(monkeypatch)
    rows = [summary_row(), summary_row(id=8, title="別件", owner="mcp-seat")]
    fake = FakeFetch(total=2, rows=rows)
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.tasks(state="作業中", owner="mcp-seat", cause="slow_sql", limit=20))
    fake.assert_select_only()
    list_call = [c for c in fake.calls if "ORDER BY id LIMIT" in c[0]][0]
    # the same words the API takes (tasks.state_key), the same id order as GET /api/tasks
    assert list_call[1] == {"state": "working", "owner": "mcp-seat", "cause": "slow_sql", "limit": 20}
    assert doc["filters"] == {"state": "working", "owner": "mcp-seat", "cause": "slow_sql"}
    assert doc["available"] is True and doc["count"] == 2 and doc["total"] == 2 and doc["truncated"] is False
    assert doc["tasks"][0] == {**rows[0], "created_at": AT.isoformat(), "updated_at": AT.isoformat()}
    assert_fits(doc)


def test_tasks_unfiltered_binds_no_null_parameters(monkeypatch):
    """Live regression (2026-12-10): binding NULL for absent filters raised ProgrammingError on the live
    driver, so kura_tasks answered unreadable against the real canonical table. Only given filters
    become parameters; an unfiltered call binds nothing but the limit."""
    canonical(monkeypatch)
    fake = FakeFetch(total=2, rows=[summary_row(), summary_row(id=8)])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.tasks())
    assert doc["available"] is True and doc["count"] == 2
    for q, params in fake.calls:
        assert ":state" not in q and ":owner" not in q and ":cause" not in q and "WHERE" not in q
        assert set(params) <= {"limit"}
    fake.calls.clear()
    run(dash.tasks(owner="mcp-seat"))
    q, params = [c for c in fake.calls if "ORDER BY id LIMIT" in c[0]][0]
    assert "owner = :owner" in q and ":state" not in q and params == {"owner": "mcp-seat", "limit": 20}


def test_tasks_unknown_state_is_refused_before_any_query(monkeypatch):
    canonical(monkeypatch)
    fake = FakeFetch()
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.tasks(state="bogus"))
    assert doc["error"] == "unknown_state" and "working" in doc["known_states"]
    assert fake.calls == []


def test_tasks_replica_is_a_structured_unknown_not_an_empty_list(monkeypatch):
    replica(monkeypatch)
    fake = FakeFetch(total=99, rows=[summary_row()])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.tasks())
    assert doc["available"] is False and doc["reason"] == "canonical_only" and doc["state"] == "unknown"
    assert doc["tasks"] == [] and doc["count"] == 0
    assert fake.calls == []          # nothing fabricated, nothing even asked
    # the readable-but-empty canonical answer is a different shape:
    canonical(monkeypatch)
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(total=0, rows=[]))
    empty = run(dash.tasks())
    assert empty["available"] is True and empty["total"] == 0 and empty["truncated"] is False
    assert (doc["available"], doc.get("reason")) != (empty["available"], empty.get("reason"))


def test_tasks_unreadable_table_is_unknown_and_leaks_no_message(monkeypatch):
    canonical(monkeypatch)
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(raise_on="FROM kura_task"))
    doc = run(dash.tasks())
    assert doc["available"] is False and doc["reason"] == "unreadable" and doc["state"] == "unknown"
    assert "hunter2" not in dash._dumps(doc) and "RuntimeError" in dash._dumps(doc)


def test_task_detail_found_with_waits_and_recent_events(monkeypatch):
    canonical(monkeypatch)
    waits = [wait_row(1), wait_row(2, standing="satisfied", settled_at=AT, settled_by="lead")]
    desc = [event_row(i) for i in range(25, 15, -1)]          # the 10 most recent, newest first (the SQL)
    fake = FakeFetch(row=task_row(), waits=waits, events_total=25, events_desc=desc)
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.task_detail(7))
    fake.assert_select_only()
    assert doc["available"] is True and doc["found"] is True
    task = doc["task"]
    assert task["id"] == 7 and task["state"] == "working" and task["note"] == "メモ"
    assert task["created_at"] == AT.isoformat() and task["done_at"] is None
    assert [w["id"] for w in task["waits"]] == [1, 2] and task["waits"][0]["standing"] == "pending"
    assert [e["id"] for e in task["events"]] == list(range(16, 26))   # recent window, in time order
    assert doc["events_total"] == 25 and doc["events_returned"] == 10 and doc["truncated"] is True
    assert doc["waits_available"] is True and doc["events_available"] is True
    assert_fits(doc)


def test_task_detail_not_found_replica_and_unreadable_stay_apart(monkeypatch):
    canonical(monkeypatch)
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(row=None))
    missing = run(dash.task_detail(999))
    assert missing == {"available": True, "found": False, "error": "no_task", "task_id": 999,
                       "detail": "その id のタスクは canonical のタスク表に無い。"}
    replica(monkeypatch)
    fake = FakeFetch(row=task_row())
    monkeypatch.setattr(dash, "_fetch_all", fake)
    unseen = run(dash.task_detail(7))
    assert unseen["available"] is False and unseen["found"] is None and unseen["reason"] == "canonical_only"
    assert fake.calls == []
    canonical(monkeypatch)
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(raise_on="FROM kura_task WHERE"))
    unreadable = run(dash.task_detail(7))
    assert unreadable["found"] is None and unreadable["reason"] == "unreadable"
    # no-such-id (found: false) apart from both unreferencable shapes (found: null); the two nulls
    # apart by their reason: a replica says canonical_only, a broken read says unreadable
    assert len({(missing["available"], missing["found"]), (unseen["available"], unseen["found"])}) == 2
    assert unseen["reason"] != unreadable["reason"]


def test_task_detail_overflow_keeps_pending_waits_and_says_truncated(monkeypatch):
    canonical(monkeypatch)
    waits = [wait_row(1)] + [wait_row(i, standing="satisfied", what="あ" * 300) for i in range(2, 22)]
    desc = [{**event_row(i), "change": {"note": "あ" * 2000}} for i in range(25, 15, -1)]
    fake = FakeFetch(row=task_row(note="あ" * 2000), waits=waits, events_total=25, events_desc=desc)
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.task_detail(7))
    assert_fits(doc)
    assert doc["truncated"] is True and doc["found"] is True
    assert [w["id"] for w in doc["task"]["waits"] if w["standing"] == "pending"] == [1]
    assert doc["events_returned"] == len(doc["task"]["events"])


# ── read-only, and through the MCP server ─────────────────────────────────────────

def test_detail_columns_are_the_api_s_columns():
    """kura_task's detail must be the row GET /api/tasks/{id} returns: same columns, or this fails loudly."""
    from api import task_waits
    assert dash.TASK_COLS == tasks_router._COLS
    assert dash.WAIT_COLS == task_waits.COLS


def test_the_module_issues_no_writes():
    src = Path(dash.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\b(INSERT\s+INTO|DELETE\s+FROM|DROP\s+(TABLE|INDEX)|UPDATE\s+\w+\s+SET)\b",
                         src, re.IGNORECASE)


def test_every_tool_runs_through_the_mcp_server(monkeypatch, tmp_path):
    from mcp.server.fastmcp import FastMCP
    canonical(monkeypatch)
    async def fake_cards(deadline=0.15):
        return {"slow_sql": {"state": "ok", "line": "200ms 超 0", "alarms": [], "ms": 1.0}}
    monkeypatch.setattr(dashboards_index, "compute_cards", fake_cards)
    state = tmp_path / "slow-query.json"
    state.write_text(json.dumps(slow_doc()), encoding="utf-8")
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", state)
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(
        total=1, rows=[summary_row()], row=task_row(), waits=[wait_row()], events_total=1,
        events_desc=[event_row(1)]))
    m = FastMCP("t")
    dash.register(m)

    async def go():
        assert {t.name for t in await m.list_tools()} == {"kura_dashboards", "kura_slow_queries",
                                                          "kura_tasks", "kura_task", "kura_grab_sources",
                                                          "kura_grab_needs_fix"}
        calls = {"kura_dashboards": {}, "kura_slow_queries": {}, "kura_tasks": {"state": "作業中"},
                 "kura_task": {"task_id": 7}, "kura_grab_sources": {"status": "dead"},
                 "kura_grab_needs_fix": {}}
        for name, args in calls.items():
            out = await m.call_tool(name, args)
            text = out[0][0].text if isinstance(out, tuple) else out[0].text
            assert "Error executing" not in text and not text.startswith("Error"), (name, text)
            assert len(text.encode("utf-8")) <= 20_000, name
            json.loads(text)
        # regression (lead ruling: option b): a negative offset must reach the function's clamp
        # through the MCP schema layer, not die as a validation error there
        out = await m.call_tool("kura_grab_needs_fix", {"offset": -1})
        text = out[0][0].text if isinstance(out, tuple) else out[0].text
        assert "Error executing" not in text and not text.startswith("Error"), text
        assert json.loads(text)["filters"]["offset"] == 0
    run(go())


# ── kura_grab_sources (lead ruling 2026-12-10: canonical status keys only, labels beside them,
#    url is the path only, kind is not enum-validated) ─────────────────────────────────────────────

def grab_row(**over):
    row = {"id": 501, "pool_id": 42,
           "url": "https://example.com/users/123/posts?token=SECRET&x=1#keyfragment",
           "method": "generic-fetch", "walk_status": "dead", "attempts": 3, "max_attempts": 3,
           "last_error": "boom " * 60, "last_walked_at": AT, "claimed_by": None, "lease_held_until": None,
           "kind": "creator", "patrol_enabled": True, "next_patrol_at": None,
           "closed_at": None, "closed_reason": None}
    return {**row, **over}


def test_grab_sources_dead_breakdown_labels_and_url_path(monkeypatch):
    by_status = [{"walk_status": "dead", "n": 27}, {"walk_status": "walked", "n": 6711},
                 {"walk_status": "pending", "n": 1}]
    dead_kinds = [{"kind": "creator", "n": 15}, {"kind": "search", "n": 12}]
    fake = FakeFetch(grab_by_status=by_status, grab_dead_kinds=dead_kinds, grab_total=27,
                     grab_rows=[grab_row(), grab_row(id=502, kind="search")])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.grab_sources(status="dead"))
    fake.assert_select_only()
    list_call = [c for c in fake.calls if "ORDER BY id" in c[0]][0]
    assert list_call[1] == {"status": "dead", "limit": 20}
    assert "closed_at IS NULL" in list_call[0]
    assert doc["available"] is True and doc["filters"] == {"status": "dead", "kind": None,
                                                           "pool_id": None, "open_only": True}
    assert doc["breakdown"]["open_by_status"] == {"dead": {"count": 27, "label": "停止"},
                                                  "walked": {"count": 6711, "label": "巡回済み"},
                                                  "pending": {"count": 1, "label": "待機中"}}
    assert doc["breakdown"]["dead_by_kind"] == {"creator": 15, "search": 12}
    assert doc["total"] == 27 and doc["count"] == 2 and doc["truncated"] is True
    row = doc["sources"][0]
    assert row["url"] == "/users/123/posts" and row["status_label"] == "停止"
    assert row["last_walked_at"] == AT.isoformat() and len(row["last_error"]) <= 201
    wire = dash._dumps(doc)
    assert "SECRET" not in wire and "keyfragment" not in wire and "example.com" not in wire
    assert_fits(doc)
    # the invariant: unfiltered open total equals the breakdown sum
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(grab_by_status=by_status, grab_dead_kinds=dead_kinds,
                                                      grab_total=6739, grab_rows=[grab_row()]))
    doc = run(dash.grab_sources())
    assert doc["total"] == sum(v["count"] for v in doc["breakdown"]["open_by_status"].values()) == 6739


def test_grab_sources_status_is_canonical_only_and_kind_is_not_validated(monkeypatch):
    fake = FakeFetch(grab_total=0, grab_rows=[])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    for bad in ("停止", "bogus"):
        doc = run(dash.grab_sources(status=bad))
        assert doc["error"] == "unknown_status" and doc["known_statuses"] == ["pending", "walked", "dead"]
    assert fake.calls == []   # refused before any query, Japanese aliases included
    doc = run(dash.grab_sources(kind="nosuchkind"))
    assert doc["available"] is True and doc["total"] == 0 and doc["sources"] == []
    assert doc["breakdown"]["dead_by_kind"] == {}   # only kinds that exist are listed


def test_grab_sources_unreadable_and_overflow(monkeypatch):
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(raise_on="FROM grab_source"))
    doc = run(dash.grab_sources())
    assert doc["available"] is False and doc["reason"] == "unreadable" and doc["sources"] == []
    assert "hunter2" not in dash._dumps(doc)
    rows = [grab_row(id=600 + i, url="https://example.com/" + "あ" * 300) for i in range(50)]
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(grab_total=50, grab_rows=rows))
    doc = run(dash.grab_sources(limit=50))
    assert_fits(doc)
    assert doc["truncated"] is True and doc["count"] == len(doc["sources"]) and doc["total"] == 50


# ── kura_grab_needs_fix (lead ruling 2026-12-10+ : the 要確認の取得 card's definition — status='needs_fix'
#    AND closed_at IS NULL — by domain / by scope; scope is not enum-validated; url is the path only) ──

def nf_row(**over):
    row = {"id": "9b1d3a2e-0000-4000-8000-000000000001", "domain": "example-a.com", "scope": "creator",
           "source_url": "https://www.example-a.com/posts/123?token=SECRET#keyfragment",
           "error_message": "boom " * 60, "attempts": 3, "updated_at": AT}
    return {**row, **over}


NF_BY_DOMAIN = [{"domain": "example-a.com", "n": 50}, {"domain": "example-b.net", "n": 38}]
NF_BY_SCOPE = [{"scope": "creator", "n": 40}, {"scope": "post", "n": 48}]


def test_grab_needs_fix_breakdown_card_definition_and_row_shape(monkeypatch):
    fake = FakeFetch(nf_by_domain=NF_BY_DOMAIN, nf_by_scope=NF_BY_SCOPE, nf_total=88,
                     nf_rows=[nf_row(), nf_row(id="9b1d3a2e-0000-4000-8000-000000000002",
                                                 domain="example-b.net", scope="post")])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.grab_needs_fix())
    fake.assert_select_only()
    list_call = [c for c in fake.calls if "ORDER BY id" in c[0]][0]
    assert list_call[1] == {"limit": 20, "offset": 0}   # only the given filters are bound
    assert "status = 'needs_fix'" in list_call[0] and "closed_at IS NULL" in list_call[0]
    assert doc["available"] is True and doc["filters"] == {"scope": None, "domain": None, "offset": 0}
    assert doc["breakdown"] == {"total": 88, "by_domain": {"example-a.com": 50, "example-b.net": 38},
                                "by_scope": {"creator": 40, "post": 48}}
    assert doc["total"] == 88 and doc["count"] == 2 and doc["truncated"] is True
    row = doc["tasks"][0]
    assert row["source_url"] == "/posts/123" and row["status"] == "needs_fix" and row["status_label"] == "要確認"
    assert row["updated_at"] == AT.isoformat() and len(row["error_message"]) <= 201 and row["attempts"] == 3
    wire = dash._dumps(doc)
    assert "SECRET" not in wire and "keyfragment" not in wire and "example-a.com/posts" not in wire.replace("example-a.com", "")
    assert_fits(doc)
    # the invariant: the unfiltered total equals both breakdown sums (the card's 88)
    assert doc["breakdown"]["total"] == sum(doc["breakdown"]["by_domain"].values()) \
        == sum(doc["breakdown"]["by_scope"].values()) == 88


def test_grab_needs_fix_filters_are_bound_only_when_given_and_not_validated(monkeypatch):
    fake = FakeFetch(nf_by_domain=NF_BY_DOMAIN, nf_by_scope=NF_BY_SCOPE, nf_total=0, nf_rows=[])
    monkeypatch.setattr(dash, "_fetch_all", fake)
    doc = run(dash.grab_needs_fix(scope="nosuchscope"))
    assert doc["available"] is True and doc["total"] == 0 and doc["tasks"] == []
    assert doc["breakdown"]["by_scope"] == {"creator": 40, "post": 48}   # only scopes that exist
    list_call = [c for c in fake.calls if "ORDER BY id" in c[0]][0]
    assert list_call[1] == {"scope": "nosuchscope", "limit": 20, "offset": 0}
    fake2 = FakeFetch(nf_by_domain=NF_BY_DOMAIN, nf_by_scope=NF_BY_SCOPE, nf_total=50, nf_rows=[nf_row()])
    monkeypatch.setattr(dash, "_fetch_all", fake2)
    doc = run(dash.grab_needs_fix(domain="example-a.com"))
    list_call = [c for c in fake2.calls if "ORDER BY id" in c[0]][0]
    assert list_call[1] == {"domain": "example-a.com", "limit": 20, "offset": 0}
    assert doc["filters"] == {"scope": None, "domain": "example-a.com", "offset": 0} and doc["total"] == 50


def test_grab_needs_fix_unreadable_and_overflow(monkeypatch):
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(raise_on="FROM grab_task"))
    doc = run(dash.grab_needs_fix())
    assert doc["available"] is False and doc["reason"] == "unreadable" and doc["tasks"] == []
    assert "hunter2" not in dash._dumps(doc)
    rows = [nf_row(id=f"9b1d3a2e-0000-4000-8000-{i:012d}",
                   source_url="https://example.com/" + "あ" * 300) for i in range(50)]
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(
        nf_by_domain=[{"domain": "example.com", "n": 50}], nf_total=50, nf_rows=rows))
    doc = run(dash.grab_needs_fix(limit=50))
    assert_fits(doc)
    assert doc["truncated"] is True and doc["count"] == len(doc["tasks"]) and doc["total"] == 50


def test_grab_needs_fix_offset_pages_through_all_rows_once(monkeypatch):
    rows = [nf_row(id=f"9b1d3a2e-0000-4000-8000-{i:012d}") for i in range(5)]
    fake = FakeFetch(nf_by_domain=[{"domain": "example-a.com", "n": 5}],
                     nf_by_scope=[{"scope": "creator", "n": 5}], nf_total=5, nf_rows=rows)
    monkeypatch.setattr(dash, "_fetch_all", fake)
    seen, breakdowns = [], []
    for off in (0, 2, 4):
        doc = run(dash.grab_needs_fix(limit=2, offset=off))
        assert doc["filters"]["offset"] == off and doc["total"] == 5
        breakdowns.append(doc["breakdown"])
        seen += [r["id"] for r in doc["tasks"]]
        assert_fits(doc)
    assert seen == [r["id"] for r in rows] and len(set(seen)) == 5   # every row once, in id order
    assert all(b == breakdowns[0] for b in breakdowns)              # the breakdown does not move
    list_call = [c for c in fake.calls if "ORDER BY id" in c[0]][-1]
    assert list_call[1] == {"limit": 2, "offset": 4} and "OFFSET :offset" in list_call[0]
    doc = run(dash.grab_needs_fix(limit=2, offset=99))   # past the end: an empty page, same breakdown
    assert doc["available"] is True and doc["tasks"] == [] and doc["total"] == 5
    doc = run(dash.grab_needs_fix(limit=2, offset=-3))   # a negative offset clamps to the first page
    assert doc["filters"]["offset"] == 0 and len(doc["tasks"]) == 2
