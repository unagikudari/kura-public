"""Archived censored twins: the switch, what it archives, and the link from the twin.

Owner 2026-11-29: a censored image whose uncensored version is in Kura is kept as an
archived original (post_archive, migration 0229), left out of lists, search and pools; the
uncensored post links to where the original came from. Rows are written by
scripts/censor_twins.py after the VLM verified the pair and kuralead accepted the batch.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user, get_optional_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.services.pool_visibility import require_visible_post

# Archived originals in force, as the listing row holds them (post_listing.archived, 0229).
ARCHIVED_SQL = "SELECT l.post_id FROM post_listing l WHERE l.archived"

router = APIRouter(prefix="/api", tags=["censor-twins"])

SWITCHES = {
    "archive_censored_twins": "モザイク版の原本を一覧・検索・プールに出さない",
}

ORIGINALS = text(f"""
    SELECT a.post_id, p.source, p.original_filename, p.image_width, p.image_height,
           coalesce((SELECT jsonb_agg(jsonb_build_object('id', pp.pool_id, 'name', pn.name, 'hidden', pl.hidden)
                                      ORDER BY pp.pool_id)
                     FROM pool_post pp JOIN pool pl ON pl.id=pp.pool_id
                     LEFT JOIN pool_name pn ON pn.pool_id=pp.pool_id AND pn.ord=0
                     WHERE pp.post_id=a.post_id), '[]'::jsonb) AS pools
    FROM post_archive a JOIN post p ON p.id=a.post_id
    WHERE a.twin_post_id=:post_id AND a.post_id IN ({ARCHIVED_SQL})
    ORDER BY a.post_id
""")


@router.get("/post/{post_id}/archived-originals")
async def archived_originals(post_id: int, db: AsyncSession = Depends(get_db),
                             user: Optional[User] = Depends(get_optional_user)) -> dict:
    """Where the censored original of this (uncensored) post came from. The original
    itself is not served: only its source, file name and pools are named."""
    await require_visible_post(db, post_id)
    rows = (await db.execute(ORIGINALS, {"post_id": post_id})).mappings().all()
    return {"postId": post_id, "originals": [
        {"postId": r["post_id"], "source": r["source"], "originalFilename": r["original_filename"],
         "width": r["image_width"], "height": r["image_height"], "pools": r["pools"]} for r in rows]}


SUMMARY = text(f"""
    SELECT (SELECT count(*) FROM post_archive) AS recorded,
           (SELECT count(*) FROM ({ARCHIVED_SQL}) x) AS in_force,
           (SELECT count(*) FROM post_archive WHERE always) AS always
""")

SWITCH_ROWS = text("SELECT name, enabled, updated_at, updated_by FROM kura_switch ORDER BY name")

BATCHES = text("""
    SELECT b.batch, b.scope, b.candidates, b.verified, b.rejected, b.verifier, b.accepted_by,
           b.accepted_at, b.created_at, (SELECT count(*) FROM post_archive a WHERE a.batch=b.batch) AS archived
    FROM censor_twin_batch b ORDER BY b.created_at DESC LIMIT 50
""")

# Per pool: how many of its posts are archived, out of how many, and where their twins are.
BY_POOL = text("""
    WITH archived AS (
        SELECT ap.pool_id, a.post_id, tp.pool_id AS twin_pool
        FROM post_archive a
        JOIN pool_post ap ON ap.post_id=a.post_id
        LEFT JOIN pool_post tp ON tp.post_id=a.twin_post_id
    )
    SELECT x.pool_id, pn.name, pl.hidden, count(DISTINCT x.post_id) AS archived,
           (SELECT count(*) FROM pool_post c WHERE c.pool_id=x.pool_id) AS posts,
           (SELECT jsonb_agg(DISTINCT jsonb_build_object('id', t.twin_pool, 'name', tn.name))
              FROM archived t LEFT JOIN pool_name tn ON tn.pool_id=t.twin_pool AND tn.ord=0
             WHERE t.pool_id=x.pool_id AND t.twin_pool IS NOT NULL) AS twin_pools
    FROM archived x JOIN pool pl ON pl.id=x.pool_id
    LEFT JOIN pool_name pn ON pn.pool_id=x.pool_id AND pn.ord=0
    GROUP BY x.pool_id, pn.name, pl.hidden
    ORDER BY archived DESC LIMIT 100
""")



def _admin(user: User) -> None:
    if user.rank != "administrator":
        raise KuraError(403, "administrators_only", context={"rank": user.rank},
                        fix="Sign in with an administrator account; this switch changes what Kura shows and trains on.")


@router.get("/settings/censored-twins")
async def censored_twins(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    _admin(user)
    summary = (await db.execute(SUMMARY)).mappings().one()
    switches = {r["name"]: r for r in (await db.execute(SWITCH_ROWS)).mappings().all()}
    return {
        "switches": [{"name": name, "label": label,
                      "enabled": bool(switches[name]["enabled"]) if name in switches else False,
                      "updatedAt": switches[name]["updated_at"] if name in switches else None,
                      "updatedBy": switches[name]["updated_by"] if name in switches else None}
                     for name, label in SWITCHES.items()],
        "archived": {"recorded": summary["recorded"], "inForce": summary["in_force"],
                     "always": summary["always"]},
        "batches": [dict(r) for r in (await db.execute(BATCHES)).mappings().all()],
        "pools": [dict(r) for r in (await db.execute(BY_POOL)).mappings().all()],
    }


@router.put("/settings/censored-twins/{name}")
async def set_switch(name: str, body: dict = Body(...), db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)) -> dict:
    _admin(user)
    if name not in SWITCHES:
        raise KuraError(404, "unknown_switch", context={"name": name}, fix="Use one of: " + ", ".join(SWITCHES))
    if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
        raise KuraError(422, "enabled_must_be_boolean", fix='Send {"enabled": true} or {"enabled": false}.')
    await db.execute(text("""
        INSERT INTO kura_switch (name, enabled, updated_at, updated_by) VALUES (:n, :e, now(), :by)
        ON CONFLICT (name) DO UPDATE SET enabled=EXCLUDED.enabled, updated_at=now(), updated_by=EXCLUDED.updated_by
    """), {"n": name, "e": body["enabled"], "by": user.name})
    await db.commit()
    return {"name": name, "enabled": body["enabled"]}
