"""Archived censored twins (owner 2026-11-29): kept, not listed, behind one switch.

The archive is an input of the listing row (post_listing.archived, 0223), kept by triggers
the way 0218 keeps hidden_only / hidden_by_tag; nothing recomputes it per request."""
import importlib
import sys
from pathlib import Path

from sqlalchemy import text

from api.read_models.post_listing import ARCHIVE_SCHEMA, VISIBILITY_SCHEMA, totals
from api.routers import posts as P
from full_schema import cluster, load
from test_collector_next import run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
censor_twins = importlib.import_module("censor_twins")
migration = importlib.import_module("api.alembic.versions.0229_post_archive")
visibility = importlib.import_module("api.alembic.versions.0215_pool_visibility")


def test_only_identical_except_censoring_on_the_tagged_side_is_verified():
    ok = dict(verdict="identical_except_censoring", censored_side="censored")
    assert censor_twins.verified(ok)
    assert not censor_twins.verified(dict(ok, censored_side="uncensored"))
    assert not censor_twins.verified(dict(ok, verdict="situation_variant"))
    assert not censor_twins.verified({})


def test_a_verdict_outside_the_batch_is_refused():
    cands = [dict(censored_post_id=1, uncensored_post_id=2)]
    assert censor_twins.judge(cands, [dict(censored_post_id=1, uncensored_post_id=2)])
    try:
        censor_twins.judge(cands, [dict(censored_post_id=1, uncensored_post_id=3)])
    except SystemExit:
        return
    raise AssertionError("a verdict for an unknown pair must be refused")


def test_findings_file_counts_only_its_archive_list():
    findings = {"judged": 5, "review_not_archived": [{"censored_id": 9, "uncensored_id": 8}],
                "archive": [{"censored_id": 1, "uncensored_id": 2, "reason": "mosaic"},
                            {"censored_id": 1, "uncensored_id": 3}]}
    pairs = censor_twins.findings_pairs(findings)
    assert sorted(pairs) == [(1, 2), (1, 3)]
    assert all(censor_twins.verified(v) for v in pairs.values())
    for bad in ({}, {"archive": [{"censored_id": 1, "uncensored_id": 1}]}):
        try:
            censor_twins.findings_pairs(bad)
        except SystemExit:
            continue
        raise AssertionError(bad)


def test_replica_gets_the_tables_and_the_listing_column_but_no_triggers():
    ddl = migration.REPLICA_DDL
    assert "post_archive" in ddl and "kura_switch" in ddl and "post_listing" in ddl and "archived" in ddl
    assert "TRIGGER" not in ddl and "INDEX ix_post_listing" not in ddl


def test_archive_and_switch_set_the_listing_row():
    async def scenario(sessions):
        async with sessions.begin() as db:
            raw = (await (await db.connection()).get_raw_connection()).driver_connection
            await raw.execute(visibility.REPLICA_DDL)
            for sql in (VISIBILITY_SCHEMA.read_text(), migration.TABLES, ARCHIVE_SCHEMA.read_text()):
                await raw.execute(sql.replace("-- statement-break", ""))
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,4) i"""))

        async def archived(db):
            return set((await db.execute(text("SELECT post_id FROM post_listing WHERE archived"))).scalars())

        async def grid(db):
            base, _ = await P._listing_set(db, "", False)
            return set((await db.execute(base.with_only_columns(P.Post.post_id))).scalars())

        async with sessions.begin() as db:
            await db.execute(text("""INSERT INTO kura_switch(name,enabled,updated_by)
                VALUES('archive_censored_twins',true,'test')"""))
            await db.execute(text("""INSERT INTO post_archive(post_id,archived_as,twin_post_id,decided_by,always)
                VALUES(1,'censored_twin',2,'test',false),(3,'censored_twin',4,'owner',true)"""))
        async with sessions() as db:
            assert await archived(db) == {1, 3}
            assert await grid(db) == {2, 4}
            assert await totals(db) == (2, 20)

        async with sessions.begin() as db:
            await db.execute(text("UPDATE kura_switch SET enabled=false"))
        async with sessions() as db:
            assert await archived(db) == {3}, "off: only the owner's own decision stays archived"
            assert await grid(db) == {1, 2, 4}
            assert await totals(db) == (3, 30)

        async with sessions.begin() as db:
            await db.execute(text("UPDATE kura_switch SET enabled=true"))
            await db.execute(text("DELETE FROM post_archive WHERE post_id=3"))
        async with sessions() as db:
            assert await archived(db) == {1}

        async with sessions.begin() as db:      # a post entering the listing starts from its archive row
            await db.execute(text("UPDATE post SET status='pending' WHERE id=1"))
            await db.execute(text("UPDATE post SET status='ok' WHERE id=1"))
        async with sessions() as db:
            assert await archived(db) == {1}

    with cluster() as (home, port):
        run(load(home, port), scenario)
