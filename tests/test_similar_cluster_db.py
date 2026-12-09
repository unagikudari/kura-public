"""0248 (#253): similar_cluster equals grouping the displayable posts by perceptual hash — after the first full pass,
after a hash changes, a post leaves 'ok', a post with a hash is inserted or deleted (each queued by post's narrowed
triggers and recounted incrementally) — and /api/similar reads it: newest first, pairs and untrained filters, a
replica refused with 503."""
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

H1, H2, H3 = b"\x01" * 8, b"\x02" * 8, b"\x03" * 8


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
    spec = importlib.util.spec_from_file_location("ref", ROOT / "scripts" / "similar_cluster_refresh.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_clusters_follow_the_posts_and_the_list_reads_them(db_url, monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import similar
    ref = _refresh()

    async def scenario():
        engine = create_async_engine(db_url)

        async def sql(q, **p):
            async with engine.begin() as c:
                await c.execute(text('SET SESSION AUTHORIZATION "kura"'))
                await c.execute(text(q), p)

        async def table():
            async with engine.connect() as c:
                return {bytes(h): list(m) for h, m in await c.execute(text(
                    "SELECT perceptual_hash, members FROM similar_cluster"))}

        async def run(fn):
            async with AsyncSession(engine) as db:
                return await fn(db)

        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type",perceptual_hash)
            VALUES (1,1,now(),'safe','image','s1',10,'ok','','image/png',:h1), (2,1,now(),'safe','image','s2',10,'ok','','image/png',:h1),
                   (3,1,now(),'safe','image','s3',10,'pending','','image/png',:h1), (4,1,now(),'safe','image','s4',10,'ok','','image/png',:h2),
                   (5,1,now(),'safe','image','s5',10,'ok','','image/png',:h2), (6,1,now(),'safe','image','s6',10,'ok','','image/png',:h3)""",
                  h1=H1, h2=H2, h3=H3)
        await sql("INSERT INTO tag(id,category_id,creation_time,version) VALUES (701,1,now(),1)")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (701,'censored',0)")
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (4,701)")
        await sql("INSERT INTO censor_trained_post(post_id) VALUES (5)")

        # before the first full pass the list keeps the old grouping
        async with AsyncSession(engine) as db:
            assert await similar._from_table(db, 0, 10, False, False) is None
        assert (await run(ref.full))["groups"] == 2
        assert await table() == {H1: [1, 2], H2: [4, 5]}
        async with engine.connect() as c:
            flags = (await c.execute(text("SELECT has_censored, has_uncensored, trained FROM similar_cluster "
                                          "WHERE perceptual_hash = :h"), {"h": H2})).one()
            assert tuple(flags) == (True, True, True)
            assert (await c.execute(text("SELECT count(*) FROM similar_cluster_dirty"))).scalar() == 0

        await sql("UPDATE post SET perceptual_hash = :h1 WHERE id = 6", h1=H1)          # 6 joins H1, H3 was alone
        await sql("UPDATE post SET flags = 'x' WHERE id = 4")                             # not queued: other columns
        async with engine.connect() as c:
            assert {bytes(r[0]) for r in await c.execute(text("SELECT perceptual_hash FROM similar_cluster_dirty"))} == {H1, H3}
        await run(ref.incremental)
        assert await table() == {H1: [1, 2, 6], H2: [4, 5]}
        await sql("UPDATE post SET status = 'pending' WHERE id = 5")                     # H2 falls to one member
        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type",perceptual_hash)
            VALUES (7,1,now(),'safe','image','s7',10,'ok','','image/png',:h3)""", h3=H3)
        await sql("DELETE FROM post WHERE id = 1")
        await run(ref.incremental)
        assert await table() == {H1: [2, 6]}

        await sql("UPDATE post SET status = 'ok' WHERE id = 5")
        await run(ref.incremental)
        async with AsyncSession(engine) as db:
            page = await similar.list_similar(offset=0, limit=10, pairs_only=False, untrained_only=False, db=db)
            assert [c["posts"][0]["id"] for c in page["results"]] == [2, 4] and page["total"] == 2   # newest first
            pairs = await similar.list_similar(offset=0, limit=10, pairs_only=True, untrained_only=False, db=db)
            assert [c["hash"] for c in pairs["results"]] == [H2.hex()] and pairs["results"][0]["posts"][0]["censored"]
            fresh = await similar.list_similar(offset=0, limit=10, pairs_only=True, untrained_only=True, db=db)
            assert fresh["results"] == [] and fresh["total"] == 0
        await engine.dispose()

    asyncio.run(scenario())
    monkeypatch.setenv("KURA_DB_ROLE", "replica")
    with pytest.raises(KuraError) as e:
        similar.canonical()
    assert e.value.status == 503
