"""#342 step 3 (0275): the age scores a completion writes, the questions on the posts the tagger is least sure of, the
sampler's two-stage ceiling, today's question counts; and 0274's post_original_problem."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402


def _module(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


class _Cur:
    """A cursor that answers the sampler's two reads."""

    def __init__(self, answered, cfg):
        self.answered, self.cfg, self.rows = answered, cfg, []

    def execute(self, sql, *_):
        self.rows = list(self.answered.items()) if "age_tag_precision" in sql else list(self.cfg.items())

    def fetchall(self):
        return self.rows


def test_the_sampler_keeps_twenty_open_until_twenty_answers_then_three():
    sampler = _module("scripts/age_tag_sample.py", "sampler_ceil")
    answered = {"loli": 19, "shota": 20, "baby": 0}
    assert sampler.ceilings(_Cur(answered, {})) == {"loli": 20, "shota": 3, "baby": 20}            # code defaults
    cfg = {"age_sample_per_tag": 10, "age_sample_target": 5, "age_sample_maintain": 1}
    assert sampler.ceilings(_Cur(answered, cfg)) == {"loli": 1, "shota": 1, "baby": 10}
    assert sampler.ceilings(_Cur(answered, cfg), per_tag=7) == {"loli": 7, "shota": 7, "baby": 7}


def _score(tag, score, threshold=0.35):
    return SimpleNamespace(tag=tag, score=score, threshold=threshold)


def test_scores_are_written_latest_only_and_border_posts_are_asked_first():
    import psycopg2
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from api.services import age_scores
    uncertain = _module("scripts/age_tag_uncertain.py", "uncertain")
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0267")
        db = urlsplit(url).path.lstrip("/")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={db}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 FROM generate_series(901,902) i")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'loli',0),(902,'shota',0)")
        _alembic(url, "head")

        engine = create_async_engine(f"postgresql+asyncpg://postgres@/{db}?host={home}&port={port}")

        async def complete(post_id, scores):
            async with AsyncSession(engine) as s:
                out = await age_scores.record(s, post_id, scores, release_id=7, host="n1")
                await s.commit()
                return out

        async def run():
            first = await complete(1, [_score("loli", 0.40), _score("shota", 0.01), _score("randoseru", 0.9),
                                       _score("loli", 1.5)])
            assert first == {"written": 1, "below_floor": 1, "unknown": 1, "invalid": 1}
            await complete(2, [_score("loli", 0.36)])
            await complete(3, [_score("loli", 0.90)])
            await complete(4, [_score("loli", 0.34)])
            # a re-tag overwrites: post 3 now sits on the border; post 1 drops under the floor and leaves the table
            await complete(3, [_score("loli", 0.35)])
            await complete(1, [_score("loli", 0.01)])
            await engine.dispose()
        asyncio.run(run())

        cur.execute("SELECT post_id, round(score::numeric, 2)::float8, release_id, host FROM age_tag_score ORDER BY 1")
        assert cur.fetchall() == [(2, 0.36, 7, "n1"), (3, 0.35, 7, "n1"), (4, 0.34, 7, "n1")]

        # an open question keeps a post out; the rest come closest to the threshold first
        cur.execute("SELECT set_config('kura.age_write', 'on', false)")
        cur.execute("""INSERT INTO "user"(id, name, rank, creation_time, avatar_style, version, password_revision)
                       VALUES (77, 'asker', 'regular', now(), 'gravatar', 1, 0) ON CONFLICT DO NOTHING""")
        cur.execute("INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
                    "VALUES (4, 'age_tag_uncertain', '{\"tag\": \"loli\"}', '', 77, 'token')")
        plan = dict(uncertain.plan(c, per_tag=5))
        assert [p for p, _, _ in plan["loli"]] == [3, 2]
        assert plan["shota"] == []
        plan = dict(uncertain.plan(c, per_tag=1))
        assert plan["loli"] == []                       # one already open: the tag is topped up

        cur.execute("SELECT reason, asked_today, answered_today, open_now FROM age_question_today")
        assert cur.fetchall() == [("age_tag_uncertain", 1, 0, 1)]

        # 0276: the upload's sha1 lookup has its index, and it is valid (built CONCURRENTLY)
        cur.execute("SELECT i.indisvalid FROM pg_index i WHERE i.indexrelid = to_regclass('public.ix_post_checksum')")
        assert cur.fetchone() == (True,)

        # 0274: a mismatch names what was on disk; a resolution names who
        cur.execute("INSERT INTO post_original_problem (post_id, kind, observed_sha1, detected_by, note) "
                    "VALUES (5, 'bytes_mismatch', %s, 'test', 'n')", ("a" * 40,))
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute("INSERT INTO post_original_problem (post_id, kind, detected_by, note) "
                        "VALUES (6, 'bytes_mismatch', 'test', 'n')")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute("UPDATE post_original_problem SET resolved_at = now() WHERE post_id = 5")
        cur.execute("INSERT INTO post_original_problem (post_id, kind, detected_by, note) "
                    "VALUES (6, 'corrupt', 'test', 'zero-filled')")          # corrupt: the checksum agrees, no sha1 needed
        cur.execute("INSERT INTO post_original_problem (post_id, kind, detected_by, note) "
                    "VALUES (4, 'encrypted', 'test', 'password-protected PDF')")
        c.close()
