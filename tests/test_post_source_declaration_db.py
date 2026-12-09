"""A source's declaration on a post (0290, #500, the lead 12-07): append-only — a new reading is a new row, the
current value is a view — and kept apart from post_generation (what was made here)."""
from __future__ import annotations

import asyncio
import importlib

import pytest

from full_schema import cluster, load

migration = importlib.import_module("api.alembic.versions.0290_post_source_declaration")

# Stage 3c: the declaration value table and source patterns are the adapter's
# registered answers, so these tests register a neutral site with the same shapes
# instead of naming a real source (the real registration is covered extension-side).
SITE = "artsite"
VALUES = {"ai_generated": {"0": "unstated", "1": "not_ai", "2": "ai"}}
SOURCE_PATTERN = r"(artsite\.example|img\.example)"
WORK_PATTERN = r"artworks/([0-9]{4,12})|illust_id=([0-9]{4,12})|/([0-9]{4,12})_(?:p[0-9]+|ugoira|master)"


@pytest.fixture
def declared_site():
    from api import site_rules
    site_rules.register_source_declaration(SITE, values=VALUES,
                                           source_pattern=SOURCE_PATTERN,
                                           work_ref_pattern=WORK_PATTERN)
    yield
    site_rules._DECLARATIONS.pop(SITE, None)


def test_the_migration_is_canonical_only_and_old_code_compatible():
    # canonical-only: no replica DDL (replication/ is not in the public tree, so its table list is held by its own
    # tests, not imported here)
    assert migration.REPLICA_DDL is None and migration.OLD_CODE_COMPATIBLE is True


def test_readings_append_and_the_view_shows_the_latest():
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import create_async_engine

    def add(value, raw):
        return text("INSERT INTO post_source_declaration (post_id, site, work_ref, key, value, raw, read_from) "
                    f"VALUES (1, '{SITE}', '12345', 'ai_generated', '{value}', '{raw}', 'ingest')")

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(add("not_ai", "1"))
            await db.execute(add("ai", "2"))                     # the author changed the flag: a new row
            rows = (await db.execute(text("SELECT count(*) FROM post_source_declaration"))).scalar()
            now = (await db.execute(text("SELECT value FROM post_declared_ai WHERE post_id = 1"))).all()
        assert rows == 2 and now == [("ai",)]
        for bad in ("UPDATE post_source_declaration SET value = 'unstated'", "DELETE FROM post_source_declaration",
                    "INSERT INTO post_source_declaration (post_id, site, work_ref, key, value, read_from) "
                    f"VALUES (1, '{SITE}', '1', 'ai_generated', 'maybe', 'ingest')"):
            with pytest.raises(DBAPIError):
                async with engine.begin() as db:
                    await db.execute(text(bad))
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))


def test_the_site_s_values_are_read_once_here(declared_site):
    from api.routers import source_declarations as sd
    r = sd.Reading(site=SITE, work_ref="123456", key="ai_generated", raw="2", read_from="ingest")
    assert sd.normalise(r) == "ai"
    assert sd.normalise(r.model_copy(update={"raw": "0"})) == "unstated"
    with pytest.raises(Exception):
        sd.normalise(r.model_copy(update={"raw": "7"}))
    assert sd.work_ref(SITE, "https://artsite.example/artworks/98765432") == "98765432"
    assert sd.work_ref(SITE, "https://img.example/img-original/img/2024/01/01/00/00/00/98765432_p3.png") == "98765432"
    assert sd.work_ref(SITE, "https://example.com/x") is None


def test_the_route_appends_only_a_change_and_lists_what_is_missing(declared_site):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from api.routers import source_declarations as sd

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            for i, src in ((1, "https://artsite.example/artworks/111111"), (2, "https://img.example/a/222222_p0.png"),
                           (3, "https://example.com/x")):
                await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,
                    flags,"mime-type",source) VALUES (:i,1,now(),'safe','image',:c,10,'ok','','image/png',:s)"""),
                                 {"i": i, "c": f"c{i}", "s": src})
        async with AsyncSession(engine) as db:
            r = sd.Reading(site=SITE, work_ref="111111", key="ai_generated", raw="2", read_from="ingest")
            assert (await sd.add(1, r, db=db, user=None))["added"] is True
            assert (await sd.add(1, r, db=db, user=None))["added"] is False          # same reading: no new row
            changed = await sd.add(1, r.model_copy(update={"raw": "1"}), db=db, user=None)
            assert changed["added"] is True and changed["was"] == "ai"
            out = await sd.missing(site=SITE, key="ai_generated", tag=None, after=0, limit=10, db=db, user=None)
            assert out["posts"] == [{"post_id": 2, "work_ref": "222222"}]
            assert (await db.execute(text("SELECT count(*) FROM post_source_declaration"))).scalar() == 2
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
