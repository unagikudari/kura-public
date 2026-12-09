#!/usr/bin/env python3
"""One-time move of Kura 1.0's human observations into human_observation (0239, #219; owner 2026-12-05 retired Kura 1.0,
kuralead: only what a person recorded, as recorded).

Moved: kura1 observations with producer_kind 'human', event_type 'human_annotation', producer_ref 'desk' (the
annotation screen's annotator) that no retraction points at — with their domain detail row (obs_<domain>), the
person they are about (subject_ref) and the Kura post (from the blob path posts/<id>_…). observed_by is kura1's
record ('desk (kura1 annotate UI)'), never 'owner'. Not moved: machine rows (desk-via-kura-blush, smoke tests),
retractions (kura1 recorded no writer for them) and the rows they retract — they stay in the dump.

One transaction; without --apply it rolls back after printing the counts.
  scripts/human_observation_import.py --kura1-url postgresql://desk@127.0.0.1:5541/kura1 [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from api.db.appname import server_settings  # noqa: E402  (kura #437)
DOMAINS = ("body_region", "attribute", "identity", "relation", "pose", "scene_descriptor", "object")
OBSERVED_BY = "desk (kura1 annotate UI)"

READ = """
SELECT o.uuid::text, o.domain, o.subject_ref, o.observed_at, b.external_ref,
       to_jsonb(d) - 'observation_id' AS detail
  FROM kura.observation o
  JOIN kura.asset a ON a.scene_id = o.scene_id
  JOIN kura.blob b ON b.id = a.blob_id
  LEFT JOIN LATERAL (SELECT * FROM kura.{table} x WHERE x.observation_id = o.id) d ON true
 WHERE o.producer_kind = 'human' AND o.event_type = 'human_annotation' AND o.producer_ref = 'desk'
   AND o.domain = $1
   AND NOT EXISTS (SELECT 1 FROM kura.observation r WHERE r.retracts_id = o.id)
 ORDER BY o.id
"""


def strip_nulls(d):
    return {k: v for k, v in (d or {}).items() if v is not None}


def post_id(external_ref: str) -> int:
    m = re.search(r"/posts/(\d+)_", external_ref or "")
    if not m:
        raise ValueError(f"not a Kura post path: {external_ref!r}")
    return int(m.group(1))


async def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kura1-url", required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    import asyncpg
    rows = []
    k1 = await asyncpg.connect(args.kura1_url, server_settings=server_settings())
    try:
        async with k1.transaction(readonly=True):
            for dom in DOMAINS:
                for r in await k1.fetch(READ.format(table=f"obs_{dom}"), dom):
                    detail = r["detail"]
                    rows.append((dom, r["uuid"], r["domain"], r["subject_ref"], r["observed_at"], r["external_ref"],
                                 json.loads(detail) if isinstance(detail, str) else detail))
    finally:
        await k1.close()
    from sqlalchemy import text
    from api.db.session import async_session
    report = {"apply": args.apply, "read": len(rows)}
    async with async_session() as db:
        posts = {post_id(r[5]) for r in rows}
        present = set((await db.execute(text("SELECT id FROM post WHERE id = ANY(:ids)"), {"ids": sorted(posts)})).scalars().all())
        missing = sorted(posts - present)
        if missing:
            raise SystemExit(f"posts missing in Kura: {missing[:20]}")
        inserted = 0
        for dom, uuid, _d, subject, observed_at, ext, detail in rows:
            got = (await db.execute(text(
                "SELECT human_observation_record(:p, :dom, :s, CAST(:d AS jsonb), :by, :at, NULL, NULL, 'kura1', :ref)"),
                {"p": post_id(ext), "dom": dom, "s": subject, "d": json.dumps(strip_nulls(detail), ensure_ascii=False, default=str),
                 "by": OBSERVED_BY, "at": observed_at, "ref": f"kura1:observation:{uuid}"})).scalar()
            inserted += got is not None
        by_domain = dict((await db.execute(text("SELECT domain, count(*) FROM human_observation_current WHERE source='kura1' GROUP BY 1"))).all())
        report.update({"inserted": inserted, "posts": len(posts), "current_by_domain": by_domain,
                       "current_total": sum(by_domain.values())})
        if args.apply:
            await db.commit(); report["committed"] = True
        else:
            await db.rollback(); report["committed"] = False
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    from ops.install.node_files import node_file  # kura #91: api/env from the main checkout, also from a worktree
    _env = node_file("api/env")
    for line in _env.read_text().splitlines() if _env.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
    asyncio.run(main())
