"""#584 (the lead 12-07): a post whose source declares it AI-generated gets ai-generated automatically, with origin
source_declaration (not a human's tag, not a tagger positive); the tag goes when the declaration changes, only our
own row; a person's removal (pin absent) wins; one audit row per change; the sync route catches up idempotently."""
from __future__ import annotations

import asyncio
import importlib

import pytest

from full_schema import cluster, load

migration = importlib.import_module("api.alembic.versions.0296_post_tag_origin_source_declaration")

# Stage 3c: register a neutral declaration site (same value shapes) instead of
# naming a real source; DB mechanics under test are site-agnostic.
SITE = "artsite"


@pytest.fixture
def declared_site():
    from api import site_rules
    site_rules.register_source_declaration(
        SITE, values={"ai_generated": {"0": "unstated", "1": "not_ai", "2": "ai"}},
        source_pattern=r"(artsite\.example|img\.example)",
        work_ref_pattern=r"artworks/([0-9]{4,12})|illust_id=([0-9]{4,12})|/([0-9]{4,12})_(?:p[0-9]+|ugoira|master)")
    yield
    site_rules._DECLARATIONS.pop(SITE, None)


def test_the_migration_widens_both_checks_and_the_replica_takes_the_audit_one_first():
    assert "'source_declaration'" in migration.UPGRADE[1] and "NOT VALID" in migration.UPGRADE[1]
    assert migration.REPLICA_DDL == migration.AUDIT_ALTER and "source_declaration:%" in migration.AUDIT_CHECK
    assert migration.OLD_CODE_COMPATIBLE is True


def test_the_tag_follows_the_declaration(declared_site):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from api.routers import source_declarations as sd

    def reading(raw, work="111111"):
        return sd.Reading(site=SITE, work_ref=work, key="ai_generated", raw=raw, read_from="ingest")

    async def tags(db, post):
        return (await db.execute(text(
            "SELECT pt.origin, pt.origin_ref, pt.origin_unit FROM post_tag pt JOIN tag_name n USING (tag_id) "
            "WHERE pt.post_id = :p AND n.name = 'ai-generated'"), {"p": post})).all()

    async def audits(db, post):
        return (await db.execute(text(
            "SELECT source, added_tags, removed_tags FROM post_tag_audit WHERE post_id = :p ORDER BY id"),
            {"p": post})).all()

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            general = (await db.execute(text("SELECT id FROM tag_category WHERE name = 'general'"))).scalar()
            for i in range(1, 6):
                await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,
                    status,flags,"mime-type",source) VALUES (:i,1,now(),'safe','image',:c,10,'ok','','image/png',
                    'https://artsite.example/artworks/111111')"""), {"i": i, "c": f"c{i}"})
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (17262,:g,now(),1)"),
                             {"g": general})
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES (17262,'ai-generated',0)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (2,17262,'human')"))
            await db.execute(text("INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) "
                                  "VALUES (3, 17262, 'absent', 'person')"))
        async with AsyncSession(engine) as db:
            # 1: ai → tagged as the declaration's, with the work; the same reading again changes nothing
            assert (await sd.add(1, reading("2"), db=db, user=None))["tag"] == "added"
            assert await tags(db, 1) == [("source_declaration", f"{SITE}:111111", "work")]
            assert (await sd.add(1, reading("2"), db=db, user=None))["added"] is False
            # the author changed the flag: our row goes, with one audit row each way
            assert (await sd.add(1, reading("1"), db=db, user=None))["tag"] == "removed"
            assert await tags(db, 1) == []
            assert await audits(db, 1) == [(f"source_declaration:{SITE}", ["ai-generated"], []),
                                           (f"source_declaration:{SITE}", [], ["ai-generated"])]
            # 2: a person's ai-generated stays a person's, and not_ai does not take it away
            assert (await sd.add(2, reading("2"), db=db, user=None))["tag"] is None
            assert (await sd.add(2, reading("1"), db=db, user=None))["tag"] is None
            assert await tags(db, 2) == [("human", None, None)]
            # 3: a person removed it (pin absent): the declaration does not put it back
        async with AsyncSession(engine) as db:
            assert (await sd.add(3, reading("2"), db=db, user=None))["tag"] is None   # the guard drops, never fails
        async with AsyncSession(engine) as db:
            assert await tags(db, 3) == [] and await audits(db, 3) == []
            assert (await db.execute(text("SELECT value FROM post_declared_ai WHERE post_id = 3"))).scalar() == "ai"
        # 4, 5: declared before the writer (rows only); the sync route catches up, and again changes nothing
        async with engine.begin() as db:
            for p in (4, 5):
                await db.execute(text("INSERT INTO post_source_declaration (post_id, site, work_ref, key, value, raw, "
                                      "read_from) VALUES (:p, :s, '222222', 'ai_generated', 'ai', '2', 'refetch')"),
                                 {"p": p, "s": SITE})
        async with AsyncSession(engine) as db:
            first = await sd.sync_tags(after=3, limit=1, db=db, user=None)
            assert first == {"added": 1, "removed": 0, "unchanged": 0, "next_after": 4}
            rest = await sd.sync_tags(after=4, limit=500, db=db, user=None)
            assert rest == {"added": 1, "removed": 0, "unchanged": 0, "next_after": None}
            again = await sd.sync_tags(after=0, limit=500, db=db, user=None)
            assert again["added"] == 0 and again["removed"] == 0
            assert await tags(db, 5) == [("source_declaration", f"{SITE}:222222", "work")]
        # an unknown origin is still refused
        with pytest.raises(DBAPIError):
            async with engine.begin() as db:
                await db.execute(text("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (4,17262,'guess')"))
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
