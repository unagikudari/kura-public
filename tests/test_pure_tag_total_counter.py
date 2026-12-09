"""純タグ組合せのlisting-only総数集計が従来集計と **実データで一致する**こと (slow-sql incident 1).

/api/posts の初回検索は _total_counter が base statement 全体を subquery にして
count/sum するため post を行ごとに probe し、タグ組合せでは平均 616ms・最大 3.5s
(primary pg_stat_statements, 2026-12-10)。_pure_tag_total_counter は正の通常タグだけの
query に限り post_listing だけで数える (status ok の複製・file_size・safety を保持)。
速いほうと遅いほうが同じ snapshot で同じ (count, bytes) を返すことが担保。

DB に届かない環境では skip する (test_fast_total_matches_slow_total.py と同じ流儀)。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)

psycopg2 = pytest.importorskip("psycopg2")

from api.routers.posts import (  # noqa: E402
    _build_where_clauses, _listing_parts, _pure_tag_total_counter, _total_counter,
)


def _run(coro_factory):
    """テスト専用の engine で 1 つの coroutine を回す (共有 engine を dispose しない)。"""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from api.config import DATABASE_URL

    async def _main():
        eng = create_async_engine(DATABASE_URL, echo=False, pool_size=1, max_overflow=0)
        maker = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
        try:
            async with maker() as db:
                return await coro_factory(db)
        finally:
            await eng.dispose()

    return asyncio.run(_main())


def _conn():
    try:
        _slot_dsn = os.environ.get("KURA_TEST_DSN")  # slot mode (tests/isolated_dsn.py); unset keeps the live entrance
        return psycopg2.connect(_slot_dsn, connect_timeout=5) if _slot_dsn else psycopg2.connect(host="127.0.0.1", dbname="kura", user="kura",
                                password="kura", connect_timeout=5)
    except Exception:  # noqa: BLE001
        pytest.skip("kura DB not reachable — この検証の対象は実データ")


def _two_big_tags() -> list[str]:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT tn.name FROM tag t JOIN tag_name tn ON tn.tag_id=t.id AND tn.ord=0 "
            "WHERE t.post_count >= 50000 AND tn.name <> 'advertisement' "
            "ORDER BY t.post_count DESC LIMIT 2")
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


@pytest.mark.live_db   # production database on purpose; daily, not in the suite
def test_pure_tag_total_equals_base_total_on_one_snapshot():
    """listing-only == base statement、(count, bytes) ともに。safe と advertisement 名トークン込み。"""
    tags = _two_big_tags()
    if len(tags) < 2:
        pytest.skip("post_count >= 50000 のタグが2件無い")
    a, b = tags
    cases = [
        (f"{a} {b}", False),
        (f"{a} {b}", True),                    # safe mode
        (f"{a} advertisement", False),          # hidden_by_tag を外す側の分岐
        (f"{a} __no_such_tag_xyz__", False),    # 未知タグ = 空集合
    ]

    async def run(db):
        from sqlalchemy import text
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        out = []
        for query, safe in cases:
            clauses, _pool = await _build_where_clauses(db, query)
            assert clauses.tag_groups is not None, f"{query}: 純タグと分類されなかった"
            base_stmt, _, _, _ = await _listing_parts(db, query, safe)
            pure = await _pure_tag_total_counter(clauses.tag_groups, safe, query)(db)
            slow = await _total_counter(base_stmt)(db)
            out.append((query, safe, pure, slow))
        await db.rollback()
        return out

    for query, safe, pure, slow in _run(run):
        assert pure == slow, f"{query} safe={safe}: listing-only={pure} / 従来={slow} — 同一 snapshot でズレている"


@pytest.mark.live_db   # production database on purpose; daily, not in the suite
def test_non_pure_queries_decline_the_listing_only_counter():
    """否定・pool・候補・fav は必ず tag_groups=None (= 従来経路)。静かに変えない。"""
    tags = _two_big_tags()
    a = tags[0] if tags else "1girl"
    cases = [f"-{a}", "pool:1", f"cand:{a}", "fav:true", f"{a} -{tags[1] if len(tags) > 1 else 'solo'}"]

    async def run(db):
        out = []
        for query in cases:
            clauses, _pool = await _build_where_clauses(db, query)
            out.append((query, clauses.tag_groups))
        await db.rollback()
        return out

    for query, groups in _run(run):
        assert groups is None, f"{query}: listing-only に分類された (None であるべき) — got {groups}"
