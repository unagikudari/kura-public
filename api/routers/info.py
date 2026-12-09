# ============================================================================
# kura-api (FastAPI + asyncpg) — handles `/api/*` HTTP routes via kura-nginx.
# This is NOT szurubooru. szurubooru-api is a SEPARATE process at
# /mnt/c/Users/user/szurubooru/server-patches/, with its own search parser.
# When debugging /api/posts (or any /api/* route), the code that runs is HERE,
# not in szurubooru-api. See ARCHITECTURE.md at the repo root.
# ============================================================================
"""Info endpoint — szurubooru-compatible /api/info."""

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from api.build_info import as_dict as _build_info_dict
from api import media_role, extension_hooks
from api.db.models import Pool, Post, Tag
from api.db.session import get_db

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["info"])


@router.get("/info")
async def get_info(db: AsyncSession = Depends(get_db)) -> dict:
    post_count = (await db.execute(select(func.count()).select_from(Post))).scalar() or 0
    tag_count = (await db.execute(select(func.count()).select_from(Tag))).scalar() or 0
    pool_count = (await db.execute(select(func.count()).select_from(Pool))).scalar() or 0

    return {
        "postCount": post_count,
        "tagCount": tag_count,
        "poolCount": pool_count,
        "build": _build_info_dict(),
        "extensions": extension_hooks.versions(),
    }


@router.get("/build")
async def get_build_info() -> dict:
    """Standalone build/version info endpoint (subset of /api/info)."""
    return {**_build_info_dict(), "extensions": extension_hooks.versions()}


@router.get("/pipeline/status")
async def pipeline_status(db: AsyncSession = Depends(get_db)) -> dict:
    """Upload パイプラインのステータスサマリー。

    直近の投稿数・pool 統計と、installed extensions が足す cards を返す。
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    h1 = now - timedelta(hours=1)
    h24 = now - timedelta(hours=24)

    # the planner's row estimate, not count(*): an exact count is a 1.6M-row scan (~106 ms, kura-cc-tagger 12-05) and
    # a status tile reads it as 約 (0.05% off); an empty or never-analysed table (reltuples < 0) falls back to counting
    est = (await db.execute(text("SELECT reltuples::bigint FROM pg_class WHERE oid = 'post'::regclass"))).scalar()
    estimated = est is not None and est >= 0
    total = est if estimated else ((await db.execute(select(func.count()).select_from(Post))).scalar() or 0)
    last_1h = (await db.execute(
        select(func.count()).select_from(Post).where(Post.creation_time >= h1)
    )).scalar() or 0
    last_24h = (await db.execute(
        select(func.count()).select_from(Post).where(Post.creation_time >= h24)
    )).scalar() or 0

    # 最新投稿
    latest_row = (await db.execute(
        select(Post.post_id, Post.creation_time, Post.source)
        .order_by(Post.creation_time.desc()).limit(1)
    )).first()
    latest = None
    if latest_row:
        latest = {
            "id": latest_row.post_id,
            "created": latest_row.creation_time.isoformat() + "Z",
            "source": latest_row.source,
        }

    # pool 統計
    pool_count = (await db.execute(select(func.count()).select_from(Pool))).scalar() or 0
    pools_24h = (await db.execute(
        select(func.count()).select_from(Pool).where(Pool.creation_time >= h24)
    )).scalar() or 0

    return {
        "totalPosts": total,
        "totalEstimated": estimated,
        "uploads1h": last_1h,
        "uploads24h": last_24h,
        "latestPost": latest,
        "poolCount": pool_count,
        "newPools24h": pools_24h,
        # cards installed extensions add ({title, stats:[{label, value, color?}]})
        "extensions": await extension_hooks.status_cards(db),
    }



@router.get("/media-authority")
async def get_media_authority() -> dict:
    """Per-worker attestation (kura#50 R2 rev3): the gate compares the pid set
    observed here against the systemd cgroup's live worker pids, exact-equal."""
    return media_role.probe_payload()


@router.get("/health/learning-alarms")
async def learning_alarm_counts(db: AsyncSession = Depends(get_db)) -> dict:
    """The learning measurement's two alarms as counts only (#180, the lead 12-07): jobs turned away for the same
    reason `learning_refusal_streak` times in a row, and rows measuring longer than `learning_measuring_max_hours`.
    The watch reads this without a token, so it carries no tag names — those stay on the lifecycle page."""
    from api.services.lifecycle_health import learning_alarms
    async with db.begin_nested():
        a = await learning_alarms(db)
    return {"state": a["state"], "refused": len(a["refused"]), "measuring_too_long": len(a["measuring_too_long"])}
