#!/usr/bin/env python3
"""count_policy_apply.py — write the otoko_no_ko count rule's value (api/tagger_core/count_policy.py).

Owner ruling 2026-12-02, write approved 2026-12-03 (「まとめて許可する」, via kuralead): as on Danbooru, a solo
otoko_no_ko post is 1boy. For every post carrying otoko_no_ko + solo + 1girl this removes 1girl and adds 1boy
when it is missing, as actor script 'policy:count-policy-<date>' — not a human answer, so no pin is written and
gt_sync does not read it. A 1girl that a person added, pinned present, or that is locked is left alone (and a
post with 1boy pinned absent gets no 1boy). The tagger's completion stops asserting 1girl on these posts
(count_policy.machine_drops), so a re-tag does not undo the write.

    python3 scripts/count_policy_apply.py --out DIR            # dry run: DIR/targets.csv and counts
    python3 scripts/count_policy_apply.py --out DIR --execute  # write; DIR/applied.csv is what rollback reads

Rollback: DIR/rollback.sql (written next to applied.csv) puts 1girl back and removes the 1boy this run added.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TARGETS = """
SELECT p.id,
  EXISTS (SELECT 1 FROM post_tag x WHERE x.post_id=p.id AND x.tag_id=%(boy)s) AS has_boy,
  EXISTS (SELECT 1 FROM post_tag_pin pn WHERE pn.post_id=p.id AND pn.tag_id=%(boy)s AND pn.state='absent') AS boy_absent
FROM post p
WHERE p.status='ok'
  AND EXISTS (SELECT 1 FROM post_tag x WHERE x.post_id=p.id AND x.tag_id=%(rule)s)
  AND EXISTS (SELECT 1 FROM post_tag x WHERE x.post_id=p.id AND x.tag_id=%(solo)s)
  AND EXISTS (SELECT 1 FROM post_tag x WHERE x.post_id=p.id AND x.tag_id=%(girl)s AND NOT x.locked)
  AND NOT EXISTS (SELECT 1 FROM post_tag_pin pn WHERE pn.post_id=p.id AND pn.tag_id=%(girl)s AND pn.state='present')
  AND NOT EXISTS (SELECT 1 FROM post_tag_audit a WHERE a.post_id=p.id AND a.actor_type='human' AND '1girl'=ANY(a.added_tags))
ORDER BY p.id
"""

ROLLBACK = """-- Rollback of {actor} (scripts/count_policy_apply.py). Puts 1girl back and removes the 1boy this run added,
-- for the posts in applied.csv; skips a post a person has since pinned 1girl absent or 1boy present.
-- Run from this directory: PGPASSWORD=kura psql -h 127.0.0.1 -U kura -d kura -f rollback.sql
\\set ON_ERROR_STOP on
BEGIN;
CREATE TEMP TABLE back (post_id int, removed_girl boolean, added_boy boolean);
\\copy back FROM 'applied.csv' CSV HEADER
SELECT set_config('kura.tag_actor', 'machine', true);
WITH girl AS (
  INSERT INTO post_tag (post_id, tag_id)
  SELECT b.post_id, {girl} FROM back b WHERE b.removed_girl
    AND NOT EXISTS (SELECT 1 FROM post_tag pt WHERE pt.post_id=b.post_id AND pt.tag_id={girl})
    AND NOT EXISTS (SELECT 1 FROM post_tag_pin pn WHERE pn.post_id=b.post_id AND pn.tag_id={girl} AND pn.state='absent')
  RETURNING post_id),
boy AS (
  DELETE FROM post_tag pt USING back b WHERE b.added_boy AND pt.post_id=b.post_id AND pt.tag_id={boy} AND NOT pt.locked
    AND NOT EXISTS (SELECT 1 FROM post_tag_pin pn WHERE pn.post_id=b.post_id AND pn.tag_id={boy} AND pn.state='present')
  RETURNING pt.post_id)
INSERT INTO post_tag_audit (post_id, actor_type, actor_id, source, added_tags, removed_tags)
SELECT b.post_id, 'script', 'policy:rollback-{actor_tail}', 'bulk_remove:policy_count_rollback',
       CASE WHEN b.post_id IN (SELECT post_id FROM girl) THEN ARRAY['1girl'] ELSE '{{}}' END,
       CASE WHEN b.post_id IN (SELECT post_id FROM boy) THEN ARRAY['1boy'] ELSE '{{}}' END
FROM back b WHERE b.post_id IN (SELECT post_id FROM girl) OR b.post_id IN (SELECT post_id FROM boy);
COMMIT;
"""


def tag_id(cur, name):
    cur.execute("SELECT tag_id FROM tag_name WHERE name=%s", (name,))
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f"tag {name!r} is not in tag_name")
    return row[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--date", default=dt.date.today().strftime("%Y%m%d"))
    args = ap.parse_args(argv)
    from tagger import kura_db

    actor = f"policy:count-policy-{args.date}"
    args.out.mkdir(parents=True, exist_ok=True)
    conn = kura_db.connect_canonical()
    try:
        with conn:
            with conn.cursor() as cur:
                ids = {name: tag_id(cur, name) for name in ("otoko_no_ko", "solo", "1girl", "1boy")}
                cur.execute(TARGETS, {"rule": ids["otoko_no_ko"], "solo": ids["solo"],
                                      "girl": ids["1girl"], "boy": ids["1boy"]})
                rows = cur.fetchall()
        with (args.out / "targets.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["post_id", "has_1boy", "boy_pinned_absent"])
            w.writerows(rows)
        summary = {"posts": len(rows), "remove_1girl": len(rows),
                   "add_1boy": sum(1 for _, has, absent in rows if not has and not absent),
                   "execute": args.execute, "actor": actor}
        if args.execute and rows:
            (args.out / "rollback.sql").write_text(ROLLBACK.format(
                actor=actor, actor_tail=actor.split(":", 1)[1], girl=ids["1girl"], boy=ids["1boy"]))
            applied = []
            with conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout='300s'; SET LOCAL lock_timeout='5s'")
                    cur.execute("SELECT set_config('kura.tag_actor', 'machine', true)")
                    for pid, has_boy, boy_absent in rows:
                        cur.execute("DELETE FROM post_tag WHERE post_id=%s AND tag_id=%s AND NOT locked RETURNING 1",
                                    (pid, ids["1girl"]))
                        removed = cur.fetchone() is not None
                        added = False
                        if not has_boy and not boy_absent:
                            cur.execute("INSERT INTO post_tag (post_id, tag_id) VALUES (%s, %s) "
                                        "ON CONFLICT DO NOTHING RETURNING 1", (pid, ids["1boy"]))
                            added = cur.fetchone() is not None
                        if removed or added:
                            cur.execute(
                                "INSERT INTO post_tag_audit (post_id, actor_type, actor_id, source, added_tags, removed_tags) "
                                "VALUES (%s, 'script', %s, 'bulk_remove:policy_count_otoko_no_ko', %s, %s)",
                                (pid, actor, ["1boy"] if added else [], ["1girl"] if removed else []))
                            cur.execute("UPDATE post SET version = version + 1, last_edit_time = now() WHERE id=%s", (pid,))
                            applied.append((pid, removed, added))
                    # Written before the commit: rollback.sql skips rows that did not land.
                    with (args.out / "applied.csv").open("w", newline="") as f:
                        w = csv.writer(f)
                        w.writerow(["post_id", "removed_girl", "added_boy"])
                        w.writerows(applied)
            summary.update(applied=len(applied), removed_1girl=sum(r for _, r, _ in applied),
                           added_1boy=sum(a for _, _, a in applied))
        print(json.dumps(summary))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
