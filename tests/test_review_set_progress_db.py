"""0287 (#488 step 2): a review set's answered count is kept when answers are written; two answers to one set from two
connections at once are both counted (the lead 12-06: the recount takes the set's row FOR UPDATE first)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402

import hashlib

DOC = b"{}"
Q = hashlib.sha256(DOC).hexdigest()             # the set's id is its document's digest


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _event(cur, post):
    cur.execute("""INSERT INTO tagger_human_review_event (actor_id, actor_name, request_id, request_sha256,
                       queue_sha256, post_id, decision, source_context)
                   VALUES (1, 'owner', %s, %s, %s, %s, 'absent', '{}')""",
                (str(uuid.uuid4()), "b" * 64, Q, post))


def test_two_answers_at_once_are_both_counted_and_a_set_completes_once():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        dsn = f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}"
        setup = psycopg2.connect(dsn)
        setup.autocommit = True
        cur = setup.cursor()
        # the set and its members are made as the registry makes them, its consistency checks aside (a fixture)
        cur.execute("SET session_replication_role = replica")
        cur.execute("INSERT INTO tag(id,category_id,creation_time,version) "
                    "SELECT 9001, id, now(), 1 FROM tag_category ORDER BY id LIMIT 1")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (9001,'fixture_tag',0)")
        for pid in (1, 2, 3):
            cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                           VALUES (%s,1,now(),'safe','image',%s,10,'ok','','image/png')""", (pid, f"c{pid}"))
        cur.execute("""INSERT INTO tagger_review_set (queue_sha256, document, tag_id, purpose, frame_sha256, created_at,
                           schema_version, frozen_tag_name, origin, lane, review_kind, adjudication, provenance_kind)
                       VALUES (%s, %s, 9001, 'historical_label_recheck', %s, now(), 2, 'fixture_tag',
                               'lifecycle', 'lifecycle', 'recheck', false, 'overassigned_recheck')""", (Q, DOC, "c" * 64))
        for i, pid in enumerate((1, 2, 3)):
            cur.execute("INSERT INTO tagger_review_set_member (queue_sha256, post_id, ordinal) VALUES (%s, %s, %s)",
                        (Q, pid, i))
        cur.execute("SET session_replication_role = origin")
        # the GT state trigger already makes answers to one tag wait for each other; turned off here so the test proves
        # that the progress recount's own row lock is enough
        cur.execute("ALTER TABLE tagger_human_review_event DISABLE TRIGGER tagger_gt_state_ins")

        _event(cur, 3)                                     # one answer first: the set's row exists from here on
        cur.execute("SELECT members, answered, open FROM tagger_review_set_progress WHERE queue_sha256 = %s", (Q,))
        assert cur.fetchone() == (3, 1, True)

        # two answers at once: without the row lock, B counts with a snapshot taken before A commits and writes 2
        a, b = psycopg2.connect(dsn), psycopg2.connect(dsn)
        ca, cb = a.cursor(), b.cursor()
        _event(ca, 1)                                      # A answers post 1 and holds its transaction open
        done = threading.Event()

        def answer_b():
            _event(cb, 2)                                  # B answers post 2: its recount waits for A's row lock
            b.commit()
            done.set()
        t = threading.Thread(target=answer_b)
        t.start()
        t.join(1.0)
        assert not done.is_set(), "B's recount must wait for A"
        a.commit()
        t.join(10)
        assert done.is_set()
        cur.execute("SELECT members, answered, completed_at IS NOT NULL, open FROM tagger_review_set_progress "
                    "WHERE queue_sha256 = %s", (Q,))
        assert cur.fetchone() == (3, 3, True, False)       # both counted: the set is complete and no longer open

        _event(cur, 2)                                     # a later answer replaces post 2's: the count stays
        cur.execute("SELECT public.tagger_review_set_progress_refresh(ARRAY[%s])", (Q,))
        cur.execute("SELECT answered, open FROM tagger_review_set_progress WHERE queue_sha256 = %s", (Q,))
        assert cur.fetchone() == (3, False)
        from api.services.dashboard_stats import REVIEW_PROGRESS_DRIFT
        cur.execute(REVIEW_PROGRESS_DRIFT)
        assert cur.fetchone() == (0,)                      # the daily check: kept counts equal a recount
        cur.execute("UPDATE tagger_review_set_progress SET answered = 1 WHERE queue_sha256 = %s", (Q,))
        cur.execute(REVIEW_PROGRESS_DRIFT)
        assert cur.fetchone() == (1,)                      # a difference is found (and the health turns red)
        for c in (a, b, setup):
            c.close()
