#!/usr/bin/env python3
"""Generated images without provenance, counted (#305, #296 design §4; design: comfy-provenance-count.md).

Posts tagged comfyui or ai-generated, split by the read_from of their post_generation row, and those with none. It is
read-only and takes ~0.1 s. The record is kura-status/1 `kura-comfy-provenance`.

Red is only for posts made after --since that have no row: once every writer records provenance, a new output without
it is a regression. Before --since is given, the record is information only (state ok), because Wan has no writer yet
and the writers are still moving (refusing at upload comes after them).

    scripts/comfy_provenance_count.py                     count and report
    scripts/comfy_provenance_count.py --since 2026-12-20  also red for newer posts without provenance
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TAGS = ("comfyui", "ai-generated")
COUNT = """
WITH t AS (SELECT DISTINCT pt.post_id FROM post_tag pt JOIN tag_name n ON n.tag_id = pt.tag_id
           WHERE lower(n.name) = ANY(:tags))
SELECT coalesce(pg.read_from, '') AS read_from, count(*) AS n, max(t.post_id) AS newest
FROM t LEFT JOIN post_generation pg ON pg.post_id = t.post_id GROUP BY 1
"""
NEW_WITHOUT = """
SELECT count(*) FROM post p
WHERE p.creation_time >= :since
  AND EXISTS (SELECT 1 FROM post_tag pt JOIN tag_name n ON n.tag_id = pt.tag_id
              WHERE pt.post_id = p.id AND lower(n.name) = ANY(:tags))
  AND NOT EXISTS (SELECT 1 FROM post_generation pg WHERE pg.post_id = p.id)
"""


async def count(db, since: date | None) -> dict:
    from sqlalchemy import text
    rows = (await db.execute(text(COUNT), {"tags": list(TAGS)})).mappings().all()
    by = {r["read_from"] or None: (int(r["n"]), r["newest"]) for r in rows}
    out = {"by_read_from": {k: v[0] for k, v in by.items() if k},
           "without": by.get(None, (0, None))[0], "newest_without": by.get(None, (0, None))[1],
           "since": since.isoformat() if since else None, "new_without": None}
    if since:
        out["new_without"] = int((await db.execute(text(NEW_WITHOUT), {"tags": list(TAGS), "since": since})).scalar_one())
    return out


def status(result: dict, host: str, at: str) -> dict:
    total = result["without"] + sum(result["by_read_from"].values())
    parts = ", ".join(f"{k} {v}" for k, v in sorted(result["by_read_from"].items(), key=lambda kv: -kv[1]))
    detail = (f"{total} generated posts: without provenance {result['without']}"
              + (f" (newest post {result['newest_without']})" if result["newest_without"] else "") + f"; with: {parts}")
    rows = [{"host": host, "kind": "dashboard_alarm", "name": "comfy:without_provenance", "declared": None,
             "observed": result["without"], "state": "ok"}]
    state = "ok"
    if result["since"]:
        bad = bool(result["new_without"])
        rows.append({"host": host, "kind": "dashboard_alarm", "name": "comfy:new_without_provenance", "declared": 0,
                     "observed": result["new_without"], "state": "error" if bad else "ok"})
        detail += f"; since {result['since']} without: {result['new_without']}"
        state = "error" if bad else "ok"
    return {"schema": "kura-status/1", "app": "kura-comfy-provenance", "host": host, "project": "kura", "at": at,
            "state": state, "detail": detail, "rows": rows, "counts": result}


def write(doc: dict, path: Path | None = None) -> Path:
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path or state_dir / "kura" / "status" / "kura-comfy-provenance.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1, default=str))
    os.replace(tmp, path)
    return path


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--since", type=date.fromisoformat)
    args = a.parse_args(argv)
    from api.db.session import async_session
    async with async_session() as db:
        result = await count(db, args.since)
    doc = status(result, socket.gethostname(), datetime.now().astimezone().isoformat(timespec="seconds"))
    write(doc)
    print(doc["detail"])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
