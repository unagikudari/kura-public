#!/usr/bin/env python3
"""Refresh pool_category_gap (0286): per pool and counted category, its posts and how many lack the category.

One statement per category from pool_post and post_category_count (0254), upserted, and the rows of pools that no
longer exist removed; a timer runs it (kura-pool-category-gap.timer). Nothing is read from post_tag, and no trigger is
added: the readers are work lists that may be minutes old (docs/notes/pool-category-gap.md).

  pool_category_gap_refresh.py            # refresh every counted category
  pool_category_gap_refresh.py --dry-run  # time it, roll back
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

UPSERT = """
INSERT INTO pool_category_gap (category_id, pool_id, posts, missing, refreshed_at)
SELECT %(cat)s, pp.pool_id, count(*),
       count(*) FILTER (WHERE coalesce(c.n, 0) = 0), now()
FROM pool_post pp
LEFT JOIN post_category_count c ON c.post_id = pp.post_id AND c.category_id = %(cat)s
GROUP BY pp.pool_id
ON CONFLICT (category_id, pool_id) DO UPDATE
   SET posts = EXCLUDED.posts, missing = EXCLUDED.missing, refreshed_at = EXCLUDED.refreshed_at
 WHERE (pool_category_gap.posts, pool_category_gap.missing) IS DISTINCT FROM (EXCLUDED.posts, EXCLUDED.missing)"""
GONE = """
DELETE FROM pool_category_gap g WHERE g.category_id = %(cat)s
  AND NOT EXISTS (SELECT 1 FROM pool_post pp WHERE pp.pool_id = g.pool_id)"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))
    started = time.monotonic()
    out = {}
    with conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '300s'")
        cur.execute("SELECT category_id FROM post_category_count_category ORDER BY 1")
        for (cat,) in cur.fetchall():
            cur.execute(UPSERT, {"cat": cat})
            changed = cur.rowcount
            cur.execute(GONE, {"cat": cat})
            out[str(cat)] = {"changed": changed, "removed": cur.rowcount}
        cur.execute("SELECT count(*) FROM pool_category_gap")
        pools = cur.fetchone()[0]
        seconds = round(time.monotonic() - started, 2)
        cur.execute("""INSERT INTO pool_category_gap_pass (id, completed_at, pools, seconds) VALUES (true, now(), %s, %s)
                       ON CONFLICT (id) DO UPDATE SET completed_at = now(), pools = EXCLUDED.pools,
                                                      seconds = EXCLUDED.seconds""", (pools, seconds))
        if args.dry_run:
            conn.rollback()
    conn.close()
    print(json.dumps({"dry_run": args.dry_run, "rows": pools, "seconds": seconds, "by_category": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
