"""tag-pin の対象判定が exact group の合併タグ集合を見ること (post 569964)。

dup は root のタグも表示される (dup_content.CONTENT_TAGS_SQL) が、施錠は自 post の
post_tag 行だけを見ていたため、root にしか無いタグを dup 側から施錠しようとすると
409 になった (569964: root 478153 にある 'breasts' 等を dup で施錠できない)。
逆に absent 確定は root にあるタグへ成立してしまい、同一バイトへの矛盾 pin を書いた。

このテストは判定ヘルパー (_tag_effectively_on_post / _effectively_tagged) を実データで
固定する read-only な検証。書き込みを伴う handler の応答は隔離 DB での再現で確認する
(handler は commit するため live DB では行わない)。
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

from api.routers.posts import _effective_tag_ids, _effectively_tagged, _tag_effectively_on_post  # noqa: E402


def _run(coro_factory):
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


def _dup_with_root_only_tag():
    """(dup_id, root_id, root_only_tag_id): dup 自身には無く root にあるタグを持つ dup。"""
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT d.id, d.duplicate_of, pt.tag_id FROM post d "
            "JOIN post_tag pt ON pt.post_id = d.duplicate_of "
            "WHERE d.status IN ('exact_dup', 'pixel_dup') AND d.duplicate_of IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM post_tag x WHERE x.post_id = d.id AND x.tag_id = pt.tag_id) "
            "ORDER BY d.id LIMIT 1")
        row = cur.fetchone()
        if row is None:
            pytest.skip("root にしか無いタグを持つ dup が無い")
        return row
    finally:
        conn.close()


@pytest.mark.live_db   # production database on purpose; daily, not in the suite
def test_root_only_tag_is_effectively_on_the_duplicate():
    """root にしか無いタグが dup でも「付いている」: 施錠でき (present)、absent 確定は 409 になる集合。"""
    dup_id, root_id, tag_id = _dup_with_root_only_tag()

    async def run(db):
        from sqlalchemy import text
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        on_dup = await _tag_effectively_on_post(db, dup_id, tag_id)
        on_root = await _tag_effectively_on_post(db, root_id, tag_id)
        tagged = await _effectively_tagged(db, [dup_id, root_id], tag_id)
        effective_ids = await _effective_tag_ids(db, dup_id)
        await db.rollback()
        return on_dup, on_root, tagged, effective_ids

    on_dup, on_root, tagged, effective_ids = _run(run)
    assert on_dup is True, f"dup {dup_id} に root のタグ {tag_id} が effective でない (施錠が 409 になる)"
    assert on_root is True
    assert tagged == {dup_id, root_id}
    assert tag_id in effective_ids  # update_post の差分基準 (実体化しないこと) も同じ集合
