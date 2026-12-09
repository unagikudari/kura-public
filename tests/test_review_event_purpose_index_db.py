"""0291 (#501): the evaluation-answer read can use the index on the events' queue purpose (no JSON parse per event)."""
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


def test_the_evaluation_audits_read_uses_the_index():
    import psycopg2
    from api.tagger_core.post_exclusion import EVALUATION_AUDITS
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_review_event_queue_purpose'")
        (definition,) = cur.fetchone()
        assert "queue,purpose" in definition and "audit_id IS NOT NULL" in definition
        cur.execute("SET enable_seqscan = off")
        cur.execute("EXPLAIN " + EVALUATION_AUDITS)
        plan = "\n".join(r[0] for r in cur.fetchall())
        assert "ix_review_event_queue_purpose" in plan, plan
        c.close()
