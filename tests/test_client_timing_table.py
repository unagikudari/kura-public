"""client_timing (migration 0295) read back per screen as p50/p95, against PostgreSQL."""
from __future__ import annotations

from types import SimpleNamespace


def test_the_view_reads_p50_p95_per_screen_from_the_migrated_table():
    """Against PostgreSQL with migration 0295: percentiles, the window, timed-out visits."""
    import asyncio
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from full_schema import cluster, load, migrate
    from api.auth import get_current_user
    from api.db.session import get_db
    from api.routers.client_timing import router
    with cluster() as (home, port):
        url = load(home, port)
        migrate(url, "0295")
        engine = create_async_engine(url, poolclass=NullPool)   # seeded in one loop, read in the client's
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async def seed():
            async with sessions.begin() as db:
                await db.execute(text("""INSERT INTO client_timing (screen, kind, api_ms, api_count, media_ms, timed_out)
                    SELECT '/', 'load', i, 2, i * 10, i = 100 FROM generate_series(1, 100) i"""))
                await db.execute(text("""INSERT INTO client_timing (at, screen, kind, api_ms, media_ms)
                    VALUES (now() - interval '9 days', '/', 'load', 5000, 5000), (now(), '/tags', 'navigate', NULL, 30)"""))
        asyncio.run(seed())
        app = FastAPI(); app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(name="person")
        async def db():
            async with sessions() as session:
                yield session
        app.dependency_overrides[get_db] = db
        body = TestClient(app).get("/api/client-timing/screens?days=7").json()
        asyncio.run(engine.dispose())
    assert body["available"] is True, body
    home_row, tags_row = body["screens"]
    assert home_row["screen"] == "/" and home_row["n"] == 100 and home_row["timed_out"] == 1   # the 9-day-old row is outside
    assert home_row["api_p50"] == 50.5 and home_row["api_p95"] == 95.0 and home_row["media_p95"] == 950.5
    assert tags_row == {**tags_row, "screen": "/tags", "n": 1, "api_p50": None, "media_p50": 30.0}
