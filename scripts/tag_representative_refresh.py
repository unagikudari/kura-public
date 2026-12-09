#!/usr/bin/env python3
"""Keep tag_representative (0252, #255): up to four representative posts per used tag, chosen the way /api/tags chose
them per page — a bounded sample of the tag's posts, visible, not monochrome/greyscale/comic; when the sample holds
none of those, one plain visible post.

    scripts/tag_representative_refresh.py           the tags with no row or a row older than a day, most used first
    scripts/tag_representative_refresh.py --full    every used tag; completing it lets /api/tags read the table

Batches of BATCH tags, each its own transaction. Tags whose posts are all gone lose their row.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BATCH = 200
SCAN = 96          # posts sampled per tag (as the per-page search did)
KEEP = 4           # candidates kept per tag: the reader skips ones already used on its page or no longer visible
STALE = "1 day"


def choose_sql() -> str:
    from api.services.pool_visibility import post_visible_sql
    return f"""
        SELECT u.id,
          ARRAY(SELECT p.id FROM (
              SELECT pt.post_id FROM post_tag pt WHERE pt.tag_id = u.id ORDER BY pt.post_id LIMIT :scan
            ) sample JOIN post p ON p.id = sample.post_id
            WHERE p.status = 'ok' AND {post_visible_sql("p.id")}
              AND NOT EXISTS (SELECT 1 FROM post_tag x JOIN tag_name n ON n.tag_id = x.tag_id
                              WHERE x.post_id = p.id AND n.name IN ('monochrome','greyscale','comic'))
            ORDER BY p.id LIMIT :keep) AS colors,
          (SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id = pt.post_id
            WHERE pt.tag_id = u.id AND p.status = 'ok' AND {post_visible_sql("p.id")}
            ORDER BY pt.post_id LIMIT 1) AS fallback
        FROM unnest(CAST(:ids AS int[])) AS u(id)"""


def rows_for(chosen) -> tuple[list[dict], list[int]]:
    """(rows to upsert, tag ids to drop) from (tag_id, colors, fallback) tuples."""
    put, drop = [], []
    for tid, colors, fallback in chosen:
        colors = list(colors or [])[:KEEP]
        if colors:
            put.append({"t": tid, "p": colors, "c": True})
        elif fallback is not None:
            put.append({"t": tid, "p": [fallback], "c": False})
        else:
            drop.append(tid)
    return put, drop


async def run(db, *, full: bool = False, max_tags: int | None = None, batch: int = BATCH) -> dict:
    from sqlalchemy import bindparam, text
    from sqlalchemy.dialects.postgresql import ARRAY
    from sqlalchemy import Integer
    if full:
        await db.execute(text("UPDATE tag_representative_pass SET started_at = now() WHERE id = 1"))
        await db.commit()
        pending = "true"
    else:
        pending = f"(r.tag_id IS NULL OR r.refreshed_at < now() - interval '{STALE}')"
    ids = [r[0] for r in await db.execute(text(
        f"SELECT t.id FROM tag t LEFT JOIN tag_representative r ON r.tag_id = t.id "
        f"WHERE coalesce(t.post_count, 0) > 0 AND {pending} ORDER BY t.post_count DESC, t.id"
        + (" LIMIT :n" if max_tags else "")), {"n": max_tags} if max_tags else {})]
    gone = (await db.execute(text(            # unused tags, and tags that no longer exist (no FK to tag)
        "DELETE FROM tag_representative r WHERE NOT EXISTS "
        "(SELECT 1 FROM tag t WHERE t.id = r.tag_id AND coalesce(t.post_count, 0) > 0)"))).rowcount
    await db.commit()
    choose = text(choose_sql())
    upsert = text("""
        INSERT INTO tag_representative AS r (tag_id, post_ids, colored, refreshed_at)
        SELECT x.t, ARRAY(SELECT jsonb_array_elements_text(x.p)::int), x.c, now()
        FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(t int, p jsonb, c boolean)
        ON CONFLICT (tag_id) DO UPDATE SET post_ids = EXCLUDED.post_ids, colored = EXCLUDED.colored,
                                           refreshed_at = EXCLUDED.refreshed_at""")
    drop = text("DELETE FROM tag_representative WHERE tag_id = ANY(:ids)").bindparams(
        bindparam("ids", type_=ARRAY(Integer)))
    put_n = drop_n = 0
    for i in range(0, len(ids), batch):
        part = ids[i:i + batch]
        chosen = (await db.execute(choose, {"ids": part, "scan": SCAN, "keep": KEEP})).all()
        put, dropped = rows_for(chosen)
        if put:
            await db.execute(upsert, {"rows": json.dumps(put)})
        if dropped:
            await db.execute(drop, {"ids": dropped})
        await db.commit()
        put_n += len(put)
        drop_n += len(dropped)
    if full:
        await db.execute(text("UPDATE tag_representative_pass SET completed_at = now() WHERE id = 1"))
        await db.commit()
    return {"tags": len(ids), "kept": put_n, "dropped": drop_n + (gone or 0), "full": full}


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--full", action="store_true")
    a.add_argument("--max", type=int, default=None, help="at most this many tags (most used first)")
    args = a.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    started = time.monotonic()
    async with async_session() as db:
        await db.execute(text("SET statement_timeout = '60s'"))
        await db.execute(text("SET lock_timeout = '2s'"))
        result = await run(db, full=args.full, max_tags=args.max)
    result["s"] = round(time.monotonic() - started, 1)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
