"""Pool-criteria reconciler: apply declared membership criteria automatically.

Pools with pool.membership_criteria (migration 0298) are checked member by
member (api/services/pool_criteria.py). Decisions: keep / pending stay,
remove rows are deleted and ord renumbered in one transaction guarded by
the pool version (optimistic CAS). Every run logs actor and reasons to the
journal; there is no hand-script path in production.

Default is dry-run (prints the plan). --apply writes. --pool ID limits the
run to one pool; without it, every pool with declared criteria is checked.
"""
import argparse
import asyncio
import json

from sqlalchemy import text

from api.services.pool_criteria import ACTOR, MEMBER_FACTS_SQL, decide, validate_criteria


async def _reconcile_pool(db, pool_id, criteria, apply):
    crit = validate_criteria(criteria)
    facts = (await db.execute(text(MEMBER_FACTS_SQL), {
        "pid": pool_id, "core_tag": crit["core_tag"], "min_dim": crit["min_dim"],
    })).mappings().all()
    removals = []
    for row in facts:
        f = dict(row)
        f["owner_added"] = f.pop("added_by", None) == "owner"
        decision, reason = decide(crit, f)
        if decision == "remove":
            removals.append((f["post_id"], reason))
    plan = {"pool_id": pool_id, "actor": ACTOR, "apply": apply,
            "members": len(facts), "removals": removals}
    if not apply or not removals:
        return plan
    version = (await db.execute(
        text("SELECT version FROM pool WHERE id = :pid"), {"pid": pool_id})).scalar()
    ids = [pid for pid, _ in removals]
    await db.execute(text(
        "DELETE FROM pool_post WHERE pool_id = :pid AND post_id = ANY(:ids)"),
        {"pid": pool_id, "ids": ids})
    await db.execute(text("""
        UPDATE pool_post SET ord = sub.rn - 1 FROM (
          SELECT post_id, row_number() OVER (ORDER BY ord) AS rn
          FROM pool_post WHERE pool_id = :pid) sub
        WHERE pool_post.pool_id = :pid AND pool_post.post_id = sub.post_id
    """), {"pid": pool_id})
    bumped = (await db.execute(text(
        "UPDATE pool SET version = version + 1, last_edit_time = now() "
        "WHERE id = :pid AND version = :v RETURNING version"),
        {"pid": pool_id, "v": version})).scalar()
    if bumped is None:
        raise RuntimeError(f"pool {pool_id} changed during reconcile (version CAS lost); rolled back")
    await db.commit()
    plan["removed"] = ids
    return plan


async def amain(args):
    from api.db.session import async_session
    async with async_session() as db:
        if args.pool:
            pools = [(args.pool, (await db.execute(text(
                "SELECT membership_criteria FROM pool WHERE id = :pid"),
                {"pid": args.pool})).scalar())]
        else:
            pools = [(r[0], r[1]) for r in (await db.execute(text(
                "SELECT id, membership_criteria FROM pool "
                "WHERE membership_criteria IS NOT NULL ORDER BY id"))).all()]
        for pool_id, criteria in pools:
            if criteria is None:
                print(json.dumps({"pool_id": pool_id, "skipped": "no_criteria_declared"}))
                continue
            print(json.dumps(await _reconcile_pool(db, pool_id, criteria, args.apply)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", type=int)
    ap.add_argument("--apply", action="store_true", help="write removals (default: dry-run)")
    args = ap.parse_args()
    asyncio.run(amain(args))


if __name__ == "__main__":
    main()
