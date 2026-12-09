"""0252 (#255): tag_representative holds what the per-page search would choose — colour posts first, a plain one when a
tag has no colour post, no row for a tag whose posts are all gone — and /api/tags' reader uses it only after a completed
full pass, skipping a candidate that is no longer visible."""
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


@pytest.fixture(scope="module")
def db_url():
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        yield url


def _refresh():
    spec = importlib.util.spec_from_file_location("trr", ROOT / "scripts" / "tag_representative_refresh.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_table_keeps_what_the_page_search_chose(db_url):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.services import tag_thumbnails as tt

    ref = _refresh()
    tt._filled.clear()

    async def scenario():
        engine = create_async_engine(db_url)

        async def sql(q, **p):
            async with engine.begin() as c:
                await c.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await c.execute(text(q), p)

        async def session():
            s = AsyncSession(engine)
            await s.execute(text('SET SESSION AUTHORIZATION "kura"'))
            return s

        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','r'||i,10,'ok','','image/png' FROM generate_series(1,8) i""")
        await sql("INSERT INTO tag(id,category_id,creation_time,version) VALUES (801,1,now(),1),(802,1,now(),1),"
                  "(803,1,now(),1),(804,1,now(),1),(805,1,now(),1)")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (801,'colour_a',0),(802,'colour_b',0),"
                  "(803,'only_mono',0),(804,'monochrome',0),(805,'unused',0)")
        # 801 and 802 share posts 1-3 (one page must not show the same post twice); 803's posts are all monochrome
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (1,801),(2,801),(3,801),(1,802),(2,802),"
                  "(6,803),(7,803),(6,804),(7,804)")
        await sql("UPDATE tag t SET post_count = (SELECT count(*) FROM post_tag pt WHERE pt.tag_id = t.id)")

        page = [801, 802, 803, 805]
        async with await session() as db:
            searched = await tt.representatives(db, page)          # no completed pass yet: the page searches
        assert searched == {801: 1, 802: 2, 803: 6}

        async with await session() as db:
            out = await ref.run(db, full=True)
        assert out["kept"] == 4 and out["full"] is True                       # 801, 802, 803, 804 (805 is unused)
        async with engine.connect() as c:
            rows = {r[0]: (list(r[1]), r[2]) for r in await c.execute(text(
                "SELECT tag_id, post_ids, colored FROM tag_representative ORDER BY tag_id"))}
        assert rows[801] == ([1, 2, 3], True) and rows[802] == ([1, 2], True) and rows[803] == ([6], False)
        assert 805 not in rows

        async with await session() as db:
            assert await tt.representatives(db, page) == searched           # the table answers as the search did

        # a candidate that is no longer visible is skipped when read, before any refresh
        await sql("UPDATE post SET status = 'exact_dup', duplicate_of = 3 WHERE id = 1")
        async with await session() as db:
            assert await tt.representatives(db, page) == {801: 2, 802: 2, 803: 6}

        # a tag whose posts are all gone loses its row, and so does a tag that no longer exists (no FK to tag);
        # the next pass replaces stale candidates
        await sql("INSERT INTO tag_representative(tag_id, post_ids, colored) VALUES (999, ARRAY[2], true)")
        await sql("DELETE FROM post_tag WHERE tag_id = 803")
        await sql("UPDATE tag SET post_count = 0 WHERE id = 803")
        async with await session() as db:
            again = await ref.run(db, full=True)
        assert again["dropped"] >= 1
        async with engine.connect() as c:
            left = {r[0]: list(r[1]) for r in await c.execute(text("SELECT tag_id, post_ids FROM tag_representative"))}
        assert 803 not in left and 999 not in left and left[801] == [2, 3]
        await engine.dispose()

    asyncio.run(scenario())


def test_rows_for_keeps_colour_first_and_drops_empty():
    ref = _refresh()
    put, drop = ref.rows_for([(1, [5, 6, 7, 8, 9], 5), (2, [], 4), (3, None, None)])
    assert put == [{"t": 1, "p": [5, 6, 7, 8], "c": True}, {"t": 2, "p": [4], "c": False}] and drop == [3]
