#!/usr/bin/env python3
"""Find what the tagger may have got wrong from Kura's own rows, and record each finding (tagger_found_error, 0284).

The first check, colour_disagreement (the lead 12-06, #448): on a character's posts where the character tag was not the
tagger's guess, a hair or eye colour the tagger wrote on at least 20% of them while the other rows carry it on at most 5%
— kitagawa_marin's posts carried blue_hair 11,694 times, 11,536 of them the tagger's; the other rows say blonde.

A finding is a candidate, never a label: the review refill asks about those posts and the owner's answers become the
negatives (a character's colours change with a costume, dye or another form). This script only appends.

  tagger_found_errors.py            # run the checks, append one run
  tagger_found_errors.py --dry-run  # print what would be appended
see docs/notes/found-errors.md
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

COLOURS = ("blonde", "black", "brown", "red", "blue", "green", "purple", "pink", "white", "silver", "grey", "orange",
           "aqua", "light_brown", "light_blue", "light_purple", "dark_blue", "dark_green", "yellow")
MIN_CHARACTER_POSTS = 20        # the character's posts not tagged by the tagger
MIN_SUSPECT_ROWS = 30
TAGGER_SHARE = 0.20             # the tagger wrote the colour on at least this share of them
OTHERS_SHARE = 0.05             # while the other rows carry it on at most this share

COLOUR_DISAGREEMENT = f"""
WITH colour AS (
  SELECT n.tag_id, n.name FROM tag_name n
  WHERE n.ord = 0 AND n.name ~ '^({"|".join(COLOURS)})_(hair|eyes)$'),
chars AS (
  SELECT t.id FROM tag t JOIN tag_category k ON k.id = t.category_id AND k.name = 'character'
  WHERE t.post_count >= 50),
cp AS (
  SELECT pc.tag_id AS char_id, pc.post_id FROM post_tag pc JOIN chars c ON c.id = pc.tag_id
  WHERE pc.origin IS DISTINCT FROM 'tagger'),
n AS (SELECT char_id, count(*) AS posts FROM cp GROUP BY 1 HAVING count(*) >= {MIN_CHARACTER_POSTS}),
x AS (
  SELECT cp.char_id, px.tag_id AS colour_id,
         count(*) FILTER (WHERE px.origin IS DISTINCT FROM 'tagger') AS by_others,
         count(*) FILTER (WHERE px.origin = 'tagger') AS by_tagger
  FROM cp JOIN post_tag px ON px.post_id = cp.post_id
  WHERE px.tag_id IN (SELECT tag_id FROM colour)
  GROUP BY 1, 2)
SELECT x.colour_id, col.name, x.char_id, cn.name, n.posts, x.by_others, x.by_tagger
FROM x JOIN n USING (char_id) JOIN colour col ON col.tag_id = x.colour_id
JOIN tag_name cn ON cn.tag_id = x.char_id AND cn.ord = 0
WHERE x.by_tagger >= {MIN_SUSPECT_ROWS} AND x.by_tagger >= {TAGGER_SHARE} * n.posts
  AND x.by_others <= {OTHERS_SHARE} * n.posts
ORDER BY x.by_tagger DESC"""


def colour_findings(cur) -> list[dict]:
    cur.execute("SET LOCAL statement_timeout = '600s'")
    cur.execute(COLOUR_DISAGREEMENT)
    return [{"kind": "colour_disagreement", "tag_id": colour_id, "context_tag_id": char_id, "suspect_rows": by_tagger,
             "evidence": {"tag": colour, "character": char, "character_posts": posts, "by_tagger": by_tagger,
                          "by_others": by_others}}
            for colour_id, colour, char_id, char, posts, by_others, by_tagger in cur.fetchall()]


CHECKS = {"colour_disagreement": colour_findings}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", choices=sorted(CHECKS), action="append", help="run only these checks")
    args = ap.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    summary = {}
    for kind in args.check or sorted(CHECKS):
        with conn, conn.cursor() as cur:
            found = CHECKS[kind](cur)
            by_tag: dict[str, int] = {}
            for f in found:
                by_tag[f["evidence"]["tag"]] = by_tag.get(f["evidence"]["tag"], 0) + f["suspect_rows"]
            summary[kind] = {"findings": len(found), "suspect_rows_by_tag": dict(sorted(by_tag.items(), key=lambda kv: -kv[1]))}
            if args.dry_run or not found:
                conn.rollback()
                continue
            cur.executemany("""INSERT INTO tagger_found_error (run_id, kind, tag_id, context_tag_id, suspect_rows, evidence,
                                                              found_by)
                               VALUES (%s, %s, %s, %s, %s, %s, 'tagger_found_errors')""",
                            [(run_id, f["kind"], f["tag_id"], f["context_tag_id"], f["suspect_rows"],
                              json.dumps(f["evidence"], ensure_ascii=False)) for f in found])
    conn.close()
    print(json.dumps({"run_id": run_id, "dry_run": args.dry_run, **summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
