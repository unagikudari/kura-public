"""The automation panel's short-term figures are a statistic on the cadence (#152), against PostgreSQL.

The raw tagger dashboard counted them per request (92 ms on primary): the tagger's last 1 h / 24 h of
work from post_tag_audit and, per reap-authorized tag, its current count and what reap removed in
24 h. dashboard_stats.auto_activity computes them for the timer; the dashboard reads the row."""
from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from full_schema import cluster, load


def test_auto_activity_counts_the_last_day_and_the_reap_tags():
    from api.services import dashboard_stats
    with cluster() as (home, port):
        engine = create_async_engine(load(home, port), poolclass=NullPool)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def scenario():
            async with sessions.begin() as db:
                await db.execute(text("SET LOCAL session_replication_role = replica"))   # rows only, no FKs/triggers
                await db.execute(text("""INSERT INTO post_tag_audit (id, post_id, actor_type, actor_id, source, added_tags, removed_tags, created_at) VALUES
                    (1, 1, 'release', 'w', 'auto_tag', '{a,b}', '{sweat}', now() - interval '10 minutes'),
                    (2, 2, 'release', 'w', 'auto_tag', '{}', '{sweat,blush}', now() - interval '5 hours'),
                    (3, 3, 'human', 'me', 'manual', '{x}', '{sweat}', now() - interval '1 hour'),
                    (4, 4, 'release', 'w', 'auto_tag', '{c}', '{sweat}', now() - interval '3 days')"""))
                await db.execute(text("INSERT INTO tag_name (tag_name_id, tag_id, name, ord) VALUES (1, 10, 'sweat', 0), (2, 11, 'blush', 0)"))
                await db.execute(text("INSERT INTO post_tag (post_id, tag_id) VALUES (1, 10), (2, 10), (3, 10), (5, 11)"))
            async with sessions() as db:
                return await dashboard_stats.auto_activity(db, ["sweat", "unused"])

        got = asyncio.run(scenario())
        asyncio.run(engine.dispose())
    assert got["activity"] == {"c1h": 1, "a1h": 2, "r1h": 1, "c24h": 2, "a24h": 2, "r24h": 3}   # auto_tag only, within 24 h
    assert got["tags"] == {"sweat": {"cur": 3, "reaped_24h": 2}, "unused": {"cur": 0, "reaped_24h": 0}}


def test_the_screen_shows_the_stored_row_and_never_counts():
    """#432: zeros before the timer's first pass; a reap tag only once counted — never a 0 that was not measured."""
    from api.services import dashboard_stats as s
    zero = dict.fromkeys(s.ACTIVITY_KEYS, 0)
    assert s.auto_activity_shown(None, ["sweat"]) == {"activity": zero, "tags": {}}
    stored = {"activity": {**zero, "c1h": 4, "c24h": 90}, "tags": {"sweat": {"cur": 3, "reaped_24h": 2}}}
    shown = s.auto_activity_shown(stored, ["sweat", "new_tag"])
    assert shown["activity"]["c1h"] == 4 and shown["tags"] == {"sweat": {"cur": 3, "reaped_24h": 2}}
    mark = "kura:background dashboard_stat_timer"
    assert mark in s.AUTO_ACTIVITY_24H and mark in s.REAP_24H
    import inspect
    from api.routers import pools
    assert "_stats.auto_activity(" not in inspect.getsource(pools)       # the screen path never runs the aggregate


def test_the_timer_computes_it_with_the_other_statistics():
    from api.services import dashboard_stats
    assert "auto_activity" in dashboard_stats.STATS
