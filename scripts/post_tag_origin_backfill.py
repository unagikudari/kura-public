#!/usr/bin/env python3
"""Fill post_tag.origin for the rows that existed before 0240 (owner 12-05, #173 (A)) — from post_tag_audit only,
never guessed: the latest audit row that added the tag to the post decides — a person's ('human') or the tagger's
completion (source 'auto_tag' → 'tagger', with its release). A tag no such row added stays 'unknown' (imports before
the audit, scripts, legacy backfills).

Batches of post ids, each its own short transaction, with a pause between (post_tag is written all day and published
to the replica). Before each batch it waits while the replica's replay lag is over --max-lag seconds (kuralead 12-05:
one minute); a batch that cannot get its row locks within 2 s is tried again after a pause. Without --apply it only counts what it would set, per origin, over the range.

  scripts/post_tag_origin_backfill.py [--from ID] [--to ID] [--batch 2000] [--pause 0.2] [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

ADDS = """
WITH adds AS (
    SELECT DISTINCT ON (a.post_id, u.name) a.post_id, u.name, a.actor_type, a.source, a.release_id, a.id
      FROM post_tag_audit a CROSS JOIN LATERAL unnest(a.added_tags) AS u(name)
     WHERE a.post_id BETWEEN :lo AND :hi
     ORDER BY a.post_id, u.name, a.id DESC
), decided AS (
    SELECT adds.post_id, tn.tag_id,
           CASE WHEN adds.actor_type = 'human' THEN 'human' ELSE 'tagger' END AS origin,
           CASE WHEN adds.actor_type = 'human' THEN 'audit:' || adds.id
                ELSE coalesce('release:' || adds.release_id, 'audit:' || adds.id) END AS origin_ref
      FROM adds JOIN tag_name tn ON tn.name = adds.name
     WHERE adds.actor_type = 'human' OR adds.source = 'auto_tag'
)
"""
LAG = "SELECT max(extract(epoch FROM replay_lag)) FROM pg_stat_replication"
COUNT = ADDS + """SELECT d.origin, count(*) FROM decided d JOIN post_tag pt ON pt.post_id = d.post_id AND pt.tag_id = d.tag_id
WHERE pt.origin = 'unknown' GROUP BY 1"""
APPLY = ADDS + """UPDATE post_tag pt SET origin = d.origin, origin_ref = d.origin_ref,
       origin_unit = CASE WHEN d.origin = 'tagger' THEN 'page' ELSE pt.origin_unit END
  FROM decided d WHERE pt.post_id = d.post_id AND pt.tag_id = d.tag_id AND pt.origin = 'unknown'
RETURNING d.origin"""


async def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--from", dest="lo", type=int)
    ap.add_argument("--to", dest="hi", type=int)
    ap.add_argument("--batch", type=int, default=2000)
    ap.add_argument("--pause", type=float, default=0.2)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-lag", type=float, default=60.0)
    args = ap.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    async with async_session() as db:
        lo, hi = (await db.execute(text("SELECT min(id), max(id) FROM post"))).one()
    lo, hi = args.lo or lo, args.hi or hi
    totals, started, waited, retried = {}, time.monotonic(), 0.0, 0
    for start in range(lo, hi + 1, args.batch):
        end = min(start + args.batch - 1, hi)
        if args.apply:
            while True:   # the replica first (kuralead 12-05)
                async with async_session() as db:
                    lag = (await db.execute(text(LAG))).scalar()
                if lag is None or lag <= args.max_lag:
                    break
                waited += 10
                await asyncio.sleep(10)
        for attempt in range(30):
            try:
                async with async_session() as db:
                    await db.execute(text("SET LOCAL lock_timeout = '2s'"))
                    if args.apply:
                        rows = (await db.execute(text(APPLY), {"lo": start, "hi": end})).scalars().all()
                        await db.commit()
                        for o in rows:
                            totals[o] = totals.get(o, 0) + 1
                    else:
                        await db.execute(text("SET TRANSACTION READ ONLY"))
                        for o, n in (await db.execute(text(COUNT), {"lo": start, "hi": end})).all():
                            totals[o] = totals.get(o, 0) + n
                break
            except Exception as exc:  # noqa: BLE001 - only a lock timeout is retried
                if "lock" not in str(exc).lower() and "ロック" not in str(exc):
                    raise
                retried += 1
                await asyncio.sleep(1 + attempt * 0.5)
        else:
            raise SystemExit(f"posts {start}-{end}: no row locks after 30 tries")
        if args.apply and args.pause:
            await asyncio.sleep(args.pause)
    print(json.dumps({"apply": args.apply, "posts": [lo, hi], "set": totals, "waited_for_replica_s": waited,
                      "lock_retries": retried, "seconds": round(time.monotonic() - started, 1)}))


if __name__ == "__main__":
    from ops.install.node_files import node_file  # kura #91: api/env from the main checkout, also from a worktree
    _env = node_file("api/env")
    for line in _env.read_text().splitlines() if _env.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
    asyncio.run(main())
