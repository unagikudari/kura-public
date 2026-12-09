"""Paint timings from the viewer's browser become one journal line each, with only the
declared fields, bounded; an unknown kind is refused. Screens are also kept as a sample in
client_timing (0295) and read back per screen as p50/p95."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace


class _NoDb:
    """Stands in where nothing may be stored: any statement fails the test."""
    async def execute(self, *a, **k):
        raise AssertionError('stored without a screen')
    async def commit(self): pass
    async def rollback(self): pass


def _client(db=None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.auth import get_current_user
    from api.routers.client_timing import router
    from fastapi.responses import JSONResponse
    from api.errors import KuraError
    app = FastAPI()
    app.add_exception_handler(KuraError, lambda request, e: JSONResponse(e.body(), status_code=e.status))
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(name="person")
    from api.db.session import get_db
    app.dependency_overrides[get_db] = lambda: db or _NoDb()
    return TestClient(app)


def test_a_timing_is_one_bounded_journal_line(caplog):
    caplog.set_level(logging.WARNING, logger="kura.client_timing")
    r = _client().post("/api/client-timing", json={
        "kind": "back", "filled_ms": 1234.56, "first_frame_ms": 16, "visible": 40, "unfilled": 0,
        "path": "/?q=" + "x" * 1000, "nav_type": "back_forward", "entry": "8446", "proto": "h2+h3", "doc_proto": "h2", "fetched": 3, "held": 2, "pending": 0, "partial": True, "extra": "dropped", "dom_nodes": True,
        "longtask_ms": -5})
    assert r.status_code == 204
    [record] = [r for r in caplog.records if r.name == "kura.client_timing"]
    line = json.loads(record.getMessage().removeprefix("client-timing "))
    assert line["kind"] == "back" and line["user"] == "person" and line["filled_ms"] == 1234.6
    assert line["entry"] == "8446" and line["proto"] == "h2+h3" and line["doc_proto"] == "h2" and line["fetched"] == 3
    assert line["held"] == 2 and line["pending"] == 0 and line["partial"] is True
    assert len(line["path"]) == 300 and "extra" not in line and "dom_nodes" not in line and "longtask_ms" not in line


def test_an_unknown_kind_is_refused():
    assert _client().post("/api/client-timing", json={"kind": "anything"}).status_code == 422


def test_a_large_body_and_a_flood_are_refused(monkeypatch):
    import api.routers.client_timing as C
    monkeypatch.setattr(C, "_recent", __import__("collections").defaultdict(__import__("collections").deque))
    client = _client()
    assert client.post("/api/client-timing", json={"kind": "back", "path": "x" * 5000}).status_code == 413
    codes = [client.post("/api/client-timing", json={"kind": "scroll"}).status_code for _ in range(C.PER_MINUTE + 3)]
    assert codes.count(204) == C.PER_MINUTE and set(codes[C.PER_MINUTE:]) == {429}


def test_a_chunked_body_is_bounded_by_what_arrives(monkeypatch):
    import api.routers.client_timing as C
    monkeypatch.setattr(C, "_recent", __import__("collections").defaultdict(__import__("collections").deque))
    big = ('{"kind":"back","path":"' + "x" * 5000 + '"}').encode()
    def chunks():
        for i in range(0, len(big), 1000):
            yield big[i:i + 1000]
    r = _client().post("/api/client-timing", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert _client().post("/api/client-timing", content=b"[1]").status_code == 422


class _Recorder:
    def __init__(self, fail=False, table=True):
        self.rows, self.fail, self.table, self.lookups = [], fail, table, 0
    async def execute(self, statement, params=None):
        if self.fail:
            raise RuntimeError("no table")
        if "to_regclass" in str(statement):
            self.lookups += 1
            return SimpleNamespace(scalar=lambda: self.table)
        if "INSERT" in str(statement):
            self.rows.append(params)
    async def commit(self): pass
    async def rollback(self): pass


def test_screens_are_sampled_into_the_table_and_scrolls_are_not(monkeypatch):
    import api.routers.client_timing as C
    monkeypatch.setattr(C, "_table", {"exists": None, "at": 0.0})
    monkeypatch.setattr(C, "_recent", __import__("collections").defaultdict(__import__("collections").deque))
    monkeypatch.setattr(C, "_sampled", {})
    monkeypatch.setattr(C.random, "randrange", lambda n: 1)   # no prune in this test
    clock = [1000.0]
    monkeypatch.setattr(C.time, "monotonic", lambda: clock[0])
    db = _Recorder(); client = _client(db)
    screen = {"kind": "navigate", "screen": "/post/[id]", "filled_ms": 420.0, "api_ms": 61.25, "api_count": 3}
    assert client.post("/api/client-timing", json=screen).status_code == 204
    assert client.post("/api/client-timing", json=screen).status_code == 204          # within 10 s: journal only
    assert client.post("/api/client-timing", json={**screen, "screen": "/"}).status_code == 204   # another screen
    assert client.post("/api/client-timing", json={"kind": "scroll", "screen": "/", "filled_ms": 900}).status_code == 204
    clock[0] += C.SAMPLE_S
    assert client.post("/api/client-timing", json=screen).status_code == 204
    assert [(r["screen"], r["kind"], r["api_ms"], r["api_count"], r["media_ms"]) for r in db.rows] == [
        ("/post/[id]", "navigate", 61.2, 3, 420.0), ("/", "navigate", 61.2, 3, 420.0), ("/post/[id]", "navigate", 61.2, 3, 420.0)]


def test_without_the_table_no_insert_is_tried_and_it_is_looked_up_again_later(monkeypatch):
    # 12-07: with the table absent every sample was a failed INSERT in the server's log
    import api.routers.client_timing as C
    monkeypatch.setattr(C, "_recent", __import__("collections").defaultdict(__import__("collections").deque))
    monkeypatch.setattr(C, "_sampled", {})
    monkeypatch.setattr(C, "_table", {"exists": None, "at": 0.0})
    clock = [1000.0]
    monkeypatch.setattr(C.time, "monotonic", lambda: clock[0])
    db = _Recorder(table=False); client = _client(db)
    for screen in ("/", "/tags", "/pools"):
        assert client.post("/api/client-timing", json={"kind": "load", "screen": screen, "filled_ms": 5}).status_code == 204
    assert db.rows == [] and db.lookups == 1
    clock[0] += C.TABLE_RECHECK_S
    db.table = True
    assert client.post("/api/client-timing", json={"kind": "load", "screen": "/post/[id]", "filled_ms": 5}).status_code == 204
    assert db.lookups == 2 and [r["screen"] for r in db.rows] == ["/post/[id]"]


def test_a_store_that_fails_still_answers_and_the_view_says_unavailable(monkeypatch):
    import api.routers.client_timing as C
    monkeypatch.setattr(C, "_table", {"exists": None, "at": 0.0})
    monkeypatch.setattr(C, "_sampled", {})
    client = _client(_Recorder(fail=True))
    assert client.post("/api/client-timing", json={"kind": "load", "screen": "/", "filled_ms": 5}).status_code == 204
    body = client.get("/api/client-timing/screens").json()
    assert body["available"] is False and body["screens"] == [] and body["target_ms"] == 40 and body["issue_ms"] == 200



def test_the_review_screen_reports_its_recoveries(caplog):
    """A refused answer, a resend and a retried read are journal lines (kind review), never kept as screen samples."""
    caplog.set_level(logging.WARNING, logger="kura.client_timing")
    r = _client().post("/api/client-timing", json={"kind": "review", "event": "answer_conflict", "status": 409,
                                                   "reason": "human_review_context_stale", "attempt": 1, "ms": 812.3,
                                                   "path": "/tagger-review/" + "a" * 64})
    assert r.status_code == 204
    [record] = [r for r in caplog.records if r.name == "kura.client_timing"]
    line = json.loads(record.getMessage().removeprefix("client-timing "))
    assert line["kind"] == "review" and line["event"] == "answer_conflict" and line["status"] == 409
    assert line["reason"] == "human_review_context_stale" and line["attempt"] == 1 and line["ms"] == 812.3


def test_slow_queries_are_read_from_the_watch_and_a_missing_file_is_said(tmp_path, monkeypatch):
    import api.routers.client_timing as C
    path = tmp_path / "slow-query.json"
    monkeypatch.setattr(C, "SLOW_QUERY_STATE", path)
    client = _client()
    assert client.get("/api/client-timing/slow-queries").json() == {"available": False, "reason": "not_written"}
    path.write_text("not json")
    assert client.get("/api/client-timing/slow-queries").json()["reason"] == "unreadable"
    path.write_text(json.dumps({"schema": "other/1"}))
    assert client.get("/api/client-timing/slow-queries").json()["reason"] == "unknown_schema"
    import time
    doc = {"schema": "kura-slow-query/1", "at": time.time() - 30, "interval_s": 600,
           "budgets_ms": {"aim": 40, "incident": 200, "background": 3000},
           "incidents": [{"queryid": 1, "mean_ms": 209.0, "calls": 170, "total_s": 35.5, "query": "SELECT post_id …", "background": False}],
           "watch": [], "notified": {"1": "2026-12-04T15:00:00Z"}}
    path.write_text(json.dumps(doc))
    got = client.get("/api/client-timing/slow-queries").json()
    assert got["available"] and got["incidents"][0]["mean_ms"] == 209.0 and 29 <= got["age_s"] <= 32
