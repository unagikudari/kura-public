"""A source's own declaration about a post (#500, the lead 12-07; table 0290).

    POST /api/posts/{post_id}/source-declarations   one reading: site, work_ref, key, raw — the server normalises the
                                                     site's value and appends a row only when it differs from the
                                                     post's current one (append-only; the view gives the current)
    GET  /api/source-declarations/missing           posts from a site with no reading yet (the backfill's list),
                                                     optionally only those carrying one tag (an artist first)

The site's own values are read here, once, not by each client: a source's AI-type codes are unstated /
not_ai / ai once normalised here. Nothing is inferred from tags or names.
"""
import os

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api import site_rules
from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.services import source_declaration_tags

# Which sites exist, what their raw declaration values mean, and how their posts are
# recognised by source URL: the site adapter's answers, registered in api.site_rules
# (register_source_declaration). Core holds only the mechanism — with no adapter
# registered, every site is unknown and the endpoints answer 422 with an empty list.


def canonical():
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "source_declaration_canonical_required", fix="Use the canonical Kura API.")


router = APIRouter(dependencies=[Depends(canonical)])


class Reading(BaseModel):
    site: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    work_ref: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    key: str
    raw: str = Field(max_length=64)
    read_from: str = Field(pattern=r"^(ingest|refetch)$")


def normalise(r: Reading) -> str:
    try:
        return site_rules.normalise_declaration(r.site, r.key, r.raw)
    except KeyError:
        raise KuraError(422, "source_declaration_unknown_value",
                        fix=f"site/key/raw must be one of {sorted((s, k, sorted(v)) for s in site_rules.declaration_sites() for k, v in site_rules.declaration_values(s).items())}")


def work_ref(site: str, source: str | None) -> str | None:
    return site_rules.declaration_work_ref(site, source)


@router.post("/api/posts/{post_id}/source-declarations")
async def add(post_id: int, r: Reading, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    value = normalise(r)
    if (await db.execute(text("SELECT 1 FROM post WHERE id = :p"), {"p": post_id})).first() is None:
        raise KuraError(404, "post_not_found", fix="Record a declaration for an existing post.")
    current = (await db.execute(text(
        "SELECT value FROM post_source_declaration_current WHERE post_id = :p AND site = :s AND key = :k"),
        {"p": post_id, "s": r.site, "k": r.key})).scalar_one_or_none()
    if current == value:
        return {"post_id": post_id, "value": value, "added": False}
    await db.execute(text(
        "INSERT INTO post_source_declaration (post_id, site, work_ref, key, value, raw, read_from) "
        "VALUES (:p, :s, :w, :k, :v, :raw, :rf)"),
        {"p": post_id, "s": r.site, "w": r.work_ref, "k": r.key, "v": value, "raw": r.raw.strip(), "rf": r.read_from})
    tag = await source_declaration_tags.sync(db, post_id) if r.key == "ai_generated" else None   # #584, same transaction
    await db.commit()
    return {"post_id": post_id, "value": value, "added": True, "was": current, "tag": tag}


@router.get("/api/source-declarations/missing")
async def missing(site: str = Query(pattern=r"^[a-z][a-z0-9_]{0,31}$"), key: str = "ai_generated",
                  tag: str | None = Query(None, max_length=128), after: int = 0, limit: int = Query(100, ge=1, le=200),
                  db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    if site not in site_rules.declaration_sites() or key not in site_rules.declaration_values(site):
        raise KuraError(422, "source_declaration_unknown_site", fix=f"site one of {site_rules.declaration_sites()}")
    rows = (await db.execute(text(
        "/* kura:background source_declaration_missing */ "
        "SELECT p.id, p.source FROM post p "
        "WHERE p.id > :after AND p.source ~* :pattern "
        "  AND (CAST(:tag AS text) IS NULL OR EXISTS (SELECT 1 FROM post_tag pt JOIN tag_name n USING (tag_id) "
        "                                  WHERE pt.post_id = p.id AND n.name = :tag)) "
        "  AND NOT EXISTS (SELECT 1 FROM post_source_declaration d "
        "                  WHERE d.post_id = p.id AND d.site = :site AND d.key = :key) "
        "ORDER BY p.id LIMIT :limit"),
        {"after": after, "pattern": site_rules.declaration_source_pattern(site), "tag": tag, "site": site, "key": key, "limit": limit})).all()
    posts = [{"post_id": i, "work_ref": work_ref(site, s)} for i, s in rows]
    return {"posts": posts, "next_after": rows[-1][0] if rows else None}


@router.post("/api/source-declarations/tags/sync")
async def sync_tags(after: int = 0, limit: int = Query(200, ge=1, le=500), db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """#584: bring the ai-generated tag in line with the current declarations, one page of posts at a time (the posts
    declared before the tag was written with the declaration; the reconcile entrance if a write was ever missed).
    Idempotent; the caller follows next_after until it is null."""
    ids = (await db.execute(text(
        "/* kura:background source_declaration_tags_sync */ "
        "SELECT DISTINCT post_id FROM post_source_declaration WHERE key = 'ai_generated' AND post_id > :after "
        "ORDER BY post_id LIMIT :limit"), {"after": after, "limit": limit})).scalars().all()
    counts = {"added": 0, "removed": 0, "unchanged": 0}
    for pid in ids:
        counts[await source_declaration_tags.sync(db, pid) or "unchanged"] += 1
    await db.commit()
    return {**counts, "next_after": ids[-1] if len(ids) == limit else None}
