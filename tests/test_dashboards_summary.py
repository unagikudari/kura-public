"""GET /api/dashboards/summary (#94, owner 2026-12-05): each area answers {state, line, alarms}; one that is slow or
fails is that card's `unknown`, never a slow or broken index; the answer is cached 30 s."""
import asyncio
import json
import time

import pytest


@pytest.fixture()
def idx(monkeypatch):
    from api.routers import dashboards_index as d
    monkeypatch.setattr(d, "_cache", {"at": 0.0, "doc": None})
    monkeypatch.setattr(d, "SUMMARIES", {})

    async def no_viewing_gaps():
        return 0, 0
    monkeypatch.setattr(d, "_viewing_copy_alarms", no_viewing_gaps)
    from api.services import dashboard_stats

    async def no_stored_cards(db, key, default=None):
        return default, None
    monkeypatch.setattr(dashboard_stats, "read", no_stored_cards)
    return d


def _get(d):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from api.db.session import get_db
    app = FastAPI(); app.include_router(d.router)

    async def no_db():
        yield None
    app.dependency_overrides[get_db] = no_db

    async def go():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            return await c.get("/api/dashboards/summary")
    return asyncio.run(go())


def test_a_slow_or_failing_area_is_unknown_not_a_slow_index(idx, monkeypatch):
    monkeypatch.setattr(idx, "DEADLINE_S", 0.05)

    @idx.summary("fine")
    async def fine():
        return idx._card("ok", "all good")

    @idx.summary("slow")
    async def slow():
        await asyncio.sleep(1)

    @idx.summary("broken")
    async def broken():
        raise RuntimeError("no table")

    t = time.perf_counter(); r = _get(idx); took = time.perf_counter() - t
    cards = r.json()["cards"]
    assert took < 0.5
    assert cards["fine"]["state"] == "ok" and cards["fine"]["line"] == "all good"
    assert cards["slow"]["state"] == "unknown" and "50ms" in cards["slow"]["line"]
    assert cards["broken"]["state"] == "unknown" and "RuntimeError" in cards["broken"]["line"]


def test_the_answer_is_kept_30_seconds(idx):
    calls = []

    @idx.summary("x")
    async def x():
        calls.append(1); return idx._card("ok", "x")
    _get(idx); _get(idx)
    assert len(calls) == 1


def test_the_index_reads_the_cards_the_timer_kept_and_computes_only_when_they_are_old(idx, monkeypatch):
    """#432 (12-07): an open screen read the index 671 times in an hour at night. The 2-minute timer keeps the cards
    it computes for Review; the index returns those, and computes itself only before the first run or when the timer
    has stopped (older than CARDS_FRESH_S)."""
    from datetime import datetime, timedelta, timezone
    from api.services import dashboard_stats
    calls = []

    @idx.summary("x")
    async def x():
        calls.append(1); return idx._card("ok", "computed")
    kept = {"x": idx._card("warn", "from the timer")}
    at = {"now": datetime.now(timezone.utc)}

    async def stored(db, key, default=None):
        assert key == idx.CARDS_KEY
        return kept, at["now"]
    monkeypatch.setattr(dashboard_stats, "read", stored)
    r = _get(idx).json()
    assert r["cards"] == kept and calls == [] and abs(r["generated_at"] - at["now"].timestamp()) < 1
    at["now"] = datetime.now(timezone.utc) - timedelta(seconds=idx.CARDS_FRESH_S + 5)
    assert _get(idx).json()["cards"]["x"]["line"] == "computed" and calls == [1]


def test_slow_sql_says_incidents_watch_and_a_stale_record(idx, tmp_path, monkeypatch):
    from api.routers import client_timing
    f = tmp_path / "slow-query.json"
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", f)
    from api.routers import dashboards_index as d
    run = lambda: asyncio.run(d._slow_sql())
    assert run()["state"] == "unknown"                                       # not written yet: never "no slow SQL"
    f.write_text(json.dumps({"schema": "kura-slow-query/1", "at": time.time(), "incidents": [], "watch": []}))
    assert run()["state"] == "ok"
    f.write_text(json.dumps({"schema": "kura-slow-query/1", "at": time.time(),
                             "incidents": [{"queryid": 1, "background": False}, {"queryid": 2, "background": True}],
                             "watch": [{"queryid": 3}]}))
    c = run()
    assert c["state"] == "alarm" and c["alarms"][0] == {"signal": "slow_sql:incidents", "label": "200ms 超の SQL",
                                                        "count": 1, "href": "/dashboards/slow-sql"}
    f.write_text(json.dumps({"schema": "kura-slow-query/1", "at": time.time() - 7200, "incidents": [], "watch": []}))
    c = run()
    assert c["state"] == "warn" and "120 分前" in c["line"]


