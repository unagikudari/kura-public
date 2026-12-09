"""0268 (#342 step 1): the age tags as one table (age_tag) that tag_policy's exclusion follows; clothing and belongings
leave it and their posts return to learning (owner 12-06 「服装などもだ」); the sampler draws from each tag's posts only
ones with no answer and no open question; the code's mirror equals the table."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402

sys.path.insert(0, str(ROOT))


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


def test_the_code_mirror_equals_the_table_and_clothing_is_not_age():
    from api.tagger_core import post_exclusion
    m = _module("api/alembic/versions/0268_age_tag.py", "m0268")
    assert set(post_exclusion.YOUTH_TAGS + post_exclusion.YOUTH_NAMED_TAGS) == set(m.AGE_TAGS)
    assert not set(m.NOT_AGE) & set(m.AGE_TAGS)
    assert "age_tag_sample" in m.REASONS


def test_age_tags_drive_the_exclusion_and_the_sampler_draws_unasked_posts():
    import psycopg2
    sampler = _module("scripts/age_tag_sample.py", "sampler")
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0267")
        from urllib.parse import urlsplit
        dsn = f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}"
        c = psycopg2.connect(dsn)
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 FROM generate_series(901,902) i")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'loli',0),(902,'randoseru',0)")
        cur.execute("INSERT INTO tag_policy(tag_id, exclude_from_learning, note) VALUES (901,true,'y'),(902,true,'y') "
                    "ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true")
        cur.execute("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901),(2,901),(3,901),(4,902),(5,902)")
        cur.execute("SELECT count(*) FROM post_learning_exclusion")
        assert cur.fetchone()[0] == 5

        _alembic(url, "head")
        cur.execute("SELECT name FROM age_tag ORDER BY name")
        assert [r[0] for r in cur.fetchall()] == ["loli"]
        cur.execute("SELECT post_id FROM post_learning_exclusion ORDER BY 1")
        assert [r[0] for r in cur.fetchall()] == [1, 2, 3]                      # randoseru's posts returned
        # a post already asked is not drawn again
        cur.execute("SELECT set_config('kura.age_write', 'on', false)")
        cur.execute("""INSERT INTO "user"(id, name, rank, creation_time, avatar_style, version, password_revision)
                       VALUES (77, 'sampler', 'regular', now(), 'gravatar', 1, 0) ON CONFLICT DO NOTHING""")
        cur.execute("INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
                    "VALUES (2, 'age_tag_sample', '{\"tag\": \"loli\"}', '', 77, 'token')")
        rows, _seed = sampler.plan(c, per_tag=20, seed="t")
        drawn = {name: ids for name, _id, ids, _n in rows}
        assert sorted(drawn["loli"]) == [1, 3]                                  # 2 has an open question
        # the owner answers the sampled post: the precision view counts it
        cur.execute("INSERT INTO kura_owner(user_id, note) VALUES (77, 'test owner') ON CONFLICT DO NOTHING")
        cur.execute("SELECT age_answer_record(2, 'not_child', NULL, 77, 'session', '')")
        cur.execute("SELECT tag, sample_child, sample_not_child, precision, precision_low, precision_high, tagged_posts "
                    "FROM age_tag_precision")
        tag, child, not_child, precision, low, high, tagged = cur.fetchone()
        assert (tag, child, not_child, float(precision), float(low), tagged) == ("loli", 0, 1, 0.0, 0.0, 3)
        assert 0.7 < float(high) < 0.85                                         # one answer says little (Wilson)
        c.close()
