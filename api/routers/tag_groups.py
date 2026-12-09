"""Named groups of tags (#357, map #173 stage 2b, docs/notes/tag-group.md): one table instead of the censor lists that lived
in 8 places. A group's members are the tags themselves (no implied tags added); who changed them and why is in
tag_group_event.

    GET    /api/tag-groups                         every group: name, description, owner_only, member names
    GET    /api/tag-groups/{name}                  one group: its members (tag id, name, who added it, why)
                                                   ?events=1 adds its history (canonical only: the history is not replicated)
    PUT    /api/tag-groups/{name}/members/{tag}    add a tag (by name or alias): {"why": "...", "via": "agent"|"lead_transcribed"}
    DELETE /api/tag-groups/{name}/members/{tag}    remove it: {"why": "..."}

Reading works on every node (both tables are replicated); writing is the canonical server's, with a user token (the
writer is recorded). An owner_only group is changed only from the owner's browser session.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.session import get_db
from api.errors import KuraError
from api.routers.age import owner_session

router = APIRouter(prefix="/api/tag-groups")


def _canonical() -> None:
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "tag_group_canonical_required", fix="Change a group on the canonical Kura API.")


async def _writer(request: Request, db: AsyncSession) -> tuple[int, str]:
    user = getattr(request.state, "kura_authenticated_user", None)
    if user is None and request.headers.get("authorization"):
        user = await get_current_user(request, db)
    if user is None:
        raise KuraError(401, "tag_group_writer_required",
                        fix="Change a group with your own user token (Authorization: Token base64(user:token)).")
    name = getattr(user, "name", None) or (await db.execute(text('SELECT name FROM "user" WHERE id = :u'),
                                                          {"u": user.user_id})).scalar_one()
    return user.user_id, name


async def _group(db: AsyncSession, name: str):
    g = (await db.execute(text("SELECT name, description, owner_only FROM tag_group WHERE name = :n"), {"n": name})).first()
    if g is None:
        raise KuraError(404, "tag_group_not_found", fix="GET /api/tag-groups lists the groups.")
    return g


async def _tag_id(db: AsyncSession, tag: str) -> tuple[int, str]:
    r = (await db.execute(text("""SELECT t.tag_id, p.name FROM tag_name t JOIN tag_name p ON p.tag_id = t.tag_id AND p.ord = 0
                                  WHERE lower(t.name) = lower(:n) LIMIT 1"""), {"n": tag})).first()
    if r is None:
        raise KuraError(404, "tag_not_found", fix=f"No tag named {tag!r}.")
    return r[0], r[1]


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


@router.get("")
async def groups(db: AsyncSession = Depends(get_db)) -> dict:
    rows = (await db.execute(text("""
        SELECT g.name, g.description, g.owner_only,
               coalesce(array_agg(n.name ORDER BY n.name) FILTER (WHERE n.name IS NOT NULL), '{}') AS members
        FROM tag_group g LEFT JOIN tag_group_member m ON m.group_name = g.name
        LEFT JOIN tag_name n ON n.tag_id = m.tag_id AND n.ord = 0
        GROUP BY g.name ORDER BY g.name"""))).all()
    return {"groups": [dict(r._mapping) for r in rows]}


@router.get("/{name}")
async def group(name: str, events: bool = Query(False), db: AsyncSession = Depends(get_db)) -> dict:
    g = await _group(db, name)
    rows = (await db.execute(text("""
        SELECT m.tag_id, n.name, m.added_by, m.via, m.why, m.added_at FROM tag_group_member m
        JOIN tag_name n ON n.tag_id = m.tag_id AND n.ord = 0 WHERE m.group_name = :n ORDER BY n.name"""), {"n": name})).all()
    out = {**dict(g._mapping), "members": [{**dict(r._mapping), "added_at": _iso(r.added_at)} for r in rows]}
    if events:
        _canonical()
        ev = (await db.execute(text("""SELECT e.id, e.tag_id, n.name, e.op, e.by_name, e.via, e.why, e.at FROM tag_group_event e
                                       LEFT JOIN tag_name n ON n.tag_id = e.tag_id AND n.ord = 0
                                       WHERE e.group_name = :n ORDER BY e.id"""), {"n": name})).all()
        out["events"] = [{**dict(r._mapping), "at": _iso(r.at)} for r in ev]
    return out


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    why: str = Field(..., min_length=1, max_length=1000)
    via: Literal["agent", "lead_transcribed"] = "agent"


async def _may_change(request: Request, db: AsyncSession, g, body: Change) -> tuple[int, str, str]:
    _canonical()
    uid, who = await _writer(request, db)
    if await owner_session(request, db) is not None:
        return uid, "owner", "owner_screen"
    if g.owner_only:
        raise KuraError(403, "tag_group_owner_only", fix=f"{g.name} is changed by the owner only, from the owner's screen.")
    return uid, who, body.via


@router.put("/{name}/members/{tag}")
async def add(name: str, tag: str, body: Change, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    g = await _group(db, name)
    uid, who, via = await _may_change(request, db, g, body)
    tag_id, primary = await _tag_id(db, tag)
    r = await db.execute(text("""INSERT INTO tag_group_member (group_name, tag_id, added_by, via, why, recorded_by_user_id)
                                 VALUES (:g, :t, :by, :via, :why, :u) ON CONFLICT DO NOTHING RETURNING tag_id"""),
                         {"g": name, "t": tag_id, "by": who, "via": via, "why": body.why, "u": uid})
    added = r.first() is not None
    await db.commit()
    return {"group": name, "tag": primary, "tag_id": tag_id, "added": added}


@router.delete("/{name}/members/{tag}")
async def remove(name: str, tag: str, body: Change, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    g = await _group(db, name)
    uid, who, via = await _may_change(request, db, g, body)
    tag_id, primary = await _tag_id(db, tag)
    await db.execute(text("SELECT set_config('kura.tag_group_why', :w, true), set_config('kura.tag_group_by', :b, true), "
                          "set_config('kura.tag_group_via', :v, true), set_config('kura.tag_group_user', :u, true)"),
                     {"w": body.why, "b": who, "v": via, "u": str(uid)})
    r = await db.execute(text("DELETE FROM tag_group_member WHERE group_name = :g AND tag_id = :t RETURNING tag_id"),
                         {"g": name, "t": tag_id})
    removed = r.first() is not None
    await db.commit()
    return {"group": name, "tag": primary, "tag_id": tag_id, "removed": removed}
