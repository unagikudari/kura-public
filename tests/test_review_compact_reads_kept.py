"""#488 (12-06): the review screen reads the blocked tags the dashboard timer keeps; it counts them only when the kept
row is missing or stale (~1 s cold per request before)."""
from __future__ import annotations

import asyncio
import datetime as dt

from api.services import dashboard_learning as L
from api.services import dashboard_stats


def test_a_fresh_kept_row_answers_and_a_stale_one_is_counted(monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    kept = {"blocked": ["anal"], "shortfall": {"anal": 12}}
    counted = []

    async def blocked_tags(db):
        counted.append("blocked")
        return ["face_in_ass"]

    async def blocked_shortfall(db, blocked):
        return {"face_in_ass": 3}

    monkeypatch.setattr(L, "blocked_tags", blocked_tags)
    monkeypatch.setattr(L, "blocked_shortfall", blocked_shortfall)

    async def fresh(db, key, default=None):
        return kept, now - dt.timedelta(seconds=60)
    monkeypatch.setattr(dashboard_stats, "read", fresh)
    assert asyncio.run(L.kept_blocked(None)) == (["anal"], {"anal": 12}) and not counted

    async def stale(db, key, default=None):
        return kept, now - dt.timedelta(seconds=L.KEPT_FRESH_S + 1)
    monkeypatch.setattr(dashboard_stats, "read", stale)
    assert asyncio.run(L.kept_blocked(None)) == (["face_in_ass"], {"face_in_ass": 3}) and counted

    async def missing(db, key, default=None):
        return default, None
    monkeypatch.setattr(dashboard_stats, "read", missing)
    assert asyncio.run(L.kept_blocked(None))[0] == ["face_in_ass"]
    assert "review_blocked" in dashboard_stats.STATS
