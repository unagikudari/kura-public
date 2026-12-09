"""0286 (#256 b): per pool and counted category, its posts and how many lack the category — refreshed from 0254's counts."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402

spec = importlib.util.spec_from_file_location("pcg", Path(ROOT) / "scripts/pool_category_gap_refresh.py")
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_the_gap_counts_the_posts_without_the_category_and_follows_the_pools():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        dsn = f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}"
        c = psycopg2.connect(dsn)
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT category_id FROM post_category_count_category ORDER BY 1")
        cats = [r[0] for r in cur.fetchall()]
        assert cats, "0254 declares the counted categories"
        cat = cats[0]
        cur.execute("INSERT INTO pool (id, category_id, creation_time, version) "
                    "SELECT 71, id, now(), 1 FROM pool_category ORDER BY id LIMIT 1")
        for pid in (1, 2, 3):
            cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                           VALUES (%s,1,now(),'safe','image',%s,10,'ok','','image/png')""", (pid, f"c{pid}"))
            cur.execute("INSERT INTO pool_post (pool_id, post_id, ord) VALUES (71, %s, %s)", (pid, pid))
        cur.execute("DELETE FROM post_category_count WHERE post_id IN (1, 2, 3)")
        cur.execute("INSERT INTO post_category_count (post_id, category_id, n) VALUES (1, %s, 1)", (cat,))

        cur.execute(G.UPSERT, {"cat": cat})
        cur.execute(G.GONE, {"cat": cat})
        cur.execute("SELECT posts, missing FROM pool_category_gap WHERE category_id = %s AND pool_id = 71", (cat,))
        assert cur.fetchone() == (3, 2)
        cur.execute("INSERT INTO post_category_count (post_id, category_id, n) VALUES (2, %s, 1)", (cat,))
        cur.execute(G.UPSERT, {"cat": cat})
        cur.execute("SELECT posts, missing FROM pool_category_gap WHERE category_id = %s AND pool_id = 71", (cat,))
        assert cur.fetchone() == (3, 1)
        cur.execute("DELETE FROM pool_post WHERE pool_id = 71")
        cur.execute(G.GONE, {"cat": cat})
        cur.execute("SELECT count(*) FROM pool_category_gap WHERE pool_id = 71")
        assert cur.fetchone() == (0,)                               # a pool that is gone leaves
        c.close()
