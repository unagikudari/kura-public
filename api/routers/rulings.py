"""The owner's rulings (#173 step 0c, #324 step 1, docs/notes/ruling.md): one append-only table, ruling, read through
ruling_current. Owner 12-06: the lead may transcribe the owner's spoken rulings; the owner sees them and revokes them.

    GET  /api/rulings                   the rulings in force (ruling_current); ?topic= &subject_kind= &subject_ref=,
                                        ?all=1 for every row (revoked, expired and superseded ones too)
    GET  /api/rulings/topics            the topics (ruling_topic): owner_only, required rule keys, description
    POST /api/rulings                   add one: from the owner's browser session (via owner_screen, decided_by owner)
                                        or a user token (via lead_transcribed — always decided_by owner — or agent)
    POST /api/rulings/{id}/revoke       the row stays, revoked_at/revoked_by are set: an owner_only topic's ruling by the
                                        owner's browser session only, any other also by whoever decided it

The database keeps the rules (migration 0272's ruling_guard): append-only, owner_only topics decided by the owner only,
a topic's required rule keys, superseding within a topic. The API adds who wrote the row (recorded_by_user_id, from the
caller's token — the machine key names no one, so it cannot write) and turns the database's refusals into answers.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.session import get_db
from api.errors import KuraError
from api.routers.age import owner_session


def canonical() -> None:
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "rulings_canonical_required", fix="Use the canonical Kura API.")


router = APIRouter(prefix="/api/rulings", dependencies=[Depends(canonical)])

KINDS = ("global", "tag", "pool", "post", "lora", "asset", "node", "character", "artist", "channel")
COLUMNS = ("id, topic, subject_kind, subject_ref, rule, text, decided_by, via, source_ref, recorded_by_user_id, decided_at, "
           "valid_until, supersedes, revoked_at, revoked_by")

# ruling_guard's refusals (0272) as answers
_SQLSTATE = {"42501": (403, "ruling_refused"), "55000": (409, "ruling_already_revoked"), "22023": (422, "ruling_bad_value"),
             "23503": (422, "ruling_unknown_topic"), "23514": (422, "ruling_bad_value")}


async def _execute(db: AsyncSession, sql: str, params: dict):
    from sqlalchemy.exc import DBAPIError
    try:
        return await db.execute(text(sql), params)
    except DBAPIError as exc:
        await db.rollback()
        orig = getattr(exc, "orig", None)
        code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if code in _SQLSTATE:
            status, error = _SQLSTATE[code]
            raise KuraError(status, error, fix=str(orig or exc).splitlines()[0][:300]) from exc
        raise


async def _writer(request: Request, db: AsyncSession) -> int:
    user = getattr(request.state, "kura_authenticated_user", None)
    if user is None and request.headers.get("authorization"):
        user = await get_current_user(request, db)
    if user is None:
        raise KuraError(401, "ruling_writer_required",
                        fix="Write with your own user token (Authorization: Token base64(user:token)) — the writer is recorded.")
    return user.user_id


def _row(r) -> dict[str, Any]:
    d = dict(r._mapping)
    for k in ("decided_at", "valid_until", "revoked_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    return d


@router.get("")
async def list_rulings(request: Request, topic: str | None = None, subject_kind: str | None = None,
                       subject_ref: str | None = None, all: bool = Query(False), db: AsyncSession = Depends(get_db)) -> dict:
    await _writer(request, db)          # rulings are read by named callers (the screen, the gate, lanes)
    where, params = [], {}
    for col, val in (("topic", topic), ("subject_kind", subject_kind), ("subject_ref", subject_ref)):
        if val is not None:
            where.append(f"{col} = :{col}")
            params[col] = val
    source = "ruling" if all else "ruling_current"
    rows = (await db.execute(text(f"SELECT {COLUMNS} FROM {source}" + (" WHERE " + " AND ".join(where) if where else "")
                                  + " ORDER BY id"), params)).all()
    return {"source": source, "count": len(rows), "rulings": [_row(r) for r in rows]}


@router.get("/topics")
async def topics(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    await _writer(request, db)
    rows = (await db.execute(text("SELECT topic, schema, owner_only, description FROM ruling_topic ORDER BY topic"))).all()
    return {"topics": [dict(r._mapping) for r in rows]}


class NewRuling(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(..., min_length=1, max_length=64)
    subject_kind: Literal[KINDS] = "global"   # type: ignore[valid-type]
    subject_ref: str | None = Field(None, max_length=200)
    rule: dict[str, Any] = Field(default_factory=dict)
    text: str = Field(..., min_length=1, max_length=4000)        # the owner's words as said, not paraphrased
    decided_by: str = Field("owner", min_length=1, max_length=80)
    via: Literal["owner_screen", "lead_transcribed", "agent"] | None = None
    source_ref: str | None = Field(None, max_length=500)          # where it was said (time, task #, commit)
    valid_until: datetime | None = None
    supersedes: int | None = None


@router.post("")
async def add(body: NewRuling, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid = await _writer(request, db)
    owner = await owner_session(request, db)
    if owner is not None:
        via, decided_by = "owner_screen", "owner"      # the owner's own screen
    else:
        via = body.via or ("lead_transcribed" if body.decided_by == "owner" else "agent")
        if via == "owner_screen":
            raise KuraError(403, "ruling_owner_screen_only",
                            fix="via owner_screen is the owner's browser session; a transcription is via lead_transcribed.")
        decided_by = body.decided_by
        if via == "lead_transcribed" and decided_by != "owner":
            raise KuraError(422, "ruling_transcription_is_the_owners",
                            fix="A transcription records the owner's ruling: decided_by owner (a lane's own ruling is via agent).")
        if via == "lead_transcribed" and not (body.source_ref or "").strip():
            raise KuraError(422, "ruling_source_required",
                            fix="Say where the owner said it (--source: the time, the task, the commit).")
    if (body.subject_kind == "global") != (body.subject_ref is None):
        raise KuraError(422, "ruling_subject_mismatch", fix="global has no subject_ref; every other subject_kind needs one.")
    r = await _execute(db, f"""INSERT INTO ruling (topic, subject_kind, subject_ref, rule, text, decided_by, via, source_ref,
                               recorded_by_user_id, valid_until, supersedes)
                               VALUES (:topic, :kind, :ref, CAST(:rule AS jsonb), :text, :by, :via, :src, :uid, :until, :sup)
                               RETURNING {COLUMNS}""",
                       {"topic": body.topic, "kind": body.subject_kind, "ref": body.subject_ref,
                        "rule": json.dumps(body.rule, ensure_ascii=False), "text": body.text, "by": decided_by, "via": via,
                        "src": body.source_ref, "uid": uid, "until": body.valid_until, "sup": body.supersedes})
    row = r.first()
    await db.commit()
    return {"ruling": _row(row)}


@router.post("/{ruling_id}/revoke")
async def revoke(ruling_id: int, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """The owner revokes any ruling; whoever decided a ruling of a topic that is not owner_only may revoke it too (the
    caller's user name is its decided_by). The database checks the same (0272)."""
    if await owner_session(request, db) is not None:
        by = "owner"
    else:
        uid = await _writer(request, db)
        by = (await db.execute(text('SELECT name FROM "user" WHERE id = :u'), {"u": uid})).scalar_one()
    r = await _execute(db, f"UPDATE ruling SET revoked_at = now(), revoked_by = :by WHERE id = :i RETURNING {COLUMNS}",
                       {"i": ruling_id, "by": by})
    row = r.first()
    if row is None:
        raise KuraError(404, "ruling_not_found", fix=f"No ruling {ruling_id} (GET /api/rulings?all=1).")
    await db.commit()
    return {"ruling": _row(row)}
