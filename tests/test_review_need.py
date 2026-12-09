"""The lead 12-06 (docs/notes/review-need.md): review sets spread over groups instead of skipping a dominated tag, and
the refill opens more sets while the stock is under its floor."""
from __future__ import annotations

import asyncio

from api.tagger_core import review_refill as rr


def test_a_set_takes_at_most_two_images_from_one_group():
    images = [{"post_id": i} for i in range(1, 9)]
    groups = {1: 10, 2: 10, 3: 10, 4: 10, 5: 20, 6: 20, 7: 20}      # post 8 has no group: its own
    assert [i["post_id"] for i in rr.spread_by_group(images, groups)] == [1, 2, 5, 6, 8]


def test_the_floor_opens_enough_sets_for_the_gap(monkeypatch):
    from api.services import lifecycle_health

    class _Nested:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _DB:
        def begin_nested(self):
            return _Nested()

    def stock(n, floor=50):
        async def review_stock(db):
            return {"review": {"open": n, "floor": floor, "state": "x"}}
        monkeypatch.setattr(lifecycle_health, "review_stock", review_stock)

    stock(93)
    assert asyncio.run(rr.floor_target(_DB())) == rr.TARGET_TAGS
    stock(20)
    assert asyncio.run(rr.floor_target(_DB())) == rr.TARGET_TAGS + 3      # 30 short = 3 sets of 12
    stock(0)
    assert asyncio.run(rr.floor_target(_DB())) == rr.TARGET_TAGS + 5
    stock(None)
    assert asyncio.run(rr.floor_target(_DB())) == rr.TARGET_TAGS


def test_before_0277_the_candidates_read_no_needs():
    class _R:
        def scalar(self):
            return False

    class _DB:
        async def execute(self, *a):
            return _R()

    sql = asyncio.run(rr.candidates_sql(_DB()))
    assert "tagger_review_need" not in sql.split("--")[0] or all(
        "tagger_review_need" not in line for line in sql.splitlines() if not line.strip().startswith("--"))
