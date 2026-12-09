#!/usr/bin/env python3
"""Keep similar_cluster (0248, #253) equal to grouping the displayable posts by perceptual hash.

    scripts/similar_cluster_refresh.py            recount the hashes queued in similar_cluster_dirty (every few minutes)
    scripts/similar_cluster_refresh.py --full     recount every hash (daily; the first run fills the table): censor
                                                  tags and the detector's training set change without touching post

A cluster is two or more posts with status 'ok' sharing a perceptual hash; which of them a viewer may see is decided
when /api/similar reads (pool visibility changes without touching post). change_pct — how much the first two
thumbnails differ — is computed when a cluster's first two members change, not per page.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BATCH = 2000

GROUP = """
SELECT p.perceptual_hash AS h, array_agg(p.id ORDER BY p.id) AS ids, count(*)::int AS n, max(p.id) AS mx,
       bool_or(EXISTS (SELECT 1 FROM post_tag pt WHERE pt.post_id = p.id AND pt.tag_id = ANY(:cids))) AS cen,
       bool_or(NOT EXISTS (SELECT 1 FROM post_tag pt WHERE pt.post_id = p.id AND pt.tag_id = ANY(:cids))) AS unc,
       bool_or(EXISTS (SELECT 1 FROM censor_trained_post tr WHERE tr.post_id = p.id)) AS trained
FROM post p
WHERE p.perceptual_hash IS NOT NULL AND p.status = 'ok' {only}
GROUP BY p.perceptual_hash HAVING count(*) >= 2"""


async def _censor_tag_ids(db) -> list[int]:
    from sqlalchemy import text
    from api.routers.similar import CENSOR_TAGS
    return [r[0] for r in await db.execute(text("SELECT tag_id FROM tag_name WHERE name = ANY(:n)"),
                                           {"n": list(CENSOR_TAGS)})]


async def _apply(db, groups, hashes: list[bytes] | None) -> dict:
    """Upsert the groups; drop clusters among `hashes` (all, when None) that no longer group."""
    from sqlalchemy import text
    from api.routers.similar import _change_pct
    keep = [bytes(g["h"]) for g in groups]
    old = {bytes(r[0]): list(r[1]) for r in await db.execute(text(
        "SELECT perceptual_hash, members FROM similar_cluster WHERE perceptual_hash = ANY(:hs)"), {"hs": keep})}
    firsts = {pid for g in groups if old.get(bytes(g["h"]), [])[:2] != list(g["ids"])[:2] for pid in g["ids"][:2]}
    thumbs = {r[0]: bytes(r[1]) for r in await db.execute(text(
        "SELECT id, thumbnail FROM post WHERE id = ANY(:ids) AND thumbnail IS NOT NULL"), {"ids": list(firsts)})}
    changed = 0
    for g in groups:
        h, ids = bytes(g["h"]), list(g["ids"])
        recompute = old.get(h, [])[:2] != ids[:2]
        pct = None
        if recompute and len(ids) >= 2 and ids[0] in thumbs and ids[1] in thumbs:
            pct = await asyncio.get_running_loop().run_in_executor(None, _change_pct, thumbs[ids[0]], thumbs[ids[1]])
        await db.execute(text("""
            INSERT INTO similar_cluster AS c (perceptual_hash, members, n, max_post_id, has_censored, has_uncensored,
                                              trained, change_pct, refreshed_at)
            VALUES (:h, :ids, :n, :mx, :cen, :unc, :tr, :pct, now())
            ON CONFLICT (perceptual_hash) DO UPDATE SET members = EXCLUDED.members, n = EXCLUDED.n,
                max_post_id = EXCLUDED.max_post_id, has_censored = EXCLUDED.has_censored,
                has_uncensored = EXCLUDED.has_uncensored, trained = EXCLUDED.trained,
                change_pct = CASE WHEN :recompute THEN EXCLUDED.change_pct ELSE c.change_pct END, refreshed_at = now()
            WHERE (c.members, c.has_censored, c.has_uncensored, c.trained)
                  IS DISTINCT FROM (EXCLUDED.members, EXCLUDED.has_censored, EXCLUDED.has_uncensored, EXCLUDED.trained)"""),
            {"h": h, "ids": ids, "n": g["n"], "mx": g["mx"], "cen": g["cen"], "unc": g["unc"], "tr": g["trained"],
             "pct": pct, "recompute": recompute})
        changed += 1 if (h not in old or recompute) else 0
    if hashes is None:
        gone = (await db.execute(text(
            "DELETE FROM similar_cluster WHERE perceptual_hash <> ALL(:keep) RETURNING 1"), {"keep": keep})).all()
    else:
        drop = [h for h in hashes if h not in set(keep)]
        gone = (await db.execute(text(
            "DELETE FROM similar_cluster WHERE perceptual_hash = ANY(:d) RETURNING 1"), {"d": drop})).all()
    return {"groups": len(groups), "new_or_reordered": changed, "dropped": len(gone)}


async def incremental(db, batch: int = BATCH) -> dict:
    from sqlalchemy import text
    cids = await _censor_tag_ids(db)
    total = {"hashes": 0, "groups": 0, "new_or_reordered": 0, "dropped": 0}
    while True:
        hashes = [bytes(r[0]) for r in await db.execute(text("""
            DELETE FROM similar_cluster_dirty WHERE perceptual_hash IN (
                SELECT perceptual_hash FROM similar_cluster_dirty ORDER BY at LIMIT :n FOR UPDATE SKIP LOCKED)
            RETURNING perceptual_hash"""), {"n": batch})]
        if not hashes:
            return total
        groups = (await db.execute(text(GROUP.format(only="AND p.perceptual_hash = ANY(:hs)")),
                                   {"hs": hashes, "cids": cids})).mappings().all()
        out = await _apply(db, groups, hashes)
        await db.commit()
        total["hashes"] += len(hashes)
        for k in ("groups", "new_or_reordered", "dropped"):
            total[k] += out[k]


async def full(db) -> dict:
    from sqlalchemy import text
    cids = await _censor_tag_ids(db)
    # the queue's hashes are covered by this pass; take them now so a post changing during it is queued again
    await db.execute(text("DELETE FROM similar_cluster_dirty WHERE at <= now()"))
    groups = (await db.execute(text(GROUP.format(only="")), {"cids": cids})).mappings().all()
    out = await _apply(db, groups, None)
    await db.execute(text("UPDATE similar_cluster_pass SET completed_at = now(), clusters = :n WHERE id = 1"),
                     {"n": len(groups)})
    await db.commit()
    return out


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--full", action="store_true")
    args = a.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    t = time.monotonic()
    async with async_session() as db:
        await db.execute(text("SET statement_timeout = '120s'" if args.full else "SET statement_timeout = '20s'"))
        await db.execute(text("SET lock_timeout = '2s'"))
        out = await (full(db) if args.full else incremental(db))
    out["s"] = round(time.monotonic() - t, 1)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
