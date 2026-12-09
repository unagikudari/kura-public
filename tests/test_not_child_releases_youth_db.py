"""0270 (#293): the owner's not_child releases a post from an age tag's learning exclusion — and only that: a child answer,
the opt-out tag and an excluded pool keep it out; a retracted not_child puts it back; the tags are never touched."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def test_not_child_outranks_an_age_tag_only():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()

        def excluded():
            cur.execute("SELECT post_id FROM post_learning_exclusion ORDER BY 1"); return [r[0] for r in cur.fetchall()]

        cur.execute("SELECT id FROM tag_category WHERE name = 'general'"); general = cur.fetchone()[0]
        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,4) i""")
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,{general},now(),1),(902,{general},now(),1)")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'loli',0),(902,'tagger-training-exclude',0)")
        cur.execute("INSERT INTO age_tag(tag_id, name, note) VALUES (901, 'loli', 'test')")      # its trigger excludes
        cur.execute("INSERT INTO tag_policy(tag_id, exclude_from_learning, note) VALUES (902, true, 'opt-out') "
                    "ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true")
        cur.execute("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901),(2,901),(3,901),(3,902)")
        assert excluded() == [1, 2, 3]
        cur.execute("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
            VALUES (91,'owner-test','administrator',now(),'gravatar',1,0)""")
        cur.execute("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')")

        cur.execute("SELECT age_answer_record(1, 'not_child', NULL, 91, 'session', '')")
        cur.execute("SELECT age_answer_record(2, 'child', NULL, 91, 'session', '')")
        cur.execute("SELECT age_answer_record(3, 'not_child', NULL, 91, 'session', '')")
        assert excluded() == [2, 3]          # 1 released; 2 is a child; 3 keeps the opt-out tag
        cur.execute("SELECT count(*) FROM post_tag WHERE tag_id = 901")
        assert cur.fetchone()[0] == 3        # the tags stay

        cur.execute("SELECT id FROM age_answer WHERE post_id = 1")
        cur.execute("SELECT age_answer_retract(%s, 91)", (cur.fetchone()[0],))
        assert excluded() == [1, 2, 3]       # the not_child taken back: the age tag counts again
        c.close()
