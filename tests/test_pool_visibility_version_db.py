"""#432 (12-06): a thumbnail may be cached 5 minutes under ?v=version, so hiding or showing a pool gives
each of its posts a new version — a cached copy never answers under the old visibility. Posts outside the pool keep
theirs, and setting the same visibility again changes nothing. On the real schema."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from full_schema import cluster, load


def test_hiding_or_showing_a_pool_gives_its_posts_a_new_version():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.routers import pools, posts

    assert posts.THUMB_CACHE == "private, max-age=300"

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','x'||i,10,'ok','','image/png' FROM generate_series(1,3) i"""))
            await db.execute(text("INSERT INTO pool(id,category_id,version,creation_time) "
                                  "SELECT 40,(SELECT id FROM pool_category ORDER BY id LIMIT 1),1,now()"))
            await db.execute(text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (40,1,0),(40,2,1)"))

        admin = SimpleNamespace(rank="administrator")

        async def versions():
            async with AsyncSession(engine) as db:
                return dict((await db.execute(text("SELECT id, version FROM post ORDER BY id"))).all())

        async def setv(hidden):
            async with AsyncSession(engine) as db:
                return await pools.set_pool_visibility(40, {"hidden": hidden}, db=db, user=admin)

        before = await versions()
        await setv(True)
        hidden = await versions()
        assert hidden[1] == before[1] + 1 and hidden[2] == before[2] + 1 and hidden[3] == before[3]
        await setv(True)                                        # already hidden: nothing moves
        assert await versions() == hidden
        await setv(False)
        shown = await versions()
        assert shown[1] == hidden[1] + 1 and shown[2] == hidden[2] + 1 and shown[3] == before[3]
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
