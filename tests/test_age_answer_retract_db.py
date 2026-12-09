"""0269 (#344): the owner corrects an answer by answering again (the latest wins) and takes one back with
age_answer_retract — the answer stops counting and the questions it closed wait again; nobody else can retract."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def test_correct_then_retract_reopens_the_question():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        def migrate(target):
            run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                                 env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                                 capture_output=True, text=True, timeout=900)
            assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        migrate("0268")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()

        def one(q, *a):
            cur.execute(q, a); return cur.fetchone()[0]

        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            VALUES (1,1,now(),'safe','image','c1',10,'ok','','image/png')""")
        cur.execute("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision) VALUES
            (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0)""")
        cur.execute("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')")
        # before 0269: a post whose question an earlier not_child answer closed — the backfill has a row to fill
        cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            VALUES (2,1,now(),'safe','image','c2',10,'ok','','image/png')""")
        cur.execute("SELECT set_config('kura.age_write', 'on', false)")
        cur.execute("INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
                    "VALUES (2, 'age_doubt', '{\"kind\": \"face\"}', '', 92, 'token') RETURNING id")
        old_q = cur.fetchone()[0]
        cur.execute("SELECT set_config('kura.age_write', 'off', false)")
        old_answer = one("SELECT age_answer_record(2, 'not_child', NULL, 91, 'session', '')")
        migrate("head")
        assert one("SELECT closed_by_answer_id FROM age_question WHERE id = %s", old_q) == old_answer   # backfilled

        cur.execute("SELECT set_config('kura.age_write', 'on', false)")
        cur.execute("INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
                    "VALUES (1, 'age_doubt', '{\"kind\": \"face\"}', '', 92, 'token') RETURNING id")
        qid = cur.fetchone()[0]
        cur.execute("SELECT set_config('kura.age_write', 'off', false)")
        assert one("SELECT state FROM age_state WHERE post_id = 1") == "pending"

        first = one("SELECT age_answer_record(1, 'not_child', %s, 91, 'session', '')", qid)
        assert one("SELECT state FROM age_state WHERE post_id = 1") == "not_child"
        assert one("SELECT closed_by_answer_id FROM age_question WHERE id = %s", qid) == first   # which answer closed it

        second = one("SELECT age_answer_record(1, 'child', NULL, 91, 'session', 'corrected')")       # a correction
        assert one("SELECT state FROM age_state WHERE post_id = 1") == "child"

        with pytest.raises(psycopg2.Error) as denied:
            cur.execute("SELECT age_answer_retract(%s, 92)", (second,))
        assert denied.value.pgcode == "42501"

        assert one("SELECT age_answer_retract(%s, 91)", second) == 0       # the correction closed nothing
        assert one("SELECT state FROM age_state WHERE post_id = 1") == "not_child"                # back to the first
        assert one("SELECT age_answer_retract(%s, 91)", first) == 1        # the first closed the question
        assert one("SELECT withdrawn_at IS NULL FROM age_question WHERE id = %s", qid) is True
        assert one("SELECT state FROM age_state WHERE post_id = 1") == "pending"                  # waiting again
        with pytest.raises(psycopg2.Error):
            cur.execute("SELECT age_answer_retract(%s, 91)", (first,))     # not twice
        c.close()
