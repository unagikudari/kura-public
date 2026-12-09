"""A character's age as the owner's answer (#194 §8, docs/notes/age-question-design.md): workers ask with their research
as evidence (canon age, school year, source), only the owner answers minor / not_minor / unknown.

    POST /api/characters                              register a character's identity (its Kura tag, a label)
                                                      any signed-in user or agent token — no age in it
    GET  /api/characters/by-tag/{tag}                 the character a Kura tag names
    GET  /api/characters?state=&q=&limit=&offset=     list shape; the waiting ones (unrecorded) put the characters whose
                                                      evidence says minor first (the lead 12-05), then the oldest question
    POST /api/characters/{key}/questions              a worker's finding                 any signed-in user or agent token
    POST /api/characters/questions/{id}/withdraw      its asker or the owner
    POST /api/characters/{key}/answers                the owner's answer                 the owner's browser session only

Nothing is stopped because a character is unrecorded (the lead 12-05): our teachers leave out only characters the owner
answered minor; the owner's own preset choice is never stopped by age.
"""
from __future__ import annotations

import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.routers.age import _asker, _call, canonical, owner_session

router = APIRouter(prefix="/api/characters", dependencies=[Depends(canonical)])
KEY = re.compile(r"^[a-z0-9][a-z0-9_]{0,79}$")
STATES = ("unrecorded", "minor", "not_minor", "unknown")


def _key(key: str) -> str:
    if not KEY.match(key):
        raise KuraError(422, "character_bad_key", fix="A character key is lower-case letters, digits and _ (characters.json's key).")
    return key


async def _exists(db: AsyncSession, key: str) -> None:
    if (await db.execute(text("SELECT 1 FROM kura_character WHERE key = :k"), {"k": key})).first() is None:
        raise KuraError(404, "character_not_found", fix="Check the key (GET /api/characters?q=…).")


LIST = """
SELECT ca.key, ca.label, ca.state, ca.reason, ca.answered_at, ca.open_questions,
       q.id AS question_id, q.evidence, q.asked_at, u.name AS asked_by,
       coalesce((q.evidence->>'minor')::boolean, false) AS evidence_minor
FROM character_age ca
LEFT JOIN LATERAL (SELECT * FROM character_age_question q WHERE q.character_key = ca.key AND q.withdrawn_at IS NULL
                   ORDER BY q.asked_at DESC, q.id DESC LIMIT 1) q ON true
LEFT JOIN "user" u ON u.id = q.asked_by_user_id
WHERE {where}
ORDER BY (ca.state = 'unrecorded') DESC, coalesce((q.evidence->>'minor')::boolean, false) DESC, q.asked_at NULLS LAST, ca.key
LIMIT :limit OFFSET :offset"""


