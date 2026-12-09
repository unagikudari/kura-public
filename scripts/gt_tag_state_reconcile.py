#!/usr/bin/env python3
"""Judge every GT label again and recount every tag's teaching labels; correct what differs, report drift (#283, 0259;
docs/notes/tagger-counts-and-works-schema.md 2).

Tag by tag (tag_id order), each in its own short transaction:
1. the tag's state row is locked (the triggers lock it in the same order, so a label written meanwhile waits for this
   commit and then recounts), and the tag is counted from its labels and the current tagger_gt_withheld — a state that
   differs is tagger:gt_state_drift (a path the triggers missed);
2. every label of the tag is judged again with the triggers' own tagger_gt_judge (the rule lives there only) — labels
   whose reasons changed are tagger:gt_withheld_drift — and the tag is recounted.

Reported as kura-status/1. --first is the fill after the migration: everything differs, nothing is an error.

    scripts/gt_tag_state_reconcile.py            correct and report
    scripts/gt_tag_state_reconcile.py --first    the first fill (drift reported, not an error)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TAGS = "SELECT tag_id FROM tagger_gt_label UNION SELECT tag_id FROM tagger_gt_tag_state ORDER BY 1"
ENSURE = "INSERT INTO tagger_gt_tag_state (tag_id) VALUES (:tag) ON CONFLICT (tag_id) DO NOTHING"
LOCK = "SELECT 1 FROM tagger_gt_tag_state WHERE tag_id = :tag FOR UPDATE"
STATE_DIFFERS = """
SELECT (s.positive, s.negative, s.human_positive, s.human_negative, s.label_hash) IS DISTINCT FROM
       (f.positive, f.negative, f.human_positive, f.human_negative, f.label_hash)
FROM tagger_gt_tag_state s, (
    SELECT count(*) FILTER (WHERE g.verdict = 'positive')::int AS positive,
           count(*) FILTER (WHERE g.verdict = 'negative')::int AS negative,
           count(*) FILTER (WHERE g.verdict = 'positive' AND g.derived_from = 'human_correction')::int AS human_positive,
           count(*) FILTER (WHERE g.verdict = 'negative' AND g.derived_from = 'human_correction')::int AS human_negative,
           coalesce(bit_xor(hashtextextended(g.post_id || ':' || g.verdict || ':' || g.derived_from, 0)), 0) AS label_hash
    FROM tagger_gt_label g
    WHERE g.tag_id = :tag
      AND NOT EXISTS (SELECT 1 FROM tagger_gt_withheld w WHERE w.tag_id = g.tag_id AND w.post_id = g.post_id)) f
WHERE s.tag_id = :tag
"""
JUDGE = """SELECT tagger_gt_judge(coalesce(array_agg(tag_id), '{}'), coalesce(array_agg(post_id), '{}'), ARRAY[CAST(:tag AS integer)])
           FROM tagger_gt_label WHERE tag_id = :tag"""


async def run(db) -> dict:
    from sqlalchemy import text
    tags = [r[0] for r in await db.execute(text(TAGS))]
    await db.commit()
    state = withheld = 0
    for tag in tags:
        await db.execute(text(ENSURE), {"tag": tag})
        await db.execute(text(LOCK), {"tag": tag})
        state += int(bool((await db.execute(text(STATE_DIFFERS), {"tag": tag})).scalar_one()))
        withheld += (await db.execute(text(JUDGE), {"tag": tag})).scalar_one()
        await db.commit()
    return {"gt_state_drift": state, "gt_withheld_drift": withheld, "tags": len(tags)}


def write_status(result: dict, *, first: bool = False, path: Path | None = None) -> None:
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path or state_dir / "kura" / "status" / "kura-gt-tag-state.json"
    host = socket.gethostname()
    rows = [{"host": host, "kind": "dashboard_alarm", "name": f"tagger:{name}", "declared": 0, "observed": result[name],
             "state": "error" if result[name] and not first else "ok"}
            for name in ("gt_state_drift", "gt_withheld_drift")]
    doc = {"schema": "kura-status/1", "app": "kura-gt-tag-state", "host": host, "project": "kura",
           "at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "state": "error" if any(r["state"] == "error" for r in rows) else "ok", "rows": rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--first", action="store_true")
    args = a.parse_args(argv)
    from api.db.session import async_session
    started = time.monotonic()
    async with async_session() as db:
        out = await run(db)
    write_status(out, first=args.first)
    print(json.dumps({**out, "first": args.first, "seconds": round(time.monotonic() - started, 1)}))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
