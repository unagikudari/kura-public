"""kura-cc-web → kura-cc-tagger (kuralead 2026-12-05): EXPLAIN the statements of /api/posts?query=<q>&limit=40.

For whoever holds DB read access (kura-cc-tagger on primary), with the API's environment:
    XDG_STATE_HOME=$(mktemp -d) ~/.local/share/kura-api/venv/bin/python scripts/devtools/explain_search.py 1girl solo
(it puts the repository on sys.path itself; the /tmp copy of 2026-12-05 needed PYTHONPATH=~/kura).

It calls the real handler (read-only: SELECTs only; the totals snapshot goes to the temp XDG_STATE_HOME), records every
statement it sends with its parameters and the time it took, then runs EXPLAIN (ANALYZE, BUFFERS) on each SELECT that
took >= 5 ms, with the same parameters. Output: plain text on stdout (statement, params, ms, plan).
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import event


async def one(query):
    from api.db.session import async_session, engine
    from api.routers import posts

    seen = []

    def before(conn, cursor, statement, parameters, context, executemany):
        conn.info.setdefault("t0", []).append(time.perf_counter())

    def after(conn, cursor, statement, parameters, context, executemany):
        t0 = conn.info["t0"].pop()
        seen.append((statement, parameters, (time.perf_counter() - t0) * 1000))

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    event.listen(engine.sync_engine, "after_cursor_execute", after)
    try:
        for attempt in (1, 2):          # the second run is the one that matters (warm cache, totals from the snapshot)
            seen.clear()
            async with async_session() as db:
                t = time.perf_counter()
                await posts.list_posts(localize=False, query=query, offset=0, limit=40, sort="", dir="desc", db=db,
                                       auth_user=None, safe=False, response=None)
                total = (time.perf_counter() - t) * 1000
        print(f"===== query={query!r} handler {total:.1f} ms, {len(seen)} statements =====")
        slow = [(s, p, ms) for s, p, ms in seen]
        for s, p, ms in slow:
            print(f"--- {ms:.1f} ms\n{s}\nparams={p!r}")
        async with engine.connect() as conn:
            for s, p, ms in slow:
                if ms < 5 or not s.lstrip().upper().startswith("SELECT"):
                    continue
                plan = await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + s, p)
                print(f"### EXPLAIN ({ms:.1f} ms in the handler)\n" + "\n".join(r[0] for r in plan))
            await conn.rollback()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)
        event.remove(engine.sync_engine, "after_cursor_execute", after)


async def main():
    for q in sys.argv[1:] or ["1girl"]:
        await one(q)


asyncio.run(main())
