"""#309 on the real schema: the gap statistic counts a shown post with no view, a video whose view is a still, and
nothing for a post with its copy or one that is not shown."""
import asyncio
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


def test_the_gap_statistic_on_the_real_schema(db_url):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from api.services import viewing_copy

    async def scenario():
        engine = create_async_engine(db_url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,
                flags,"mime-type",data) VALUES
                (1,1,now(),'safe','image','c1',10,'ok','','image/png','\\x00'),
                (2,1,now(),'safe','image','c2',10,'ok','','image/png',NULL),
                (3,1,now(),'safe','video','c3',10,'ok','','video/mp4',NULL),
                (4,1,now(),'safe','video','c4',10,'ok','','video/mp4',NULL),
                (5,1,now(),'safe','video','c5',10,'ok','','video/webm',NULL),
                (6,1,now(),'safe','image','c6',10,'corrupt','','image/png',NULL)"""))
            await db.execute(text("""INSERT INTO rendition_object(sha256, mime, width, height, byte_size)
                VALUES (decode(repeat('01', 32), 'hex'), 'video/mp4', 1, 1, 1), (decode(repeat('02', 32), 'hex'), 'image/webp', 1, 1, 1)"""))
            await db.execute(text("""INSERT INTO post_rendition(post_id, kind, sha256, recipe) VALUES
                (4, 'view', decode(repeat('01', 32), 'hex'), 'h264-420-tv-crf18-aac192-faststart-v1'), (5, 'view', decode(repeat('02', 32), 'hex'), 'webp-cap1600-q82')"""))
        async with AsyncSession(engine) as db:
            got = await viewing_copy.gaps(db)
        await engine.dispose()
        assert got == {"image": {"missing": 1, "still": 0}, "video": {"missing": 1, "still": 1}}

    asyncio.run(scenario())
