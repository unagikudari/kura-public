"""#432: thumbnails on workers of their own (api/thumb_app.py, docs/notes/thumbnail-serving.md). The app serves the
API's own thumbnail handler and nothing else, so what the API hides it hides: a post whose only pool is hidden is a
404 here too, and a visible post's thumbnail is served. On the real schema."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_the_thumbnail_app_serves_only_what_the_api_shows():
    import httpx
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api import thumb_app
    from api.db.session import get_db

    assert [r.path for r in thumb_app.app.routes if getattr(r, "path", "").startswith("/api/")] == [thumb_app.THUMBNAIL_PATH]

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type",thumbnail)
                SELECT i,1,now(),'safe','image','x'||i,10,'ok','','image/png','\\x52494646'::bytea FROM generate_series(1,2) i"""))
            await db.execute(text("INSERT INTO pool(id,category_id,version,creation_time,hidden) "
                                  "SELECT 40,(SELECT id FROM pool_category ORDER BY id LIMIT 1),1,now(),true"))
            await db.execute(text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (40,1,0)"))

        async def session():
            async with AsyncSession(engine) as db:
                yield db

        thumb_app.app.dependency_overrides[get_db] = session
        try:
            transport = httpx.ASGITransport(app=thumb_app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://thumb.test") as client:
                hidden = await client.get("/api/post/1/thumbnail")
                shown = await client.get("/api/post/2/thumbnail")
                other = await client.get("/api/posts")
        finally:
            thumb_app.app.dependency_overrides.clear()
            await engine.dispose()
        assert hidden.status_code == 404 and hidden.json()["detail"]["error"] == "post_not_found"
        assert shown.status_code == 200 and shown.content == b"RIFF"
        assert shown.headers["cache-control"] == "private, max-age=300"
        assert other.status_code == 404                     # nothing but the thumbnail

    with cluster() as (home, port):         # the canonical's role (authority): no rendition row, so the column
        asyncio.run(scenario(load(home, port, head=True)))