def test_tagger_counts_nodes_by_liveness(idx, monkeypatch):
    from api.routers import dashboards_index as d, pools

    async def nodes(db):
        return ([{"liveness": "active"}, {"liveness": "active"}, {"liveness": "stale"}, {"liveness": "dead"},
                 {"liveness": None}], [{"host": "x"}])
    monkeypatch.setattr(pools, "_dashboard_nodes", nodes)

    class S:
        async def __aenter__(self): return None
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(d, "async_session", S)
    c = asyncio.run(d._tagger())
    assert c["state"] == "alarm" and "稼働 2 / 5" in c["line"]
    got = {a["signal"]: a["count"] for a in c["alarms"]}
    assert got == {"tagger:nodes_down": 2, "tagger:nodes_stale": 1, "tagger:nodes_unexpected": 1}


def test_status_is_ok_while_images_come_in_and_warns_after_six_quiet_hours(idx, monkeypatch):
    from datetime import datetime, timedelta
    from api.routers import dashboards_index as d
    now = datetime.utcnow()

    def rows(latest, h1):
        async def fake(sql, **params):
            return [{"latest": latest, "h1": h1}]
        return fake
    monkeypatch.setattr(d, "_rows", rows(now - timedelta(minutes=3), 814))
    c = asyncio.run(d._status())
    assert c["state"] == "ok" and c["line"] == "取り込み 814 / 1 時間" and c["alarms"] == []
    monkeypatch.setattr(d, "_rows", rows(now - timedelta(hours=7), 0))
    c = asyncio.run(d._status())
    assert c["state"] == "warn" and "7 時間前" in c["line"]
    assert [a["signal"] for a in c["alarms"]] == ["status:intake_quiet"]
    monkeypatch.setattr(d, "_rows", rows(None, 0))
    assert asyncio.run(d._status())["state"] == "unknown"


def test_status_turns_red_on_a_self_made_image_without_its_record(idx, monkeypatch):
    """#298: a self-made image taken in after the backfill without the maker's generation record is an alarm."""
    from datetime import datetime, timedelta
    d = idx
    now = datetime.utcnow()

    async def rows(sql, **params):
        return [{"n": 3}] if "post_generation" in sql else [{"latest": now - timedelta(minutes=3), "h1": 10}]
    monkeypatch.setattr(d, "_rows", rows)
    c = asyncio.run(d._status())
    assert c["state"] == "alarm" and "来歴の無い自作 3" in c["line"]
    assert [a["signal"] for a in c["alarms"]] == ["status:self_made_unrecorded"] and c["alarms"][0]["count"] == 3


def test_an_extension_answers_its_own_card(idx, monkeypatch):
    """docs/notes/dashboards-unification.md (1): core asks, the extension answers — keyed ext:<name>, the web's key for
    the extension's page; one that fails is that card's unknown."""
    from api import extension_hooks

    async def good():
        return idx._card("warn", "使用承認待ち 2", [{"signal": "lora:use_waiting", "label": "使用承認待ち", "count": 2,
                                                   "href": "/lora"}])

    async def bad():
        raise RuntimeError("no queue dir")
    monkeypatch.setattr(extension_hooks, "dashboard_summaries", lambda: {"ext:lora": good, "ext:other": bad})
    cards = _get(idx).json()["cards"]
    assert cards["ext:lora"]["state"] == "warn" and cards["ext:lora"]["alarms"][0]["signal"] == "lora:use_waiting"
    assert cards["ext:other"]["state"] == "unknown"


def test_the_alarms_go_to_review_as_kura_status_rows(tmp_path, monkeypatch):
    """#94 step 4 (kawalead 2026-12-05): kura-status/1, kind dashboard_alarm, state ok | warn | error only, counts only,
    owner_lane on error rows; an area that cannot be read is warn; the file is replaced whole."""
    import asyncio
    import importlib.util
    import json
    from pathlib import Path

    from api.routers import dashboards_index as di

    cards = {
        "slow_sql": {"state": "alarm", "line": "200ms 超 5", "ms": 2,
                     "alarms": [{"signal": "slow_sql:incidents", "label": "200ms 超の SQL", "count": 5, "href": "/dashboards/slow-sql"}]},
        "ext:lora": {"state": "warn", "line": "使用承認待ち 9", "ms": 40,
                     "alarms": [{"signal": "lora:use_waiting", "label": "使用承認待ち", "count": 9, "href": "/lora"}]},
        "status": {"state": "ok", "line": "取り込み 340", "alarms": [], "ms": 20},
        "tagger": {"state": "unknown", "line": "要約が 150ms で答えない", "alarms": [], "ms": 150},
    }
    owners = {"": "catch-all-lane", "slow_sql:": "speed-lane", "slow_sql:incidents": "incident-lane"}
    doc = di.status_doc(cards, host="primary", at="2026-12-05T23:00:00+09:00", owners=owners)
    assert doc["schema"] == "kura-status/1" and doc["state"] == "error"
    by = {r["name"]: r for r in doc["rows"]}
    assert set(by) == {"slow_sql:incidents", "lora:use_waiting", "tagger:unreadable"}
    assert {r["state"] for r in doc["rows"]} <= {"ok", "warn", "error"}
    assert by["slow_sql:incidents"] == {"host": "primary", "kind": "dashboard_alarm", "name": "slow_sql:incidents",
        "declared": 0, "observed": 5, "state": "error", "href": "/dashboards/slow-sql", "label": "200ms 超の SQL",
        "area": "slow_sql", "owner_lane": "incident-lane"}                    # the longest declared prefix wins
    assert by["lora:use_waiting"]["state"] == "warn" and by["lora:use_waiting"]["owner_lane"] == "catch-all-lane"
    assert di.owner_of("slow_sql:watch", owners) == "speed-lane" and di.owner_of("x", {}) is None
    assert by["tagger:unreadable"]["state"] == "warn" and by["tagger:unreadable"]["observed"] == "unreadable"
    assert all("line" not in r for r in doc["rows"])                    # the card's line (names may appear) stays out
    assert di.status_doc({}, host="primary", at="x")["state"] == "ok"

    spec = importlib.util.spec_from_file_location(
        "refresh", Path(__file__).resolve().parents[1] / "scripts" / "dashboard_stats_refresh.py")
    refresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(refresh)

    async def fake_cards(deadline=None):
        assert deadline == refresh.STATUS_DEADLINE_S                       # not the page's 150 ms
        return cards
    monkeypatch.setattr(di, "compute_cards", fake_cards)

    async def no_owners():
        return {}
    monkeypatch.setattr(refresh, "read_owners", no_owners)
    from api.services import dashboard_stats
    kept = []

    async def keep(db, key, value):
        kept.append((key, value))
    monkeypatch.setattr(dashboard_stats, "store", keep)
    out = tmp_path / "kura" / "status" / "kura-dashboards.json"
    asyncio.run(refresh.write_dashboard_status(out))
    assert kept == [(di.CARDS_KEY, cards)]                              # the index reads these (#432)
    written = json.loads(out.read_text())
    assert written["app"] == "kura-dashboards" and len(written["rows"]) == 3
    assert not any("owner_lane" in r for r in written["rows"])          # nobody declared: no lane
    assert not list(out.parent.glob("*.tmp"))


