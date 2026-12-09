#!/usr/bin/env python3
"""Load a nodes.json declaration into the node tables once (#197, 0256), then check the export equals the file.

Refuses when kura_node already has rows (the tables are the source after this; change them with
PUT /api/nodes/{machine}/settings/{key}). Every value is checked against schema/node_settings.json first, and nothing
is written when one fails. --dry-run checks without writing."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def run(a) -> int:
    from sqlalchemy import text
    from api import node_registry
    from api.db.session import async_session
    doc = json.loads(Path(a.file).read_text())
    bad = [f"{m}: {w}" for m, s in doc["nodes"].items() for k, v in s.items() if (w := node_registry.check_value(k, v))]
    if bad:
        print("refused: values that do not match schema/node_settings.json:\n  " + "\n  ".join(bad))
        return 2
    relation = node_registry.review_relations(Path(a.review_registry)) if a.review_registry else {}
    async with async_session() as db:
        if (await db.execute(text("SELECT count(*) FROM kura_node"))).scalar_one():
            print("refused: kura_node already has rows — the tables are the source now (PUT /api/nodes/…)")
            return 2
        if (await db.execute(text("SELECT 1 FROM kura_task WHERE id = :t"), {"t": a.task})).first() is None:
            print(f"refused: no task {a.task}")
            return 2
        for sql, p in node_registry.import_statements(doc, relation, by=a.by, why=a.why, task=a.task):
            await db.execute(text(sql), p)
        got = await node_registry.export(db)
        if got != doc:
            await db.rollback()
            print("refused: the export would differ from the file — nothing written")
            return 2
        if a.dry_run:
            await db.rollback()
            print(f"dry run: {len(doc['nodes'])} nodes would load, and the export equals the file")
            return 0
        await db.commit()
    print(f"loaded {len(doc['nodes'])} nodes; relations {relation or '(none read)'}; the export equals the file")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", required=True, help="the nodes.json to load")
    ap.add_argument("--task", type=int, required=True, help="the kura_task this load is for")
    ap.add_argument("--by", required=True, help="who loads it (recorded as set_by)")
    ap.add_argument("--why", default="first load of the node declaration from nodes.json")
    ap.add_argument("--review-registry", help="Review's registry/ directory (machines.json, owned-machines.json)")
    ap.add_argument("--dry-run", action="store_true")
    return asyncio.run(run(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
