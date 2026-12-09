"""/api/pipeline/status and the 稼働 summary on the real schema (PostgreSQL 18, tests/full_schema.py), #94 step 5: the
image total is the planner's estimate once the table is analysed (an exact count is a 1.6M-row scan, ~106 ms in
production) and flagged as such; before any ANALYZE it counts; the summary's SQL runs on the schema."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_pipeline_status_estimates_the_total_and_the_summary_reads_the_intake(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from api import extension_hooks
    from api.routers import dashboards_index as d, info

    async def no_cards(db):
        return []
    monkeypatch.setattr(extension_hooks, "status_cards", no_cards)

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,(now() AT TIME ZONE 'utc') - make_interval(hours => i),'safe','image','t'||i,10,'ok','','image/png'
                FROM generate_series(0,29) i"""))
        async with AsyncSession(engine) as db:
            out = await info.pipeline_status(db=db)
        assert out["totalEstimated"] is False and out["totalPosts"] == 30          # never analysed: counted
        assert out["uploads1h"] in (1, 2) and out["uploads24h"] in (24, 25) and out["latestPost"]["id"] == 0
        async with engine.begin() as db:
            await db.execute(text("ANALYZE post"))
        async with AsyncSession(engine) as db:
            out = await info.pipeline_status(db=db)
        assert out["totalEstimated"] is True and out["totalPosts"] == 30           # the planner's estimate

        monkeypatch.setattr(d, "async_session", async_sessionmaker(engine))
        card = await d._status()
        assert card["state"] == "ok" and card["line"].startswith("取り込み ")
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
