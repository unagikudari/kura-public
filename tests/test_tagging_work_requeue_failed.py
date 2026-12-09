"""0228 (kuralead 2026-12-04): failed tagging work goes back to the queue only for 'ok' posts with a display image,
and is set aside as 'skipped' only for posts that are not images and have no display image; the reason and the old
error are kept. Runs the migration's own function bodies on a throwaway PostgreSQL."""
import asyncio
import importlib

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401

mig = importlib.import_module("api.alembic.versions.0228_tagging_work_requeue_failed")

SCHEMA = [
    "CREATE TABLE tagger_allowed_executor(db_role text, scope text)",
    "INSERT INTO tagger_allowed_executor SELECT session_user, 'backlog-sweep'",
    "CREATE TABLE post(id int PRIMARY KEY, type text, status text, media_location text)",
    """CREATE TABLE post_tagging_work(post_id int PRIMARY KEY REFERENCES post(id), status text NOT NULL,
         lease_until timestamptz, attempts int NOT NULL DEFAULT 0, last_error text)""",
    # 1 failed ok image with display  2 failed deleted image  3 failed ok image without display
    # 4 failed video without display  5 done image                6 failed video WITH display (requeue, not skip)
    """INSERT INTO post VALUES (1,'image','ok','pg'),(2,'image','deleted','pg'),(3,'image','ok',NULL),
         (4,'video','ok',NULL),(5,'image','ok','pg'),(6,'video','ok','pg')""",
    """INSERT INTO post_tagging_work VALUES (1,'failed',NULL,3,'HTTP 404: Not Found'),(2,'failed',NULL,3,'truncated'),
         (3,'failed',NULL,3,'cannot identify image file'),(4,'failed',NULL,3,'cannot identify image file'),
         (5,'done',NULL,1,NULL),(6,'failed',NULL,3,'cannot identify image file')""",
]


def test_requeue_and_skip_touch_only_what_they_name(search_database):
    async def scenario():
        engine = create_async_engine(search_database.replace("postgresql://", "postgresql+asyncpg://"))
        async with engine.begin() as c:
            for s in SCHEMA:
                await c.execute(text(s))
            await c.execute(text(mig._REQUEUE))
            await c.execute(text(mig._SKIP))
        async with engine.begin() as c:
            moved = (await c.execute(text("SELECT tagger_governed_requeue_failed(ARRAY[1,2,3,4,5,6], 'fetch path fixed')"))).scalar()
            skipped = (await c.execute(text("SELECT tagger_governed_skip_failed_without_image(ARRAY[1,2,3,4,5,6], 'video without a display image')"))).scalar()
            rows = {r[0]: r[1:] for r in (await c.execute(text(
                "SELECT post_id, status, attempts, last_error FROM post_tagging_work ORDER BY post_id"))).all()}
        async with engine.begin() as c:
            try:
                await c.execute(text("SELECT tagger_governed_requeue_failed(ARRAY[2], '')"))
                no_reason = False
            except Exception as exc:  # noqa: BLE001
                no_reason = "a reason is required" in str(exc)
        await engine.dispose()
        return moved, skipped, rows, no_reason

    moved, skipped, rows, no_reason = asyncio.run(scenario())
    assert (moved, skipped) == (2, 1)
    assert rows[1][:2] == ("pending", 0) and rows[1][2].startswith("requeued ") and "fetch path fixed | was: HTTP 404" in rows[1][2]
    assert rows[6][:2] == ("pending", 0)                       # a video that has a display image is retried
    assert rows[4][0] == "skipped" and "video without a display image | was: cannot identify" in rows[4][2]
    assert rows[2][0] == "failed" and rows[3][0] == "failed" and rows[5][0] == "done"
    assert no_reason
