#!/usr/bin/env python3
"""Keep a random sample of each age tag's posts waiting for the owner's answer (#342 step 1, docs/notes/age-tag-accuracy.md).

Owner 12-06: 「childタグの精度を上げ、それに対する回答を行うのが第一順位だ」. To know how often an age tag (age_tag, 0268) is
right, the owner answers posts drawn at random from that tag's posts — not the posts that happened to be asked (all 170
answers so far were not_child, every one asked because of its tag). For each age tag this tops up the open questions of
reason 'age_tag_sample' to a per-tag ceiling, drawing posts that carry the tag, are ok, and have no answer and no open
question yet (a post the owner answered is never asked again — owner 12-05). The draw is seeded and recorded in each
question's evidence, so a sample can be reproduced.

The ceiling keeps the owner's day light (the lead 12-06: 13 x 20 a day was too heavy): tagger_config.age_sample_per_tag
(20) open while a tag has fewer than age_sample_target (20) answered samples, then age_sample_maintain (3). --per-tag
overrides it for every tag.

Questions go through POST /api/age/questions as an agent user of its own (the asker is recorded; the machine key alone
cannot ask, and the owner's account must not): --token-file holds `user:token`.

    scripts/age_tag_sample.py --dry-run     what it would ask, per tag
    scripts/age_tag_sample.py               ask
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PER_TAG = 20
TARGET = 20
MAINTAIN = 3
CONFIG = """SELECT key, value FROM tagger_config
            WHERE key IN ('age_sample_per_tag', 'age_sample_target', 'age_sample_maintain')"""
# answered random samples per tag (retracted answers do not count — the view already leaves them out)
ANSWERED = "SELECT tag, coalesce(sample_child, 0) + coalesce(sample_not_child, 0) FROM age_tag_precision"
TOKEN_FILE = Path.home() / ".config/kura/agents/age-tag-sample.token"

# open samples per tag, and the posts to draw from: carrying the tag, ok, never answered, no open question
OPEN = """SELECT q.evidence->>'tag' AS tag, count(*) FROM age_question q
          WHERE q.reason = 'age_tag_sample' AND q.withdrawn_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.question_id = q.id)
          GROUP BY 1"""
DRAW = """SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id = pt.post_id AND p.status = 'ok'
          WHERE pt.tag_id = %(tag_id)s
            AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.post_id = pt.post_id)
            AND NOT EXISTS (SELECT 1 FROM age_state s WHERE s.post_id = pt.post_id)
            AND NOT EXISTS (SELECT 1 FROM age_question q WHERE q.post_id = pt.post_id AND q.withdrawn_at IS NULL)
          ORDER BY md5(pt.post_id::text || %(seed)s) LIMIT %(n)s"""


def ceilings(cur, per_tag=None):
    """{tag name: open samples to keep} — per_tag for every tag, or the config's two-stage ceiling."""
    cur.execute(ANSWERED)
    answered = {name: int(n) for name, n in cur.fetchall()}
    if per_tag is not None:
        return {name: per_tag for name in answered}
    cur.execute(CONFIG)
    cfg = {k: int(v) for k, v in cur.fetchall()}
    first, target, keep = (cfg.get("age_sample_per_tag", PER_TAG), cfg.get("age_sample_target", TARGET),
                           cfg.get("age_sample_maintain", MAINTAIN))
    return {name: (first if n < target else keep) for name, n in answered.items()}


def plan(conn, *, per_tag=None, seed=None):
    """[(tag name, tag id, post ids to ask, how many it carries)] — the top-up for every age tag."""
    seed = seed or datetime.date.today().isoformat()
    with conn.cursor() as cur:
        limit = ceilings(cur, per_tag)
        cur.execute(OPEN)
        open_by_tag = dict(cur.fetchall())
        cur.execute("SELECT a.name, a.tag_id, (SELECT count(*) FROM post_tag pt WHERE pt.tag_id = a.tag_id) "
                    "FROM age_tag a ORDER BY a.name")
        tags = cur.fetchall()
        out = []
        for name, tag_id, carried in tags:
            need = max(0, limit.get(name, PER_TAG) - int(open_by_tag.get(name, 0)))
            ids = []
            if need:
                cur.execute(DRAW, {"tag_id": tag_id, "seed": f"{name}:{seed}", "n": need})
                ids = [r[0] for r in cur.fetchall()]
            out.append((name, tag_id, ids, int(carried)))
    return out, seed


def ask(base, token, name, ids, seed, carried, *, reason="age_tag_sample", evidence=None, note=None):
    from scripts.kura_http_key import install_api_key_opener
    install_api_key_opener()
    body = json.dumps({"post_ids": ids, "reason": reason,
                       "evidence": evidence or {"tag": name, "stratum": f"age_tag:{name}", "seed": f"{name}:{seed}",
                                                "carried_by": carried},
                       "note": note or f"{name} の精度を測る無作為の抜き取り (#342)"}).encode()
    req = urllib.request.Request(f"{base}/api/age/questions", data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": "Token " + base64.b64encode(token.encode()).decode()})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--per-tag", type=int, help="the same ceiling for every tag (default: the config's two stages)")
    a.add_argument("--seed")
    a.add_argument("--token-file", type=Path, default=Path(os.environ.get("KURA_AGE_SAMPLE_TOKEN_FILE", TOKEN_FILE)))
    a.add_argument("--base", default=os.environ.get("KURA_API_BASE", "http://127.0.0.1:8001"))
    args = a.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    dsn = DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn, options="-c default_transaction_read_only=on")
    try:
        rows, seed = plan(conn, per_tag=args.per_tag, seed=args.seed)
    finally:
        conn.close()
    total = 0
    token = None if args.dry_run else args.token_file.read_text().strip()
    for name, _tag_id, ids, carried in rows:
        if not ids:
            print(json.dumps({"tag": name, "asked": 0, "carried_by": carried}))
            continue
        if args.dry_run:
            print(json.dumps({"tag": name, "would_ask": len(ids), "carried_by": carried}))
            continue
        out = ask(args.base, token, name, ids, seed, carried)
        total += len(out.get("asked", []))
        print(json.dumps({"tag": name, "asked": len(out.get("asked", [])),
                          "already_waiting": len(out.get("already_waiting", [])),
                          "refused": len(out.get("refused_owner_answered_not_child", [])), "carried_by": carried}))
    print(json.dumps({"seed": seed, "asked_total": total, "dry_run": args.dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
