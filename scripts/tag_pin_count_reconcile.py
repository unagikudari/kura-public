#!/usr/bin/env python3
"""Recount tag_pin_count and post_tag_pin_machine from their sources, correct them, report drift (#282, 0258;
docs/notes/tagger-counts-and-works-schema.md 1).

Two steps, daily:

1. The machine marks, in batches of pins (post_id, tag_id order, each batch its own short transaction): recomputed
   from each post's post_tag_audit rows, marks that differ are written, and the batch's tags are recounted with the
   triggers' own tag_pin_count_recount (locks in tag_id order). Pins are not locked: a person's pin is never made to
   wait for this pass (a pin removed meanwhile fails the batch's foreign key — the batch is read again).
2. tag_pin_count, in one short transaction: every count row is locked in tag_id order (the triggers update them in the
   same order, so a pin written meanwhile waits for this commit and then recounts its own tags), the pins are counted
   per tag and every row that differs is overwritten.

A difference is drift — a path the triggers missed — and is reported as kura-status/1 (tagger:pin_count_drift = tags
whose counts differed, tagger:pin_machine_flag_drift = marks that differed). --first is the fill after the migration:
everything differs, nothing is an error.

    scripts/tag_pin_count_reconcile.py            correct and report
    scripts/tag_pin_count_reconcile.py --first    the first fill (drift reported, not an error)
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

BATCH = 2000

MARKS = """
WITH batch AS (
    SELECT post_id, tag_id FROM post_tag_pin WHERE (post_id, tag_id) > (:post, :tag) ORDER BY post_id, tag_id LIMIT :n
), want AS MATERIALIZED (
    SELECT b.post_id, b.tag_id,
           EXISTS (SELECT 1 FROM post_tag_audit a WHERE a.post_id = b.post_id AND a.actor_type <> 'human'
                   AND a.added_tags && ARRAY(SELECT tn.name::text FROM tag_name tn WHERE tn.tag_id = b.tag_id)) AS machine,
           EXISTS (SELECT 1 FROM post_tag_pin_machine m WHERE m.post_id = b.post_id AND m.tag_id = b.tag_id) AS marked
    FROM batch b
), mark AS (
    INSERT INTO post_tag_pin_machine (post_id, tag_id) SELECT post_id, tag_id FROM want WHERE machine AND NOT marked
    ORDER BY post_id, tag_id ON CONFLICT DO NOTHING
), unmark AS (
    DELETE FROM post_tag_pin_machine m USING want w
    WHERE m.post_id = w.post_id AND m.tag_id = w.tag_id AND w.marked AND NOT w.machine
)
SELECT (SELECT post_id FROM batch ORDER BY post_id DESC, tag_id DESC LIMIT 1) AS post,
       (SELECT tag_id FROM batch ORDER BY post_id DESC, tag_id DESC LIMIT 1) AS tag,
       (SELECT count(*) FROM want WHERE machine <> marked) AS fixed,
       ARRAY(SELECT DISTINCT tag_id FROM want WHERE machine <> marked) AS tags
"""

ENSURE_ROWS = """INSERT INTO tag_pin_count (tag_id) SELECT DISTINCT tag_id FROM post_tag_pin ORDER BY tag_id
                 ON CONFLICT (tag_id) DO NOTHING"""
LOCK_ROWS = "SELECT tag_id FROM tag_pin_count ORDER BY tag_id FOR UPDATE"
COUNTS = """
WITH fresh AS (
    SELECT p.tag_id, count(*) FILTER (WHERE p.state = 'present')::int AS present,
           count(*) FILTER (WHERE p.state = 'absent')::int AS absent,
           count(m.post_id) FILTER (WHERE p.state = 'present')::int AS machine_present,
           count(m.post_id) FILTER (WHERE p.state = 'absent')::int AS machine_absent
    FROM post_tag_pin p LEFT JOIN post_tag_pin_machine m USING (post_id, tag_id) GROUP BY p.tag_id
), want AS (
    SELECT c.tag_id, coalesce(f.present, 0) AS present, coalesce(f.absent, 0) AS absent,
           coalesce(f.machine_present, 0) AS machine_present, coalesce(f.machine_absent, 0) AS machine_absent
    FROM tag_pin_count c LEFT JOIN fresh f USING (tag_id)
), fixed AS (
    UPDATE tag_pin_count c SET present = w.present, absent = w.absent, machine_present = w.machine_present,
           machine_absent = w.machine_absent
    FROM want w WHERE c.tag_id = w.tag_id
      AND (c.present, c.absent, c.machine_present, c.machine_absent)
          IS DISTINCT FROM (w.present, w.absent, w.machine_present, w.machine_absent)
    RETURNING 1
)
SELECT count(*) FROM fixed
"""


async def run(db, *, batch: int = BATCH) -> dict:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    marks, post, tag, retried = 0, -1, -1, 0
    while True:
        try:
            row = (await db.execute(text(MARKS), {"post": post, "tag": tag, "n": batch})).mappings().one()
            if row["tags"]:
                await db.execute(text("SELECT tag_pin_count_recount(CAST(:tags AS integer[]))"), {"tags": row["tags"]})
            await db.commit()
        except IntegrityError:          # a pin of the batch was removed meanwhile; read the batch again
            await db.rollback()
            retried += 1
            if retried > 5:
                raise
            continue
        if row["post"] is None:
            break
        post, tag, marks = row["post"], row["tag"], marks + row["fixed"]
    await db.execute(text("SET LOCAL lock_timeout = '10s'"))
    await db.execute(text(ENSURE_ROWS))
    await db.execute(text(LOCK_ROWS))
    counts = (await db.execute(text(COUNTS))).scalar_one()
    await db.commit()
    return {"pin_count_drift": counts, "pin_machine_flag_drift": marks}


def write_status(result: dict, *, first: bool = False, path: Path | None = None) -> None:
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path or state_dir / "kura" / "status" / "kura-tag-pin-count.json"
    host = socket.gethostname()
    rows = [{"host": host, "kind": "dashboard_alarm", "name": f"tagger:{name}", "declared": 0, "observed": n,
             "state": "error" if n and not first else "ok"} for name, n in sorted(result.items())]
    doc = {"schema": "kura-status/1", "app": "kura-tag-pin-count", "host": host, "project": "kura",
           "at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "state": "error" if any(r["state"] == "error" for r in rows) else "ok", "rows": rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--first", action="store_true")
    a.add_argument("--batch", type=int, default=BATCH)
    args = a.parse_args(argv)
    from api.db.session import async_session
    started = time.monotonic()
    async with async_session() as db:
        out = await run(db, batch=args.batch)
    write_status(out, first=args.first)
    print(json.dumps({**out, "first": args.first, "seconds": round(time.monotonic() - started, 1)}))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
