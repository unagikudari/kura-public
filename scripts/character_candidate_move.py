#!/usr/bin/env python3
"""Move the tagger's character rows from post_tag to candidates, a batch at a time, and undo a move (#238 stage 2;
the design is docs/notes/character-candidate-move.md, the lead 12-07).

  character_candidate_move.py move [--posts 2000] [--batches N] [--max-lag-s 60]   # until done, or N batches
  character_candidate_move.py undo <batch|all>                                       # put the moved rows back
  character_candidate_move.py status                                                 # moved, undone, left

A batch takes posts that still carry a tagger character row that may move, and in one transaction records each row as
it was (character_candidate_move), makes sure it is a candidate, and removes it from post_tag. It moves too a tag
implied only by such a row (the lead 12-07: a child whose only root is the tagger's guess is a guess). It never moves a
row a person pinned present or a tag on hold (post_tag's guard keeps those). Between batches it follows the thermal
pace and waits while the replica is behind by more than --max-lag-s.

Undo puts a moved row back as it was, unless a person decided that (post, tag) after the move — an absent or present
pin, or a person's removal or addition in the audit: then the row stays as the person left it and the undo records
'kept_by_person' (the lead 12-07: the undo never overwrites a person).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ELIGIBLE = """
    pt.origin = 'tagger'
    AND EXISTS (SELECT 1 FROM tag t JOIN tag_category k ON k.id = t.category_id AND k.name = 'character' WHERE t.id = pt.tag_id)
    AND NOT EXISTS (SELECT 1 FROM post_tag_pin p WHERE p.post_id = pt.post_id AND p.tag_id = pt.tag_id AND p.state = 'present')
    AND NOT EXISTS (SELECT 1 FROM tag_policy_current tp WHERE tp.tag_id = pt.tag_id)"""

POSTS = f"""
SELECT DISTINCT pt.post_id FROM post_tag pt WHERE {ELIGIBLE}
ORDER BY pt.post_id LIMIT %(n)s"""

MOVE = f"""
WITH chars AS (
    SELECT pt.post_id, pt.tag_id, pt.origin, pt.origin_ref, pt.origin_unit, pt.locked
    FROM post_tag pt WHERE pt.post_id = ANY(%(posts)s) AND {ELIGIBLE}
), implied AS (
    -- a tag implied only by a moving character: the tagger's guess too
    SELECT pt.post_id, pt.tag_id, pt.origin, pt.origin_ref, pt.origin_unit, pt.locked
    FROM post_tag pt JOIN chars c ON c.post_id = pt.post_id AND pt.origin_ref = 'implies:' || c.tag_id
    WHERE pt.origin = 'tagger'
      AND NOT EXISTS (SELECT 1 FROM post_tag_pin p WHERE p.post_id = pt.post_id AND p.tag_id = pt.tag_id AND p.state = 'present')
      AND NOT EXISTS (SELECT 1 FROM post_tag other JOIN tag_implication ti ON ti.parent_id = other.tag_id AND ti.child_id = pt.tag_id
                      WHERE other.post_id = pt.post_id AND other.origin IS DISTINCT FROM 'tagger')
), rows AS (
    SELECT *, true AS is_character FROM chars UNION ALL SELECT *, false FROM implied
), recorded AS (
    INSERT INTO character_candidate_move (post_id, tag_id, origin, origin_ref, origin_unit, locked, score,
                                          candidate_added, batch)
    SELECT r.post_id, r.tag_id, r.origin, r.origin_ref, r.origin_unit, r.locked, cc.score,
           r.is_character AND cc.post_id IS NULL, %(batch)s
    FROM rows r LEFT JOIN character_candidate cc ON cc.post_id = r.post_id AND cc.tag_id = r.tag_id
    RETURNING post_id, tag_id, candidate_added
), added AS (
    INSERT INTO character_candidate (post_id, tag_id, score, release_id)
    SELECT post_id, tag_id, NULL, NULL FROM recorded WHERE candidate_added
    ON CONFLICT (post_id, tag_id) DO NOTHING
    RETURNING 1
)
SELECT (SELECT count(*) FROM recorded), (SELECT count(*) FROM added)"""

REMOVE = """
DELETE FROM post_tag pt USING character_candidate_move m
WHERE m.batch = %(batch)s AND pt.post_id = m.post_id AND pt.tag_id = m.tag_id"""

# a person decided this (post, tag) after the move: a pin of either state, or a person's change in the audit
PERSON_DECIDED = """
    EXISTS (SELECT 1 FROM post_tag_pin p WHERE p.post_id = m.post_id AND p.tag_id = m.tag_id)
    OR EXISTS (SELECT 1 FROM post_tag_audit a JOIN tag_name n ON n.tag_id = m.tag_id
               WHERE a.post_id = m.post_id AND a.actor_type = 'human' AND a.created_at > m.moved_at
                 AND (n.name = ANY(a.added_tags) OR n.name = ANY(a.removed_tags)))"""

UNDO = f"""
WITH todo AS (
    SELECT m.* FROM character_candidate_move m
    WHERE (%(which)s = 'all' OR m.batch = %(which)s)
      AND NOT EXISTS (SELECT 1 FROM character_candidate_move_undo u WHERE u.move_id = m.id)
), judged AS (
    SELECT t.*, ({PERSON_DECIDED.replace('m.', 't.')}) AS kept FROM todo t
), restored AS (
    INSERT INTO post_tag (post_id, tag_id, origin, origin_ref, origin_unit, locked)
    SELECT post_id, tag_id, origin, origin_ref, origin_unit, coalesce(locked, false) FROM judged WHERE NOT kept
    ON CONFLICT DO NOTHING
    RETURNING 1
), dropped AS (
    DELETE FROM character_candidate cc USING judged j
    WHERE NOT j.kept AND j.candidate_added AND cc.post_id = j.post_id AND cc.tag_id = j.tag_id
    RETURNING 1
), undone AS (
    INSERT INTO character_candidate_move_undo (move_id, batch, outcome)
    SELECT id, %(batch)s, CASE WHEN kept THEN 'kept_by_person' ELSE 'restored' END FROM judged
    RETURNING outcome
)
SELECT count(*) FILTER (WHERE outcome = 'restored'), count(*) FILTER (WHERE outcome = 'kept_by_person') FROM undone"""

LAG = """
SELECT coalesce(max(extract(epoch FROM replay_lag)), 0) FROM pg_stat_replication"""


def connect():
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    return psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))


def move_batch(conn, n: int, batch: str) -> dict:
    """One batch in one transaction; {'posts', 'rows', 'candidates_added'} (posts 0 = nothing left)."""
    with conn, conn.cursor() as cur:
        cur.execute("SET LOCAL kura.tag_actor = 'machine'")
        cur.execute(POSTS, {"n": n})
        posts = [r[0] for r in cur.fetchall()]
        if not posts:
            return {"posts": 0, "rows": 0, "candidates_added": 0}
        cur.execute(MOVE, {"posts": posts, "batch": batch})
        rows, added = cur.fetchone()
        cur.execute(REMOVE, {"batch": batch})
        return {"posts": len(posts), "rows": int(rows), "candidates_added": int(added), "removed": cur.rowcount}


def undo(conn, which: str, batch: str) -> dict:
    with conn, conn.cursor() as cur:
        cur.execute("SET LOCAL kura.tag_actor = 'machine'")
        cur.execute(UNDO, {"which": which, "batch": batch})
        restored, kept = cur.fetchone()
    return {"restored": int(restored), "kept_by_person": int(kept)}


def wait_for_replica(conn, max_lag_s: float, *, sleep=time.sleep) -> float:
    waited = 0.0
    while True:
        with conn, conn.cursor() as cur:
            cur.execute(LAG)
            lag = float(cur.fetchone()[0] or 0)
        if lag <= max_lag_s:
            return waited
        sleep(30)
        waited += 30


def next_local(hhmm: str) -> dt.datetime:
    """The next local HH:MM after now."""
    h, m = (int(x) for x in hhmm.split(":"))
    now = dt.datetime.now()
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at if at > now else at + dt.timedelta(days=1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("move")
    m.add_argument("--posts", type=int, default=2000)
    m.add_argument("--batches", type=int, default=0, help="stop after this many (0: until nothing is left)")
    m.add_argument("--max-lag-s", type=float, default=60.0)
    m.add_argument("--stop-at", type=lambda v: next_local(v), default=None, metavar="HH:MM",
                   help="local time to stop starting batches")
    u = sub.add_parser("undo")
    u.add_argument("which", help="a batch name, or all")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    conn = connect()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if args.cmd == "undo":
        print(json.dumps({"undo": args.which, **undo(conn, args.which, "undo-" + stamp)}))
        return 0
    if args.cmd == "status":
        with conn, conn.cursor() as cur:
            cur.execute("""SELECT (SELECT count(*) FROM character_candidate_move),
                                  (SELECT count(*) FROM character_candidate_move_undo WHERE outcome = 'restored'),
                                  (SELECT count(*) FROM character_candidate_move_undo WHERE outcome = 'kept_by_person'),
                                  (SELECT count(DISTINCT batch) FROM character_candidate_move)""")
            moved, restored, kept, batches = cur.fetchone()
        print(json.dumps({"moved": moved, "restored": restored, "kept_by_person": kept, "batches": batches}))
        return 0
    run_moves(conn, args.posts, args.batches, args.max_lag_s, stamp, stop_at=args.stop_at)
    conn.close()
    return 0


def run_moves(conn, posts: int, batches: int, max_lag_s: float, stamp: str, *, stop_at=None) -> list[dict]:
    """Batches until nothing is left, `batches` of them (0: no limit), or the local time `stop_at` (a datetime)."""
    from tagger import thermal_pace
    done, outs = 0, []
    while not batches or done < batches:
        if stop_at is not None and dt.datetime.now() >= stop_at:
            break
        thermal_pace.pace()                                   # the machine's heat first
        waited = wait_for_replica(conn, max_lag_s)            # then the replica
        batch = f"move-{stamp}-{done:05d}"
        out = {"batch": batch, "waited_for_replica_s": waited, **move_batch(conn, posts, batch)}
        print(json.dumps(out), flush=True)
        outs.append(out)
        if not out["posts"]:
            break
        done += 1
    return outs


if __name__ == "__main__":
    sys.exit(main())
