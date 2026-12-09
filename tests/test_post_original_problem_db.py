"""#309: a post says what is wrong with its original (post_original_problem, 0274) on the real schema — an open problem
of any kind, and a locked PDF even after it was resolved (a property of the original, not a fault); a fixed mismatch
says nothing; a node without the table (it is canonical-only) answers '' for every post instead of failing."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_original_problems_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.routers import posts as P

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post_original_problem
                (post_id, kind, observed_sha1, detected_by, note, resolved_at, resolved_by) VALUES
                (11, 'encrypted', NULL, 'test', 'a locked PDF', now(), 'test'),
                (12, 'bytes_mismatch', repeat('a', 40), 'test', 'another post''s bytes', NULL, NULL),
                (13, 'bytes_mismatch', repeat('b', 40), 'test', 'fixed by a re-import', now(), 'test')"""))

        async def problems(ids):
            async with AsyncSession(engine) as db:
                return await P._original_problems(db, ids)

        monkeypatch.setattr(P, "_PROBLEM_TABLE", None)
        assert await problems([11, 12, 13, 14]) == {11: "encrypted", 12: "bytes_mismatch"}
        assert await problems([]) == {}

        async with engine.begin() as db:
            await db.execute(text("DROP TABLE post_original_problem"))
        monkeypatch.setattr(P, "_PROBLEM_TABLE", None)       # a node without the table
        assert await problems([11, 12]) == {}
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
