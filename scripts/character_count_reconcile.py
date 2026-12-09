#!/usr/bin/env python3
"""Recount post_category_count in batches and overwrite it (#239, docs/notes/character-coverage-count.md rev2; generalised
from characters to every counted category in 0254, #256/#274 — the name stays so its unit and status keep theirs).

The first pass after migrations 0247 and 0254 is the first fill; afterwards it runs weekly to check the triggers kept the count.
Each batch takes its posts with FOR NO KEY UPDATE in post_id order (the same order the tagger's completions take them),
replaces their rows with a recount from post_tag, and records where it got to — so it can stop and continue. A batch
whose recount differs from what the triggers kept is drift: counted, reported as kura-status/1, and worth finding the
cause of (a trigger missed a path), not only fixing.

    scripts/character_count_reconcile.py               continue the pass (start one if the last one completed)
    scripts/character_count_reconcile.py --new-pass    start over from the first post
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

BATCH = 5000
COUNTED = "SELECT category_id FROM post_category_count_category"

RECOUNT = f"""
WITH fresh AS (
    SELECT pt.post_id, t.category_id, count(*)::int AS n FROM post_tag pt JOIN tag t ON t.id = pt.tag_id
    WHERE t.category_id IN ({COUNTED}) AND pt.post_id BETWEEN :lo AND :hi GROUP BY pt.post_id, t.category_id
), cur AS (
    SELECT post_id, category_id, n FROM post_category_count WHERE post_id BETWEEN :lo AND :hi
), drift AS (
    SELECT coalesce(jsonb_object_agg(c.name, d.n), '{{}}') AS by_category, coalesce(sum(d.n), 0)::int AS d
    FROM (SELECT category_id, count(*)::int AS n FROM fresh FULL JOIN cur USING (post_id, category_id)
          WHERE fresh.n IS DISTINCT FROM cur.n GROUP BY category_id) d JOIN tag_category c ON c.id = d.category_id
), gone AS (
    DELETE FROM post_category_count p WHERE p.post_id BETWEEN :lo AND :hi
      AND NOT EXISTS (SELECT 1 FROM fresh f WHERE f.post_id = p.post_id AND f.category_id = p.category_id) RETURNING 1
), put AS (
    INSERT INTO post_category_count AS p (post_id, category_id, n)
    SELECT post_id, category_id, n FROM fresh ORDER BY post_id, category_id
    ON CONFLICT (post_id, category_id) DO UPDATE SET n = EXCLUDED.n WHERE p.n IS DISTINCT FROM EXCLUDED.n RETURNING 1
)
SELECT (SELECT d FROM drift) AS drift, (SELECT by_category FROM drift) AS by_category,
       (SELECT count(*) FROM gone) AS gone, (SELECT count(*) FROM put) AS put
"""

ADD_DRIFT = """UPDATE post_category_count_pass SET next_post_id = :next, drift = drift + :d,
    drift_by_category = (SELECT coalesce(jsonb_object_agg(key, n), '{}') FROM (
        SELECT key, sum(value::int)::int AS n FROM (SELECT * FROM jsonb_each_text(drift_by_category)
                                                    UNION ALL SELECT * FROM jsonb_each_text(CAST(:by AS jsonb))) x
        GROUP BY key) y)
    WHERE id = 1"""


async def run(db, *, new_pass: bool = False, batch: int = BATCH, max_batches: int | None = None) -> dict:
    """Run batches until the pass completes (or max_batches); returns what it did."""
    from sqlalchemy import text
    if new_pass:
        await db.execute(text("UPDATE post_category_count_pass SET started_at = now(), next_post_id = 0, drift = 0, "
                              "drift_by_category = '{}' WHERE id = 1"))
        await db.commit()
    done = drift = 0
    by: dict[str, int] = {}
    while max_batches is None or done < max_batches:
        lo = (await db.execute(text("SELECT next_post_id FROM post_category_count_pass WHERE id = 1"))).scalar_one()
        ids = [r[0] for r in await db.execute(text(
            "SELECT id FROM post WHERE id >= :lo ORDER BY id LIMIT :n FOR NO KEY UPDATE"), {"lo": lo, "n": batch})]
        if not ids:
            await db.execute(text("UPDATE post_category_count_pass SET completed_at = now(), next_post_id = 0 "
                                  "WHERE id = 1"))
            await db.commit()
            return {"batches": done, "drift": drift, "drift_by_category": await _counted(db, by), "completed": True}
        row = dict((await db.execute(text(RECOUNT), {"lo": lo, "hi": ids[-1]})).mappings().one())
        if isinstance(row["by_category"], str):
            row["by_category"] = json.loads(row["by_category"])
        await db.execute(text(ADD_DRIFT), {"next": ids[-1] + 1, "d": row["drift"], "by": json.dumps(row["by_category"])})
        await db.commit()
        done += 1
        drift += row["drift"]
        for k, v in row["by_category"].items():
            by[k] = by.get(k, 0) + int(v)
    return {"batches": done, "drift": drift, "drift_by_category": await _counted(db, by), "completed": False}


async def _counted(db, by: dict) -> dict:
    """Drift for every counted category, 0 included (each one is a status row)."""
    from sqlalchemy import text
    names = [r[0] for r in await db.execute(text(
        "SELECT c.name FROM post_category_count_category k JOIN tag_category c ON c.id = k.category_id ORDER BY c.name"))]
    return {n: by.get(n, 0) for n in names}


def write_status(result: dict, path: Path | None = None) -> None:
    """kura-status/1: one row per counted category (tagger:<category>_count_drift — the character row keeps its name),
    error when a completed pass found drift (a trigger missed a path)."""
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path or state_dir / "kura" / "status" / "kura-character-count.json"
    host = socket.gethostname()
    by = result.get("drift_by_category") or {"character": result["drift"]}
    rows = [{"host": host, "kind": "dashboard_alarm", "name": f"tagger:{name}_count_drift",
             "declared": 0, "observed": n, "state": "error" if n else "ok"} for name, n in sorted(by.items())]
    state = "error" if any(r["state"] == "error" for r in rows) else "ok"
    doc = {"schema": "kura-status/1", "app": "kura-character-count", "host": host, "project": "kura",
           "at": datetime.now().astimezone().isoformat(timespec="seconds"), "state": state, "rows": rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--new-pass", action="store_true")
    a.add_argument("--batch", type=int, default=BATCH)
    args = a.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    started = time.monotonic()
    async with async_session() as db:
        await db.execute(text("SET statement_timeout = '30s'"))
        await db.execute(text("SET lock_timeout = '2s'"))
        result = await run(db, new_pass=args.new_pass, batch=args.batch)
    result["s"] = round(time.monotonic() - started, 1)
    if result["completed"]:
        write_status(result)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
