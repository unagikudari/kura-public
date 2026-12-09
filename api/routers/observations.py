"""Observations — what was found looking at a picture (0243, #242): read and written by people, agents' eyes and judges.

Who observed is never taken from the body (design ③): a browser session of the owner's users (kura_owner) writes
observer_kind 'human'; any other caller with a user token (an agent) writes 'agent_eye' or, when it says so, 'judge' —
it cannot write 'human'. The machine key alone names no one and cannot write. Reading picks the kinds: human,
agent_eye, judge (where a person's row exists for the same post, domain, subject and family, the agent/judge views show
the person's row — design ⑦), or all.
"""
from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.errors import KuraError
from api.routers.age import _asker, _refusal, canonical, owner_session

router = APIRouter(prefix="/api/observations", dependencies=[Depends(canonical)])

DOMAINS = ("body_region", "attribute", "identity", "relation", "pose", "scene_descriptor", "object",
           "concept", "core_clear", "teacher_pick", "judge")
VIEWS = {"human": "human_observation_current", "agent_eye": "agent_eye_observation_current",
         "judge": "judge_observation_current", "all": "observation_current"}


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post_id: int
    domain: Literal[DOMAINS]  # type: ignore[valid-type]
    subject: str | None = Field(None, max_length=80)
    detail: dict = Field(default_factory=dict)
    retracts_id: int | None = None
    reason: str | None = Field(None, max_length=500)
    judge: bool = False                      # an agent writing a judge's answer says so; a person never is a judge
    source: Literal["kura", "lora_eye_files"] = "kura"
    source_ref: str | None = Field(None, max_length=200)
    observed_at: str | None = None           # only the one-time import of older records dates its rows


class Write(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observations: list[Observation] = Field(..., min_length=1, max_length=500)


async def _observer(request: Request, db: AsyncSession) -> tuple[str, str]:
    """(observer, kind base): 'human' for the owner's browser session, else 'agent' for a user token."""
    uid, via = await _asker(request, db)            # 401 for the machine key alone
    name = (await db.execute(text('SELECT name FROM "user" WHERE id = :u'), {"u": uid})).scalar()
    if via == "session" and await owner_session(request, db) is not None:
        return name, "human"
    return name, "agent"


@router.post("")
async def write(body: Write, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    observer, base = await _observer(request, db)
    ids = []
    for o in body.observations:
        if base == "human" and o.judge:
            raise KuraError(422, "observation_person_is_not_a_judge", fix="A person's observation is not a judge's answer.")
        if base != "human" and o.source == "lora_eye_files" and o.observed_at is None:
            raise KuraError(422, "observation_import_needs_its_date", fix="Give observed_at: the eye file's date.")
        kind = "human" if base == "human" else ("judge" if o.judge else "agent_eye")
        try:
            row = (await db.execute(text(
                "SELECT observation_record(:p, :d, :s, CAST(:det AS jsonb), :who, :kind, CAST(:at AS timestamptz), :r, :why, :src, :ref)"),
            {"p": o.post_id, "d": o.domain, "s": o.subject, "det": json.dumps(o.detail, ensure_ascii=False), "who": observer,
             "kind": kind, "at": o.observed_at, "r": o.retracts_id, "why": o.reason, "src": o.source, "ref": o.source_ref}))
        except Exception as exc:  # noqa: BLE001 - the database's refusals become 4xx, anything else stays a 500
            await db.rollback()
            code = getattr(getattr(exc, "orig", None), "sqlstate", None)
            if code == "23514":      # a CHECK of observation (the detail's shape, a domain or source) — not age's 23514
                refused = KuraError(422, "observation_shape", fix=str(getattr(exc, "orig", exc)).splitlines()[0][:300])
            else:
                refused = _refusal(exc)
            if refused is None:
                raise
            raise refused from None
        ids.append(row.scalar())
    await db.commit()
    return {"observer": observer, "written": len([i for i in ids if i is not None]), "ids": ids}


@router.get("")
async def read(post_ids: str = Query(..., max_length=6000), kind: Literal["human", "agent_eye", "judge", "all"] = "human",
               domain: str | None = None, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        ids = sorted({int(x) for x in post_ids.split(",") if x.strip()})
    except ValueError:
        raise KuraError(422, "observation_post_ids", fix="post_ids is a comma-separated list of post ids.") from None
    if not ids or len(ids) > 500:
        raise KuraError(422, "observation_post_ids", fix="Ask for 1 to 500 posts.")
    if domain is not None and domain not in DOMAINS:
        raise KuraError(422, "observation_domain", fix=f"domain is one of {', '.join(DOMAINS)}.")
    rows = (await db.execute(text(
        f"SELECT id, post_id, domain, subject, detail, observer, observer_kind, observed_at, source FROM {VIEWS[kind]} "
        "WHERE post_id = ANY(:ids) AND (CAST(:d AS text) IS NULL OR domain = :d) ORDER BY post_id, id"),
        {"ids": ids, "d": domain})).mappings().all()
    return {"kind": kind, "rows": [{**r, "observed_at": r["observed_at"].isoformat() if r["observed_at"] else None} for r in rows]}
