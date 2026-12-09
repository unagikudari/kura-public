#!/usr/bin/env python3
"""Ask the owner about the posts the tagger is least sure of, per age tag (#342 step 3, migration 0275).

The workers send their age-tag scores with each completion (age_tag_score: the latest score per post and tag, and the
threshold it was compared with). For each age tag this tops up the open questions of reason 'age_tag_uncertain' to
tagger_config.age_uncertain_per_tag (5), drawing the posts whose score is closest to the threshold — ok, never answered,
no age state and no open question (the same exclusions as the random sampler). These answers are chosen at the border:
they never enter age_tag_precision (scripts/age_tag_sample.py measures that), only the GT (step 4).

    scripts/age_tag_uncertain.py --dry-run
    scripts/age_tag_uncertain.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import age_tag_sample  # noqa: E402

PER_TAG = 5
OPEN = """SELECT q.evidence->>'tag' AS tag, count(*) FROM age_question q
          WHERE q.reason = 'age_tag_uncertain' AND q.withdrawn_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.question_id = q.id)
          GROUP BY 1"""
DRAW = """SELECT s.post_id, s.score, s.threshold FROM age_tag_score s JOIN post p ON p.id = s.post_id AND p.status = 'ok'
          WHERE s.tag_id = %(tag_id)s
            AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.post_id = s.post_id)
            AND NOT EXISTS (SELECT 1 FROM age_state st WHERE st.post_id = s.post_id)
            AND NOT EXISTS (SELECT 1 FROM age_question q WHERE q.post_id = s.post_id AND q.withdrawn_at IS NULL)
          ORDER BY abs(s.score - s.threshold), s.post_id LIMIT %(n)s"""


def plan(conn, *, per_tag=None):
    """[(tag name, [(post id, score, threshold)])] — the top-up for every age tag."""
    with conn.cursor() as cur:
        if per_tag is None:
            cur.execute("SELECT value FROM tagger_config WHERE key = 'age_uncertain_per_tag'")
            row = cur.fetchone()
            per_tag = PER_TAG if row is None else int(row[0])
        cur.execute(OPEN)
        open_by_tag = dict(cur.fetchall())
        cur.execute("SELECT name, tag_id FROM age_tag ORDER BY name")
        out = []
        for name, tag_id in cur.fetchall():
            need = max(0, per_tag - int(open_by_tag.get(name, 0)))
            picks = []
            if need:
                cur.execute(DRAW, {"tag_id": tag_id, "n": need})
                picks = [(pid, float(score), float(thr)) for pid, score, thr in cur.fetchall()]
            out.append((name, picks))
    return out


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--per-tag", type=int)
    a.add_argument("--token-file", type=Path,
                   default=Path(os.environ.get("KURA_AGE_SAMPLE_TOKEN_FILE", age_tag_sample.TOKEN_FILE)))
    a.add_argument("--base", default=os.environ.get("KURA_API_BASE", "http://127.0.0.1:8001"))
    args = a.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"),
                            options="-c default_transaction_read_only=on")
    try:
        rows = plan(conn, per_tag=args.per_tag)
    finally:
        conn.close()
    token = None if args.dry_run else args.token_file.read_text().strip()
    total = 0
    for name, picks in rows:
        if not picks or args.dry_run:
            print(json.dumps({"tag": name, ("would_ask" if args.dry_run else "asked"): len(picks)}))
            continue
        out = age_tag_sample.ask(
            args.base, token, name, [p for p, _, _ in picks], None, None, reason="age_tag_uncertain",
            evidence={"tag": name, "stratum": f"age_tag_uncertain:{name}",
                      "scores": {str(p): [round(s, 4), round(t, 4)] for p, s, t in picks}},
            note=f"{name} でタガーが一番迷っている post (点数が閾値に近い順、#342)")
        total += len(out.get("asked", []))
        print(json.dumps({"tag": name, "asked": len(out.get("asked", []))}))
    print(json.dumps({"asked_total": total, "dry_run": args.dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
