"""0247 (#239): post_character_count stays equal to a recount from post_tag through every write path — inserts,
deletes, a second character tag on a post, a post deleted, a tag moved into and out of the character category (inline
under the cap, a reconcile restart above it), a character tag deleted — and the reconcile's first pass fills it."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402

RECOUNT = """SELECT coalesce(jsonb_object_agg(post_id, n ORDER BY post_id), '{}') FROM (
    SELECT pt.post_id, count(*) AS n FROM post_tag pt JOIN tag t ON t.id = pt.tag_id
    JOIN tag_category c ON c.id = t.category_id AND c.name = 'character' GROUP BY pt.post_id) s"""
KEPT = "SELECT coalesce(jsonb_object_agg(post_id, n ORDER BY post_id), '{}') FROM post_character_count"


@pytest.fixture(scope="module")
def db_url():
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        yield url


def _reconcile():
    spec = importlib.util.spec_from_file_location("rec", ROOT / "scripts" / "character_count_reconcile.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_kept_count_equals_a_recount_on_every_path(db_url):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    rec = _reconcile()

    async def scenario():
        engine = create_async_engine(db_url)

        async def sql(q, **p):
            async with engine.begin() as c:
                await c.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return (await c.execute(text(q), p))

        async def same(msg):
            async with engine.connect() as c:
                kept, fresh = (await c.execute(text(KEPT))).scalar(), (await c.execute(text(RECOUNT))).scalar()
            assert kept == fresh, (msg, kept, fresh)
            return kept

        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        await sql("INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,40,now(),1),(902,40,now(),1),"
                  "(903,1,now(),1),(904,1,now(),1)")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'char_a',0),(902,'char_b',0),(903,'gen_c',0),"
                  "(904,'gen_d',0)")
        # rows written before the triggers existed are what the first pass fills: a row whose kept count is missing
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901)")
        await sql("DELETE FROM post_character_count")
        async with AsyncSession(engine) as db:
            out = await rec.run(db, batch=2)
        assert out["completed"] and out["batches"] == 3 and out["drift"] == 1      # post 1 was missing: the fill
        assert await same("first pass") == {"1": 1}

        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (2,901),(3,902),(2,903),(4,903)")
        assert await same("insert") == {"1": 1, "2": 1, "3": 1}
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (2,902)")
        assert await same("second character tag") == {"1": 1, "2": 2, "3": 1}
        await sql("DELETE FROM post_tag WHERE post_id = 2 AND tag_id = 901")
        assert await same("one of two removed") == {"1": 1, "2": 1, "3": 1}
        await sql("DELETE FROM post_tag WHERE post_id = 3")
        assert await same("last removed") == {"1": 1, "2": 1}
        await sql("DELETE FROM post WHERE id = 1")
        assert await same("post deleted") == {"2": 1}
        await sql("UPDATE tag SET category_id = 40 WHERE id = 903")                # gen_c becomes a character
        assert await same("tag into the category") == {"2": 2, "4": 1}
        await sql("UPDATE tag SET category_id = 1 WHERE id = 903")
        assert await same("tag out of the category") == {"2": 1}
        await sql("DELETE FROM post_tag WHERE tag_id = 902")                      # a character tag removed, then
        await sql("DELETE FROM tag_name WHERE tag_id = 902")
        await sql("DELETE FROM tag WHERE id = 902")                                # deleted
        assert await same("character tag deleted") == {}

        # above the cap the tag is not applied inline: the pass starts over, and the readers fall back meanwhile
        cap = 5000
        await sql(f"""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','b'||i,10,'ok','','image/png' FROM generate_series(1000,{1000 + cap}) i""")
        await sql(f"INSERT INTO post_tag(post_id,tag_id) SELECT i, 904 FROM generate_series(1000,{1000 + cap}) i")
        await sql("UPDATE tag SET category_id = 40 WHERE id = 904")
        async with engine.connect() as c:
            assert (await c.execute(text("SELECT completed_at FROM post_character_count_pass"))).scalar() is None
            assert (await c.execute(text("SELECT count(*) FROM post_character_count"))).scalar() == 0
        async with AsyncSession(engine) as db:
            out = await rec.run(db)
        assert out["completed"] and out["drift"] == cap + 1
        assert len(await same("after the restarted pass")) == cap + 1

        # the reader: the kept count once a pass completed
        from api.services import tagger_situation
        async with AsyncSession(engine) as db:
            got = await tagger_situation._character_posts(db, 40)
        assert got["covered"] == cap + 1 and got["total"] > 0
        await engine.dispose()

    asyncio.run(scenario())
