"""#579 (12-07): pool:823 sorted by update time took 1.6-8 s — the planner walked every post in update order and
asked pool_post "a member?" per row (588k rows for a 9.5k-post pool's first 40). A pool page ordered by a post column
starts from the pool's own members behind OFFSET 0 (not flattened back into the walk); in page order it keeps its
pool_post join; without a pool nothing changes. The order itself is tests/test_post_index_matches_the_listing.py's.
No database: the statements are compiled for PostgreSQL."""
from __future__ import annotations

import re

import pytest

pytest.importorskip("sqlalchemy")
from sqlalchemy import select  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402

from api.db.models import Post  # noqa: E402
from api.routers import posts as P  # noqa: E402


def _sql(stmt) -> str:
    return re.sub(r"\s+", " ", str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})))


@pytest.mark.parametrize("sort", ["updated", "id"])
def test_a_pool_page_by_a_post_column_starts_from_the_members(sort):
    stmt, keys, _ = P._listing_order(select(Post), 823, sort, "desc", select(Post))
    sql = _sql(stmt)
    assert re.search(r"JOIN \(SELECT pool_post\.post_id .*WHERE pool_post\.pool_id = 823 (LIMIT ALL )?OFFSET 0\) AS pool_members", sql), sql
    assert keys[-1] is Post.post_id


def test_page_order_and_a_plain_list_are_unchanged():
    page, _, _ = P._listing_order(select(Post), 823, "page", "desc", select(Post))
    assert "pool_members" not in _sql(page) and "JOIN pool_post" in _sql(page)
    plain, _, _ = P._listing_order(select(Post), None, "updated", "desc", None)
    assert "pool_members" not in _sql(plain) and "pool_post" not in _sql(plain)
    member_only, _, _ = P._listing_order(select(Post), 823, "updated", "desc", None)   # a negated/extra pool: no page_stmt
    assert "pool_members" not in _sql(member_only)
