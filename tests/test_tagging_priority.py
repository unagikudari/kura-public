"""tagging_priority (0234, #191, docs/notes/tagging-priority-design.md): the declaration table is the source of truth;
post_tagging_work.priority is derived and only the refresh may write it; the claim takes declared posts first.
Runs every migration to head on a disposable PostgreSQL 18 cluster (tests/full_schema.py) — 0234 applied the way the
owner's upgrade applies it (superuser connection, as_owner to kura_reconciler)."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import pytest

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]
migration = importlib.import_module("api.alembic.versions.0234_tagging_priority")


def test_the_docstring_names_the_declarations_as_the_source_of_truth():
    doc = migration.__doc__
    assert "source of truth" in doc and "derived" in doc and "Written only by" in doc


def test_the_replica_gets_only_the_column():
    ddl = migration.REPLICA_DDL
    assert "ADD COLUMN IF NOT EXISTS priority" in ddl and "tagging_priority (" not in ddl and "TRIGGER" not in ddl


def test_the_table_is_canonical_only():
    # read as text: replication/ is not in the public artifact, and this test is (test_public_core_stands_without_site_adapters)
    policy = (REPO / "replication/publication_policy.py").read_text()
    canonical_only = policy.split("CANONICAL_ONLY_TABLES: frozenset[str] = frozenset(", 1)[1].split(")", 1)[0]
    assert "'tagging_priority'" in canonical_only
    assert "'tagging_priority'" in (REPO / "replication/kura_topology.sql").read_text()


def test_declared_posts_are_claimed_first_and_only_the_refresh_writes_priority():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            cat = (await db.execute(text("SELECT min(id) FROM tag_category"))).scalar()
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,6) i"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,:c,now(),1),(902,:c,now(),1)"), {"c": cat})
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (9901,901,'pipitua',0),(9902,902,'other',0)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (4,901),(5,901),(2,902)"))
            # a new post gets its work row from a trigger; make sure all six are pending and free
            await db.execute(text("INSERT INTO post_tagging_work(post_id,status) SELECT i,'pending' FROM generate_series(1,6) i "
                                  "ON CONFLICT (post_id) DO NOTHING"))
            await db.execute(text("UPDATE post_tagging_work SET status='pending', lease_until=NULL WHERE post_id BETWEEN 1 AND 6"))

        async def as_kura(sql, **params):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))   # reverts at commit
                return (await db.execute(text(sql), params)).all()

        # a declaration: pipitua first, until tomorrow
        rows = await as_kura("SELECT tagger_governed_set_tagging_priority("
                             "CAST(:s AS jsonb), 10, 'scat_in_mouth model stock (test)', 'owner', now() + interval '1 day')",
                             s='{"tag": ["pipitua"]}')
        pid = rows[0][0]
        async with engine.connect() as db:
            got = dict((await db.execute(text("SELECT post_id, priority FROM post_tagging_work"))).all())
        assert got == {1: 0, 2: 0, 3: 0, 4: 10, 5: 10, 6: 0}

        claimed = [r[0] for r in await as_kura("SELECT id FROM tagger_governed_claim_auto_tag(2, 600)")]
        assert sorted(claimed) == [4, 5]                       # before the lower ids 1-3

        # nobody else writes the derived column — not even a superuser, not on insert
        for sql in ("UPDATE post_tagging_work SET priority = 3 WHERE post_id = 1",
                    "INSERT INTO post_tagging_work(post_id,status,priority) VALUES (6000,'pending',5)"):
            with pytest.raises(Exception, match="derived from tagging_priority"):
                async with engine.begin() as db:
                    await db.execute(text(sql))

        # withdrawal puts the order back; the declaration stays (with its mark)
        await as_kura("SELECT tagger_governed_withdraw_tagging_priority(:i, 'done early (test)')", i=pid)
        async with engine.connect() as db:
            assert (await db.execute(text("SELECT count(*) FROM post_tagging_work WHERE priority <> 0"))).scalar() == 0
            assert (await db.execute(text("SELECT withdrawn_reason FROM tagging_priority WHERE id = :i"), {"i": pid})).scalar()

        # an expired declaration stops counting at the next refresh, on its own
        await as_kura("SELECT tagger_governed_set_tagging_priority(CAST(:s AS jsonb), 5, 'expiry (test)', 'owner', now() + interval '1 day')",
                      s='{"post_ids": [6]}')
        async with engine.begin() as db:
            await db.execute(text("UPDATE tagging_priority SET expires_at = decided_at + interval '1 microsecond' WHERE reason = 'expiry (test)'"))
        await as_kura("SELECT tagger_governed_refresh_tagging_priority()")
        async with engine.connect() as db:
            assert (await db.execute(text("SELECT priority FROM post_tagging_work WHERE post_id = 6"))).scalar() == 0
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
