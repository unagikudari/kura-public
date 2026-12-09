"""0293 (#62/#532): a tag with enough labels whose held-out failed is listed by the quality it lacks — 'positive' when
precision failed (the head cannot separate it), 'recall' when only recall did (its threshold) — with the numbers."""
from __future__ import annotations

import json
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


def test_quality_needs_and_their_numbers():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (21,{general},now(),1),(22,{general},now(),1),(23,{general},now(),1)")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (21,'mosaic',0),(22,'condom',0),(23,'plain',0)")
        cur.execute("SET session_replication_role = replica")      # governed tables: the fixture writes them directly
        cur.execute("INSERT INTO tagger_candidate_state_pass (checked_at, min_gt_positive, min_gt_negative, min_gt_labels) "
                    "VALUES (now() - interval '1 hour', 20, 50, 10) ON CONFLICT (id) DO UPDATE SET checked_at = EXCLUDED.checked_at")
        for tag_id, tag in ((21, "mosaic"), (22, "condom"), (23, "plain")):
            cur.execute("""INSERT INTO tagger_candidate_state (tag, tag_id, disposition, reason, detail, decided_at, last_checked_at)
                           VALUES (%s, %s, 'held', 'insufficient_gt', %s, now(), now())""",
                        (tag, tag_id, json.dumps({"gt_pos": 500, "gt_neg": 500})))
        def reg(tag_id, tag, reasons, heldout):
            cur.execute("""INSERT INTO tagger_registration_request (tag, tag_id, source_host, artifact_ref, artifact_sha256,
                               status, metrics) VALUES (%s, %s, 'node', 'ref', %s, 'rejected', %s)""",
                        (tag, tag_id, "a" * 64, json.dumps({"serving_qualification": {
                            "quality_floor": {"passed": False, "reasons": reasons}, "heldout": heldout}})))
        reg(21, "mosaic", ["recall"], {"tp": 135, "fn": 75, "recall": 0.64, "precision": 0.99, "auc": 0.97})
        reg(22, "condom", ["precision", "recall"], {"tp": 7, "fn": 13, "recall": 0.35, "precision": 0.30, "auc": 0.80})
        cur.execute("SET session_replication_role = origin")
        cur.execute("SELECT tag, need, deficit, quality->>'heldout_positives', quality->>'auc' FROM tagger_review_need "
                    "WHERE tag IN ('mosaic', 'condom', 'plain') ORDER BY tag")
        assert cur.fetchall() == [("condom", "positive", None, "20", "0.8"),
                                  ("mosaic", "recall", None, "210", "0.97"),
                                  ("plain", "split", None, None, None)]          # no registration: as before
        c.close()
