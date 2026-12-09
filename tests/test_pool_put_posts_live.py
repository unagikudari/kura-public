"""PUT /api/pool/{id} with "posts" against the full schema (triggers included): the pool ends holding exactly the
given posts in the given order, whether posts stay, leave, arrive, repeat or reorder — and posts that stay are not
deleted and re-inserted (kuralead 2026-12-04: ~2,000 per-row DELETEs a minute on primary came from rewriting every row)."""
import asyncio

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from full_schema import cluster, load
from api.auth import get_current_user
from api.db.session import get_db
from api.errors import KuraError
from api.routers import acquisition_pools, pools


@pytest.fixture(scope='module')
def pg():
    with cluster() as c:
        yield c


def test_put_posts_applies_only_the_difference(pg):
    url = load(*pg)

    async def run():
        engine = create_async_engine(url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as c:
            await c.execute(sa.text("ALTER TABLE pool ADD COLUMN IF NOT EXISTS hidden boolean NOT NULL DEFAULT false"))
            await c.execute(sa.text("ALTER TABLE pool ADD COLUMN IF NOT EXISTS membership_criteria jsonb"))
            await c.execute(sa.text("ALTER TABLE pool_post ADD COLUMN IF NOT EXISTS added_by text"))
            await c.execute(sa.text(
                "INSERT INTO pool_category (version,name,color,\"default\") VALUES (1,'default','default',true)"))
            posts = [(await c.execute(sa.text(
                "INSERT INTO post (user_id,version,creation_time,safety,type,checksum,\"mime-type\",status) "
                "VALUES (NULL,1,now(),'safe','image',:k,'image/png','ok') RETURNING id"), {'k': f'x{i}'})).scalar()
                for i in range(6)]
        app = FastAPI()
        app.include_router(pools.router); app.include_router(acquisition_pools.router)
        app.add_exception_handler(KuraError, lambda request, e: JSONResponse(e.body(), status_code=e.status))

        async def db():
            async with sessions() as s:
                yield s
        app.dependency_overrides[get_db] = db
        app.dependency_overrides[get_current_user] = lambda: None
        a, b, c_, d, e, f = posts
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://t') as client:
                pool = (await client.post('/api/acquisition/pools/ensure',
                                          json={'url': 'https://example.test/set/9', 'name': 'Nine'})).json()
                pid = pool['id']

                async def rows():
                    async with sessions() as s:
                        return [tuple(r) for r in (await s.execute(sa.text(
                            'SELECT post_id, ord, xmin::text FROM pool_post WHERE pool_id=:p ORDER BY ord'),
                            {'p': pid})).all()]

                async def put(ids):
                    r = await client.put(f'/api/pool/{pid}', json={'posts': ids})
                    assert r.status_code == 200, r.text
                    assert [p if isinstance(p, int) else p['id'] for p in r.json()['posts']] == list(dict.fromkeys(ids))
                    got = await rows()
                    assert [(p, o) for p, o, _ in got] == [(p, ids.index(p)) for p in dict.fromkeys(ids)]
                    return {p: x for p, _, x in got}

                first = await put([a, b, c_, d])
                second = await put([a, b, c_, d])                      # unchanged: no row rewritten
                assert second == first
                third = await put([d, b, e, b, a])                     # c leaves, e arrives, b repeats, reorder
                assert set(third) == {d, b, e, a}
                kept = await put([d, b, e, a])                         # same set, b's ord changes from 1 -> 1, a 4 -> 3
                assert kept[d] == third[d] and kept[b] == third[b] and kept[e] == third[e]
                await put([])                                          # empty empties
                await put([f, a])
                async with sessions() as s:
                    observed = (await s.execute(sa.text(
                        'SELECT observed_count FROM pool_url WHERE pool_id=:p AND is_primary'), {'p': pid})).scalar()
                assert observed == 2                                   # the count trigger saw every change
        finally:
            await engine.dispose()
    asyncio.run(run())
