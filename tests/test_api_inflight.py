"""api/inflight.py: what a worker is busy with when the pool runs out or a request runs long."""
import asyncio
import logging

import pytest
from sqlalchemy.exc import TimeoutError as PoolTimeout

from api import inflight


def test_a_pool_timeout_logs_the_oldest_requests_in_flight(caplog):
    async def slow(scope, receive, send):
        await asyncio.sleep(0.05)

    async def starved(scope, receive, send):
        raise PoolTimeout("QueuePool limit of size 5 overflow 10 reached")

    async def run():
        inflight._last_pool_dump[0] = 0
        long_one = asyncio.create_task(inflight.InflightMiddleware(slow)({"type": "http", "method": "POST", "path": "/api/acquisition/upload"}, None, None))
        await asyncio.sleep(0.01)
        with pytest.raises(PoolTimeout):
            await inflight.InflightMiddleware(starved)({"type": "http", "method": "POST", "path": "/api/internal/tagging/complete"}, None, None)
        await long_one
    with caplog.at_level(logging.ERROR, logger="kura.inflight"):
        asyncio.run(run())
    assert "pool exhausted" in caplog.text and "POST /api/acquisition/upload" in caplog.text
    assert inflight._INFLIGHT == {}


def test_a_long_request_is_reported_once():
    inflight._INFLIGHT.clear(); inflight._REPORTED.clear()
    inflight._INFLIGHT[1] = ("GET", "/api/collector-next/export", 0.0)
    inflight._INFLIGHT[2] = ("GET", "/api/posts", 50.0)
    assert inflight.long_requests(now=lambda: 70.0) == ["GET /api/collector-next/export 70s"]
    assert inflight.long_requests(now=lambda: 200.0) == ["GET /api/posts 150s"]
    assert inflight.long_requests(now=lambda: 300.0) == []
    inflight._INFLIGHT.clear(); inflight._REPORTED.clear()