def _backup_card(idx, monkeypatch, tmp_path, run_state, seen):
    from api.routers import dashboards_index as d
    run = tmp_path / "run.json"; seen_path = tmp_path / "seen.json"
    if run_state:
        run.write_text(json.dumps({"rows": [{"state": run_state, "phase": "failed", "detail": "pg_dump: no SELECT"}]}))
    if seen is not None:
        seen_path.write_text(json.dumps(seen))
    monkeypatch.setattr(d, "BACKUP_RUN", run); monkeypatch.setattr(d, "BACKUP_SEEN", seen_path)
    return asyncio.run(d._backup())


def _verified(days):
    from datetime import datetime, timedelta, timezone
    return {"state": "verified", "backup": {"verified_at": (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()}}


def test_the_backup_is_red_when_the_last_run_failed(idx, monkeypatch, tmp_path):
    """#273 12-06: every run since 12-01 failed and no card said so."""
    card = _backup_card(idx, monkeypatch, tmp_path, "error", _verified(2))
    assert card["state"] == "alarm" and [a["signal"] for a in card["alarms"]] == ["backup:last_run_failed"]
    assert "pg_dump" in card["alarms"][0]["detail"]


def test_the_backup_is_red_when_the_newest_verified_one_is_older_than_eight_days(idx, monkeypatch, tmp_path):
    card = _backup_card(idx, monkeypatch, tmp_path, "ok", _verified(9))
    assert card["state"] == "alarm" and [a["signal"] for a in card["alarms"]] == ["backup:verified_too_old"]


def test_the_backup_is_red_when_no_verified_backup_can_be_seen(idx, monkeypatch, tmp_path):
    """The reader said 'unavailable' for six weeks (the manifest outgrew it) and showed the 10-22 backup."""
    for seen in ({"state": "unavailable", "backup": {"verified_at": "2026-10-22T07:37:39+00:00"}}, None):
        card = _backup_card(idx, monkeypatch, tmp_path, None, seen)
        assert card["state"] == "alarm" and [a["signal"] for a in card["alarms"]] == ["backup:not_seen"]


def test_a_recent_verified_backup_and_a_good_run_are_ok(idx, monkeypatch, tmp_path):
    assert _backup_card(idx, monkeypatch, tmp_path, "ok", _verified(3))["state"] == "ok"


def test_status_turns_red_on_viewing_copy_gaps_and_fallthroughs(idx, monkeypatch):
    """#309: a shown post without its viewing copy, or the viewing route falling to the original, is an alarm."""
    from datetime import datetime, timedelta
    d = idx
    now = datetime.utcnow()

    async def rows(sql, **params):
        return [{"n": 0}] if "post_generation" in sql else [{"latest": now - timedelta(minutes=3), "h1": 10}]

    async def alarms():
        return 2404, 7
    monkeypatch.setattr(d, "_rows", rows)
    monkeypatch.setattr(d, "_viewing_copy_alarms", alarms)
    c = asyncio.run(d._status())
    assert c["state"] == "alarm" and "写しの無い post 2,404" in c["line"]
    assert {a["signal"]: a["count"] for a in c["alarms"]} == {"status:viewing_copy_gaps": 2404,
                                                               "status:viewing_fallthrough": 7}
