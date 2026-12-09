"""#589 (the lead 12-07): which teacher posts count as age-scored, which are requeued once, and the gate's marker.
Scored = an age_score_pass row (0297), an age_tag_score row, a requeue here and done since, or — until the provisional
date — created after the age heads began and done. Never only created."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402

spec = importlib.util.spec_from_file_location("tas", Path(ROOT) / "scripts/teacher_age_score.py")
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)


def _alembic(url):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_scored_requeued_and_marked():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url)
        conn = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        conn.autocommit = True
        cur = conn.cursor()
        # 1 has a pass row; 2 an over-threshold score; 3 old and done, never scored; 4 new and done; 5 new, pending;
        # 6 old, done, requeued here before (and done since)
        for pid, created in ((1, "2026-11-01"), (2, "2026-11-01"), (3, "2026-11-01"), (4, "2026-12-07"),
                             (5, "2026-12-07"), (6, "2026-11-01")):
            cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                           VALUES (%s,1,%s,'safe','image',%s,10,'ok','','image/png')""", (pid, created, f"c{pid}"))
            cur.execute("INSERT INTO post_tagging_work (post_id, status, priority) VALUES (%s, %s, 0) "
                        "ON CONFLICT (post_id) DO UPDATE SET status = EXCLUDED.status",   # a post's trigger made the row
                        (pid, "pending" if pid == 5 else "done"))
        cur.execute("INSERT INTO age_score_pass (post_id, release_id) VALUES (1, 15)")
        cur.execute("INSERT INTO tag_category (name, color, \"default\", \"order\", version) VALUES ('meta','x',false,9,1) "
                    "ON CONFLICT DO NOTHING")
        cur.execute("SELECT id FROM tag_category ORDER BY id LIMIT 1")
        cat = cur.fetchone()[0]
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (900,{cat},now(),1)")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (900,'shota',0)")
        cur.execute("INSERT INTO age_tag (tag_id, name, note) VALUES (900, 'shota', 'fixture') ON CONFLICT DO NOTHING")
        cur.execute("INSERT INTO age_tag_score (post_id, tag_id, score, threshold, release_id, host) "
                    "VALUES (2, 900, 0.9, 0.5, 15, 'node-b')")
        cur.execute("SET session_replication_role = replica")
        cur.execute("INSERT INTO tagger_operation (idempotency_key, scope, target_id, operation_type, fencing_token, "
                    "requested_by, result) VALUES ('k6', 'backlog-sweep', '6', %s, 1, 'kura', 'requeued')", (T.OPERATION,))
        cur.execute("SET session_replication_role = origin")
        params = {"ids": [1, 2, 3, 4, 5, 6], "pools": [], "op": T.OPERATION, "until": "2099-01-01 00:00:00+00",
                  "since": T.AGE_HEADS_SINCE}
        cur.execute(T.TO_REQUEUE.replace(":ids", "%(ids)s").replace(":pools", "%(pools)s").replace(":op", "%(op)s")
                    .replace(":until", "%(until)s").replace(":since", "%(since)s"), params)
        assert [r[0] for r in cur.fetchall()] == [3]                    # only the old, never-scored one
        cur.execute(T.MARKER.replace(":ids", "%(ids)s").replace(":pools", "%(pools)s").replace(":op", "%(op)s")
                    .replace(":until", "%(until)s").replace(":since", "%(since)s"), params)
        marked = {r[0]: list(r[3]) for r in cur.fetchall()}
        assert marked == {1: [], 2: ["shota"], 4: [], 6: []}             # 5 is only created, 3 never scored
        params["until"] = "2000-01-01 00:00:00+00"                       # after the provisional date
        cur.execute(T.MARKER.replace(":ids", "%(ids)s").replace(":pools", "%(pools)s").replace(":op", "%(op)s")
                    .replace(":until", "%(until)s").replace(":since", "%(since)s"), params)
        assert sorted(r[0] for r in cur.fetchall()) == [1, 2, 6]
        conn.close()
