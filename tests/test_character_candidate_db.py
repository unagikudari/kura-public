"""#238 phase 1: a completion's character tags are written as candidates with their scores; a person's absent pin is
never overridden by an estimate; the latest completion replaces the post's candidates."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_candidates_follow_the_latest_completion_and_respect_absent_pins():
    import psycopg2
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from api.services import character_candidates
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        db = urlsplit(url).path.lstrip("/")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={db}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("INSERT INTO tag_category (name, color, \"default\", \"order\", version) "
                    "VALUES ('character', 'x', false, 9, 1) ON CONFLICT DO NOTHING")
        cur.execute("SELECT id FROM tag_category WHERE name = 'character'")
        ch = cur.fetchone()[0]
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        gen = cur.fetchone()[0]
        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            VALUES (1,1,now(),'safe','image','c1',10,'ok','','image/png')""")
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES "
                    f"(901,{ch},now(),1),(902,{ch},now(),1),(903,{gen},now(),1)")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'alice',0),(902,'bob',0),(903,'smile',0)")
        cur.execute("INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) VALUES (1, 902, 'absent', 'person')")
        T = lambda name, cat: SimpleNamespace(name=name, category=cat)
        S = lambda name, s: SimpleNamespace(tag=name, score=s)

        async def run(tags, scores):
            engine = create_async_engine(f"postgresql+asyncpg://postgres@/{db}?host={home}&port={port}")
            try:
                async with AsyncSession(engine) as s:
                    await character_candidates.record(s, 1, tags, scores, release_id=13)
                    await s.commit()
            finally:
                await engine.dispose()

        asyncio.run(run([T("alice", "character"), T("bob", "character"), T("smile", "general")],
                        [S("alice", 0.82), S("bob", 0.91)]))
        cur.execute("SELECT tag_id, round(score::numeric, 2)::float8, release_id FROM character_candidate ORDER BY 1")
        assert cur.fetchall() == [(901, 0.82, 13)]                 # bob: a person said no; smile: not a character
        asyncio.run(run([T("alice", "character")], []))           # a worker without scores: the score is unknown
        cur.execute("SELECT tag_id, score FROM character_candidate")
        assert cur.fetchall() == [(901, None)]
        asyncio.run(run([], []))                                    # the tagger no longer sees a character
        cur.execute("SELECT count(*) FROM character_candidate")
        assert cur.fetchone() == (0,)
        c.close()
