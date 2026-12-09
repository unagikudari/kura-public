"""#579 (12-07): a request that runs Python without awaiting holds its worker's event loop, and every other request
there waits — invisible to busy, which counts in-flight requests only at a request's start and end. The probe wakes
every tick; a late wake becomes one line naming what was in flight and what finished during the stall."""
from __future__ import annotations

import asyncio
import time

from api import inflight


def test_a_blocking_request_is_named_in_the_stall_line():
    lines = []

    async def app(scope, receive, send):
        if scope["path"] == "/api/post/12/tag-provenance":
            time.sleep(0.25)                        # Python without an await: holds the loop
        else:
            await asyncio.sleep(0.4)                # an innocent request waiting beside it
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = inflight.InflightMiddleware(app)

    async def call(path):
        async def receive():
            return {"type": "http.request"}

        async def send(_message):
            pass
        await middleware({"type": "http", "method": "GET", "path": path, "headers": []}, receive, send)

    async def scenario():
        probe = asyncio.create_task(inflight.watch_loop(tick=0.02, threshold=0.1, record=lines.append))
        await asyncio.sleep(0.05)
        waiting = asyncio.create_task(call("/api/posts"))
        await asyncio.sleep(0.01)
        await call("/api/post/12/tag-provenance")
        await asyncio.sleep(0.05)
        probe.cancel()
        await waiting

    asyncio.run(scenario())
    assert len(lines) == 1, lines
    line = lines[0]
    assert 200 <= line["lag_ms"] < 400
    assert ["GET", "/api/post/N/tag-provenance"] == line["finished"][0][:2] and line["finished"][0][2] >= 250
    assert [r[:2] for r in line["inflight"]] == [["GET", "/api/posts"]]


def test_no_line_without_a_stall_and_lines_are_capped():
    lines = []

    async def scenario():
        probe = asyncio.create_task(inflight.watch_loop(tick=0.01, threshold=0.1, record=lines.append))
        await asyncio.sleep(0.1)
        probe.cancel()

    asyncio.run(scenario())
    assert lines == []
    assert inflight.STALL_LINES_PER_MIN == 30
