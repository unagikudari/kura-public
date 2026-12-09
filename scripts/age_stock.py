#!/usr/bin/env python3
"""Keep the owner's age questions in stock (#342; owner 12-06 「何で検証して欲しい画像が無いんだ。そこが生成されないとtaggerが
暇なままになるのは道理だろ」).

Runs every hour. When the open age questions fall under tagger_config.age_open_floor (50), it tops them up: the random
sample (scripts/age_tag_sample.py: per tag 20 open until 20 answers, then 3) and the posts the tagger is least sure of
(scripts/age_tag_uncertain.py: 5 open per tag). Those per-tag ceilings stay the day's limit; this only decides when to
fill. Above the floor it does nothing.

    scripts/age_stock.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FLOOR = 50
OPEN = """SELECT count(*) FROM age_question q WHERE q.withdrawn_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.question_id = q.id)"""


def open_and_floor(conn) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute(OPEN)
        n = int(cur.fetchone()[0])
        cur.execute("SELECT value FROM tagger_config WHERE key = 'age_open_floor'")
        row = cur.fetchone()
    return n, FLOOR if row is None else int(row[0])


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--dry-run", action="store_true")
    args = a.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"),
                            options="-c default_transaction_read_only=on")
    try:
        n, floor = open_and_floor(conn)
    finally:
        conn.close()
    print(json.dumps({"open": n, "floor": floor, "refill": n < floor}))
    if n >= floor:
        return 0
    from scripts import age_tag_sample, age_tag_uncertain
    extra = ["--dry-run"] if args.dry_run else []
    rc = age_tag_sample.main(extra)
    return age_tag_uncertain.main(extra) or rc


if __name__ == "__main__":
    sys.exit(main())