@router.get("")
async def list_characters(request: Request, response: Response, state: str | None = Query(None),
                          q: str | None = Query(None, max_length=100), limit: int = Query(100, ge=1, le=200),
                          offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    if state is not None and state not in STATES:
        raise KuraError(422, "character_bad_state", fix=f"state is one of {', '.join(STATES)}.")
    conds, params = ["true"], {"limit": limit, "offset": offset}
    if state:
        conds.append("ca.state = :state"); params["state"] = state
    if q:
        conds.append("(ca.key ILIKE :q OR ca.label ILIKE :q)"); params["q"] = f"%{q.strip()}%"
    where = " AND ".join(conds)
    rows = (await db.execute(text(LIST.format(where=where)), params)).mappings().all()
    total = (await db.execute(text(f"SELECT count(*) FROM character_age ca WHERE {where}"), params)).scalar()
    facets = {r[0]: r[1] for r in await db.execute(text("SELECT state, count(*) FROM character_age GROUP BY state"))}
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    out = [{"key": r["key"], "label": r["label"], "state": r["state"], "reason": r["reason"],
            "answered_at": iso(r["answered_at"]), "open_questions": r["open_questions"], "question_id": r["question_id"],
            "evidence": r["evidence"] or {}, "asked_at": iso(r["asked_at"]), "asked_by": r["asked_by"],
            "evidence_minor": r["evidence_minor"]} for r in rows]
    return {"rows": out, "total": total, "facets": {"state": facets}, "limit": limit, "offset": offset,
            "can_answer": await owner_session(request, db) is not None}


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: dict = Field(min_length=1)       # e.g. {"canon": "本編では高校2年生 (17歳)", "source": "君の名は。"}


@router.post("/{key}/questions")
async def ask(key: str, body: Ask, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid, via = await _asker(request, db)
    await _exists(db, _key(key))
    st = (await db.execute(text("SELECT state FROM character_age WHERE key = :k"), {"k": key})).scalar()
    if st == "not_minor":
        raise KuraError(409, "character_owner_answered_not_minor",
                        fix="owner が『未成年ではない』と答えたキャラには問いを立てない (owner 2026-12-05)。")
    if len(json.dumps(body.evidence)) > 4000:
        raise KuraError(422, "character_evidence_too_large", fix="Keep evidence under 4 KB: the finding and its source.")
    from sqlalchemy.exc import DBAPIError
    from api.routers.age import _refusal
    try:
        qid = (await db.execute(text(
        "INSERT INTO character_age_question (character_key, evidence, asked_by_user_id, via) "
        "VALUES (:k, CAST(:ev AS jsonb), :uid, :via) RETURNING id"),
            {"k": key, "ev": json.dumps(body.evidence), "uid": uid, "via": via})).scalar()
    except DBAPIError as exc:                           # 0236: the owner answered not_minor meanwhile
        await db.rollback()
        refusal = _refusal(exc)
        if refusal is None:
            raise
        raise refusal from exc
    await db.commit()
    return {"question_id": qid}


class Withdraw(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/questions/{question_id}/withdraw")
async def withdraw(question_id: int, body: Withdraw, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid, _via = await _asker(request, db)
    row = (await db.execute(text("SELECT asked_by_user_id FROM character_age_question WHERE id = :id"),
                            {"id": question_id})).first()
    if row is None:
        raise KuraError(404, "character_question_not_found", fix="Check the question id.")
    if uid != row.asked_by_user_id and await owner_session(request, db) is None:
        raise KuraError(403, "character_withdraw_not_yours", fix="Only its asker or the owner withdraws a question.")
    await _call(db, "SELECT character_age_question_withdraw(:id, :uid, :reason)",
                {"id": question_id, "uid": uid, "reason": body.reason})
    await db.commit()
    return {"withdrawn": question_id}


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["minor", "not_minor", "unknown"]
    reason: str = Field(default="", max_length=500)
    question_id: int | None = None


@router.post("/{key}/answers")
async def answer(key: str, body: Answer, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid = await owner_session(request, db)
    if uid is None:
        raise KuraError(403, "character_owner_only",
                        fix="キャラの年齢の答えは owner のブラウザからだけ (agent のトークン・機械用キー・他の利用者は答えられません)。")
    await _exists(db, _key(key))
    await _call(db, "SELECT character_age_answer_record(:k, :verdict, :reason, :qid, :uid, 'session')",
                {"k": key, "verdict": body.verdict, "reason": body.reason, "qid": body.question_id, "uid": uid})
    await db.commit()
    row = (await db.execute(text("SELECT key, state, reason, answered_at FROM character_age WHERE key = :k"), {"k": key})).mappings().first()
    return {"key": row["key"], "state": row["state"], "reason": row["reason"],
            "answered_at": row["answered_at"].isoformat() if row["answered_at"] else None}



class Register(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(..., min_length=1, max_length=200)          # the character's Kura tag (any of its names)
    label: str | None = Field(None, max_length=200)               # e.g. "Nakano Miku — 五等分の花嫁"
    key: str | None = Field(None, max_length=80)                  # defaults to the tag's primary name, normalised


def _key_from(name: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")[:80]
    return key if KEY.match(key or "") else ""


@router.post("")
async def register(body: Register, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Identity only (the lead 12-06, #210): an agent may register a character so it can be asked about; whether it is a
    minor stays a question (character_age_question) and the owner's answer (character_age_answer_record)."""
    await _asker(request, db)                                   # a named caller; the machine key alone cannot
    row = (await db.execute(text(
        "SELECT t.id, primary_name.name FROM tag_name n JOIN tag t ON t.id = n.tag_id "
        "JOIN tag_name primary_name ON primary_name.tag_id = t.id AND primary_name.ord = 0 WHERE lower(n.name) = lower(:n) "
        "LIMIT 1"), {"n": body.tag.strip()})).first()
    if row is None:
        raise KuraError(404, "character_tag_not_found", fix="Register the character by a tag Kura has (GET /api/tags?query=…).")
    tag_id, primary = row
    existing = (await db.execute(text("SELECT key, label FROM kura_character WHERE tag_id = :t ORDER BY key LIMIT 1"),
                                 {"t": tag_id})).first()
    if existing is not None:
        return {"key": existing[0], "label": existing[1], "tag": primary, "created": False}
    key = _key(body.key) if body.key else _key_from(primary)
    if not key:
        raise KuraError(422, "character_bad_key", fix="Give a key: lower-case letters, digits and _.")
    taken = (await db.execute(text("SELECT tag_id FROM kura_character WHERE key = :k"), {"k": key})).first()
    if taken is not None:
        if taken[0] is None:                                    # a preset character without a tag: link it
            await db.execute(text("UPDATE kura_character SET tag_id = :t WHERE key = :k AND tag_id IS NULL"), {"t": tag_id, "k": key})
            await db.commit()
            return {"key": key, "label": None, "tag": primary, "created": False, "linked": True}
        raise KuraError(409, "character_key_taken", fix=f"The key {key} names another tag's character; give another key.")
    await db.execute(text("INSERT INTO kura_character (key, label, tag_id) VALUES (:k, :l, :t)"),
                     {"k": key, "l": (body.label or primary).strip(), "t": tag_id})
    await db.commit()
    return {"key": key, "label": (body.label or primary).strip(), "tag": primary, "created": True}


@router.get("/by-tag/{tag}")
async def by_tag(tag: str, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    row = (await db.execute(text(
        "SELECT c.key, c.label, ca.state FROM tag_name n JOIN kura_character c ON c.tag_id = n.tag_id "
        "JOIN character_age ca ON ca.key = c.key WHERE lower(n.name) = lower(:n) ORDER BY c.key LIMIT 1"),
        {"n": tag.strip()})).first()
    if row is None:
        raise KuraError(404, "character_not_found", fix="No character is registered for this tag (POST /api/characters).")
    return {"key": row[0], "label": row[1], "state": row[2]}
