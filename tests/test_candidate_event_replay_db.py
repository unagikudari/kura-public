"""0264 (#295 step 1): every candidate's status is its latest event's to_status — for the rows that existed before (one
baseline event each) and for every later insert and status change, whichever path made it."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402

REPLAY_MISMATCH = """
SELECT count(*) FROM public.tagger_head_candidate c
LEFT JOIN LATERAL (SELECT e.to_status FROM public.tagger_candidate_event e WHERE e.candidate_id = c.id
                   ORDER BY e.seq DESC LIMIT 1) last ON true
WHERE last.to_status IS DISTINCT FROM c.status"""


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_status_is_rebuilt_from_events():
    import sqlalchemy as sa

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0263")
        eng = sa.create_engine(url.replace("+asyncpg", "+psycopg2"))

        def gov(q, **p):   # the candidate table admits only the governed role
            with eng.begin() as c:
                c.execute(sa.text('SET LOCAL ROLE "kura_reconciler"'))
                return c.execute(sa.text(q), p)

        def one(q):
            with eng.begin() as c:
                return c.execute(sa.text(q)).scalar()

        general = one("SELECT id FROM tag_category WHERE name = 'general'")
        with eng.begin() as c:
            c.execute(sa.text(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 "
                              "FROM generate_series(901,903) i"))
            c.execute(sa.text("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'t_a',0),(902,'t_b',0),(903,'t_c',0)"))
        # before the migration: rows in every status, two on one tag
        gov("""INSERT INTO tagger_head_candidate (tag, tag_id, reason, status, added_by, hold_reason_class) VALUES
               ('t_a', 901, 'r', 'candidate', 'x', NULL), ('t_a', 901, 'r', 'dismissed', 'x', NULL),
               ('t_b', 902, 'r', 'held', 'x', 'insufficient_gt')""")

        _alembic(url, "head")
        assert one(REPLAY_MISMATCH) == 0
        assert one("SELECT count(*) FROM tagger_candidate_event WHERE kind = 'baseline'") == 3

        gov("INSERT INTO tagger_head_candidate (tag, tag_id, reason, added_by) VALUES ('t_c', 903, 'r', 'x')")
        gov("UPDATE tagger_head_candidate SET status = 'held', hold_reason_class = 'prevalence_ceiling' WHERE tag = 't_c'")
        gov("UPDATE tagger_head_candidate SET status = 'candidate', hold_reason_class = NULL WHERE tag = 't_b'")
        gov("UPDATE tagger_head_candidate SET status = 'promoted' WHERE tag = 't_a' AND status = 'candidate'")
        gov("UPDATE tagger_head_candidate SET status = 'candidate' WHERE tag = 't_a' AND status = 'promoted'")
        gov("UPDATE tagger_head_candidate SET reason = 'no status change' WHERE tag = 't_c'")
        assert one(REPLAY_MISMATCH) == 0
        kinds = [r[0] for r in eng.connect().execute(sa.text(
            "SELECT kind FROM tagger_candidate_event WHERE candidate_id IS NOT NULL AND kind <> 'baseline' ORDER BY seq"))]
        assert kinds == ["added", "held", "released", "promoted", "reopened"]
        eng.dispose()
