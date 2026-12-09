#!/usr/bin/env python3
# Description: keep the LoRA teachers' age scoring at the front of the tagger's queue — the posts the teacher gate found
#   unscored and every post of their pools — and write the gate's scored marker (#589)
# Kind: operations
# Effects: one standing tagging_priority (withdrawn and set again when its selector changes); a governed requeue, once
#   per post, of a teacher post never scored (recorded in tagger_operation); <state>/kura-lora/teacher-posts-auto.scored.json
"""The lead 12-07: a pool that can give teachers gets its new posts age-scored without anyone asking.

Input: the gate's lists of the posts it found without an age score (<lora data>/queue/age-score/<line>.json,
{"by_reason": {"age_unscored": [post ids]}}) and the pools those posts belong to — a post added to such a pool later is
covered too, because the priority names the pool.

A post is SCORED when the tagger evaluated its age heads: a row in age_score_pass (0297, written by every completion
that carries age scores, even when all are under the floor), or a row in age_tag_score. Until PROVISIONAL_UNTIL — while
age_score_pass fills — a post created after the worker began sending age scores (AGE_HEADS_SINCE) whose tagging is done
counts as scored too (the lead 12-07: created and done, never only created). A post requeued here and done since is
scored as well.

Each run:
  1. the standing priority (reason starting 'teacher-age-score:') names those pools and posts, rank 40; when the set
     changes, or it has less than a day left, it is withdrawn and set again (0234's governed functions)
  2. a post among them that the tagger finished but that is not scored, and was never requeued for this, is requeued once
     (tagger_governed_requeue under the backlog-sweep lease) and recorded in tagger_operation (scope backlog-sweep,
     operation 'age-score-requeue', target the post id) — the database holds the record, so no node requeues it twice
  3. the marker the gate reads (<state>/kura-lora/teacher-posts-auto.scored.json, the shape of the hand-written ones:
     {post_id: {status, checked_at, scored_at, over: [age tags at or over their threshold]}}) lists every scored post;
     a post missing from it is unscored to the gate

  teacher_age_score.py [--dry-run]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

RANK = 40
MARK = "teacher-age-score:"
OPERATION = "age-score-requeue"
AGE_HEADS_SINCE = "2026-12-06 17:41:51+09"     # the first age_tag_score row: workers send age scores from here
PROVISIONAL_UNTIL = "2026-12-14 00:00:00+09"   # after this only age_score_pass, age_tag_score and the requeue count


def queue_dir() -> Path:
    return Path(os.environ.get("KURA_LORA_DATA") or Path.home() / "lora-data") / "queue" / "age-score"


def marker_path() -> Path:
    return (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-lora"
            / "teacher-posts-auto.scored.json")


def listed_posts(directory: Path | None = None) -> dict[str, list[int]]:
    """{line: [post ids the gate found unscored]} from the gate's files; an unreadable file is skipped."""
    out: dict[str, list[int]] = {}
    for path in sorted((directory or queue_dir()).glob("*.json")):
        try:
            doc = json.loads(path.read_text())
            ids = [int(p) for p in (doc.get("by_reason") or {}).get("age_unscored") or []]
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if ids:
            out[doc.get("name") or path.stem] = ids
    return out


def selector(pools, posts) -> dict:
    sel = {}
    if pools:
        sel["pool"] = sorted({str(p) for p in pools}, key=int)
    if posts:
        sel["post_ids"] = sorted({int(p) for p in posts})
    return sel


POOLS_OF = "SELECT DISTINCT pool_id FROM pool_post WHERE post_id = ANY(:ids)"

STANDING = """
SELECT id, selector, expires_at > now() + interval '1 day' AS fresh FROM tagging_priority
WHERE withdrawn_at IS NULL AND expires_at > now() AND left(reason, length(:mark)) = :mark ORDER BY id"""

# one definition of "scored", used by the requeue (NOT) and by the marker
SCORED = """(
    EXISTS (SELECT 1 FROM age_score_pass s WHERE s.post_id = w.post_id)
 OR EXISTS (SELECT 1 FROM age_tag_score a WHERE a.post_id = w.post_id)
 OR (w.status = 'done' AND EXISTS (SELECT 1 FROM tagger_operation o WHERE o.scope = 'backlog-sweep'
                                   AND o.operation_type = :op AND o.target_id = w.post_id::text))
 OR (now() < CAST(:until AS timestamptz) AND w.status = 'done'
     AND EXISTS (SELECT 1 FROM post p WHERE p.id = w.post_id AND p.creation_time >= CAST(:since AS timestamptz))))"""

