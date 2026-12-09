"""#342 step 4: the owner's age answers become GT for the age tags — not_child a negative for the age tags the post
carries, child a positive for `child` only, a person's pin first, and a changed answer takes its rows back."""
from __future__ import annotations

import os
import subprocess
import sys
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_answers_derive_gt_and_a_pin_wins():
    import psycopg2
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
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,4) i""")
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 FROM generate_series(901,904) i")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'loli',0),(902,'child',0),(903,'shota',0),(904,'aged_down',0)")
        cur.execute("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901),(1,903),(1,904),(2,901),(3,902)")
        _alembic(url, "head")
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'kura_reconciler'")
        if cur.fetchone() is None:
            cur.execute("CREATE ROLE kura_reconciler")
        cur.execute("INSERT INTO tagger_allowed_executor (db_role, scope) SELECT session_user, 'gt-sync' "
                    "WHERE NOT EXISTS (SELECT 1 FROM tagger_allowed_executor WHERE db_role = session_user AND scope = 'gt-sync')")
        sql = (ROOT / "scripts/sql/age_answer_gt.sql").read_text().replace("\\set ON_ERROR_STOP 1", "")
        cur.execute(sql)
        cur.execute("SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE proname = 'tagger_governed_sync_gt_from_age_answers'")
        assert cur.fetchone() == ("kura_reconciler",)
        # the owner's answers: 1 and 2 not_child, 3 child; a person pinned shota on post 1
        cur.execute("SELECT set_config('kura.age_write', 'on', false)")
        cur.execute("""INSERT INTO "user"(id, name, rank, creation_time, avatar_style, version, password_revision)
                       VALUES (77, 'owner', 'administrator', now(), 'gravatar', 1, 0) ON CONFLICT DO NOTHING""")
        cur.execute("INSERT INTO kura_owner(user_id, note) VALUES (77, 'test owner') ON CONFLICT DO NOTHING")
        for post, answer in ((1, "not_child"), (2, "not_child"), (3, "child")):
            cur.execute("SELECT age_answer_record(%s, %s, NULL, 77, 'session', '')", (post, answer))
        cur.execute("INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) VALUES (1, 903, 'present', 'person')")
        cur.execute("SELECT tagger_governed_sync_gt_from_age_answers()")
        cur.execute("SELECT post_id, tag, verdict FROM tagger_gt_label WHERE derived_from = 'owner_age_answer' ORDER BY 1, 2")
        # aged_down on post 1 is not a negative: drawn younger than canon is not a child (the lead 12-07, 0289)
        assert cur.fetchall() == [(1, "loli", "negative"), (2, "loli", "negative"), (3, "child", "positive")]
        cur.execute("SELECT name FROM age_tag WHERE NOT implies_child")
        assert cur.fetchall() == [("aged_down",)]
        # the answer for post 2 is retracted: its row goes
        cur.execute("SELECT id FROM age_answer WHERE post_id = 2")
        cur.execute("SELECT age_answer_retract(%s, 77)", (cur.fetchone()[0],))
        cur.execute("SELECT tagger_governed_sync_gt_from_age_answers()")
        cur.execute("SELECT post_id FROM tagger_gt_label WHERE derived_from = 'owner_age_answer' ORDER BY 1")
        assert [r[0] for r in cur.fetchall()] == [1, 3]
        c.close()