IN_SCOPE = "(w.post_id = ANY(:ids) OR w.post_id IN (SELECT post_id FROM pool_post WHERE pool_id = ANY(:pools)))"

TO_REQUEUE = f"""
SELECT w.post_id FROM post_tagging_work w
WHERE w.status = 'done' AND {IN_SCOPE} AND NOT {SCORED}
  AND NOT EXISTS (SELECT 1 FROM tagger_operation o WHERE o.scope = 'backlog-sweep' AND o.operation_type = :op
                  AND o.target_id = w.post_id::text)
ORDER BY w.post_id"""

MARKER = f"""
SELECT w.post_id, w.status,
       coalesce((SELECT s.scored_at FROM age_score_pass s WHERE s.post_id = w.post_id),
                (SELECT max(a.scored_at) FROM age_tag_score a WHERE a.post_id = w.post_id)) AS scored_at,
       coalesce((SELECT array_agg(n.name ORDER BY n.name) FROM age_tag_score a
                 JOIN tag_name n ON n.tag_id = a.tag_id AND n.ord = 0
                 WHERE a.post_id = w.post_id AND a.score >= a.threshold), '{{}}') AS over
FROM post_tagging_work w
WHERE {IN_SCOPE} AND {SCORED}
ORDER BY w.post_id"""


def write_marker(rows, now: str, path: Path | None = None) -> int:
    path = path or marker_path()
    doc = {str(pid): {"status": status, "checked_at": now, "scored_at": scored.isoformat() if scored else None,
                      "over": list(over or [])} for pid, status, scored, over in rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False))
    tmp.replace(path)
    return len(doc)


async def run(*, dry_run: bool = False) -> dict:
    from sqlalchemy import text
    from api.db.session import async_session
    from api.tagger_core.transitions import acquire_lease, release_lease

    lines = listed_posts()
    posts = sorted({p for ids in lines.values() for p in ids})
    out = {"lines": len(lines), "posts": len(posts), "pools": 0, "priority": "unchanged", "requeued": 0}
    async with async_session() as db:
        pools = [r[0] for r in (await db.execute(text(POOLS_OF), {"ids": posts})).all()] if posts else []
        out["pools"] = len(pools)
        want = selector(pools, posts)
        standing = (await db.execute(text(STANDING), {"mark": MARK})).mappings().all()
        keep = [s for s in standing if s["fresh"] and s["selector"] == want] if want else []
        stale = [s for s in standing if not keep or s["id"] != keep[0]["id"]]
        if not dry_run:
            for s in stale:
                await db.execute(text("SELECT tagger_governed_withdraw_tagging_priority(:id, :why)"),
                                 {"id": s["id"], "why": "the teachers' set changed (#589)"})
            if want and not keep:
                why = f"{MARK} the LoRA teachers' age scoring first — {len(pools)} pools, {len(posts)} posts the gate listed (#589)"
                await db.execute(text("SELECT tagger_governed_set_tagging_priority(CAST(:sel AS jsonb), :rank, :why, "
                                      "'teacher_age_score', now() + interval '2 days')"),
                                 {"sel": json.dumps(want), "rank": RANK, "why": why})
                out["priority"] = "set"
            elif stale:
                out["priority"] = "withdrawn"
            await db.commit()
        if not (posts or pools):
            return out
        params = {"ids": posts, "pools": pools, "op": OPERATION, "until": PROVISIONAL_UNTIL, "since": AGE_HEADS_SINCE}
        targets = [r[0] for r in (await db.execute(text(TO_REQUEUE), params)).all()]
        out["to_requeue"] = len(targets)
        if targets and not dry_run:
            lease = await acquire_lease(db, "backlog-sweep", lease_seconds=120)
            try:
                n = (await db.execute(text("SELECT tagger_governed_requeue(:ids, :token)"),
                                      {"ids": targets, "token": lease.fencing_token})).scalar()
                for pid in targets:
                    await db.execute(text("SELECT tagger_record_operation('backlog-sweep', :t, :op, :token, 'requeued')"),
                                     {"t": str(pid), "op": OPERATION, "token": lease.fencing_token})
                await db.commit()
                out["requeued"] = int(n or 0)
            finally:
                await release_lease(db, lease)
        rows = (await db.execute(text(MARKER), params)).all()
        now = (await db.execute(text("SELECT now()"))).scalar().isoformat()
        if dry_run:
            out["would_mark"] = len(rows)
        else:
            out["marked"] = write_marker(rows, now)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print(json.dumps(asyncio.run(run(dry_run=args.dry_run))), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
