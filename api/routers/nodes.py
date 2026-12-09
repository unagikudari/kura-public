"""Node declaration (#197, 0256): read it in nodes.json's shape, change one setting with why and its task.

GET  /api/nodes/declaration                     every node, the shape nodes.json has today
GET  /api/nodes/{machine}/declaration           the same, with only that node under "nodes"
GET  /api/nodes/{machine}/settings/{key}/history  every value the key had
PUT  /api/nodes/{machine}/settings/{key}        {value, why, task}: the value must match the key's schema
                                                (schema/node_settings.json); task names the kura_task the change is for
                                                (the lead 12-06: required); the writer is the token's user (or the
                                                machine key's `by`). The old value stays in the history.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api import node_registry
from api.db.session import get_db
from api.routers.tasks import _refused, actor, canonical_only

router = APIRouter(prefix="/api/nodes", tags=["nodes"])


class SettingChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: object = Field(...)
    why: str = Field(min_length=8, max_length=300)
    task: int | None = None
    by: str | None = None


async def _node(db: AsyncSession, machine: str) -> None:
    r = (await db.execute(text("SELECT retired_at FROM kura_node WHERE machine = :m"), {"m": machine})).first()
    if r is None:
        raise _refused(404, {"error": "node_unknown", "fix": f"no node {machine!r} (GET /api/nodes/declaration)"})
    if r[0] is not None:
        raise _refused(409, {"error": "node_retired", "fix": f"{machine} retired at {r[0].isoformat()}"})


@router.get("/declaration", dependencies=[Depends(canonical_only)])
async def declaration(db: AsyncSession = Depends(get_db)) -> dict:
    return await node_registry.export(db)


@router.get("/{machine}/declaration", dependencies=[Depends(canonical_only)])
async def node_declaration(machine: str, db: AsyncSession = Depends(get_db)) -> dict:
    await _node(db, machine)
    doc = await node_registry.export(db)
    doc["nodes"] = {machine: doc["nodes"][machine]}
    return doc


@router.get("/{machine}/settings/{key}/history", dependencies=[Depends(canonical_only)])
async def setting_history(machine: str, key: str, db: AsyncSession = Depends(get_db)) -> dict:
    rows = (await db.execute(text(
        "SELECT revision, value, set_by, set_at, why, task_id FROM kura_node_setting_history "
        "WHERE machine = :m AND key = :k ORDER BY revision"), {"m": machine, "k": key})).mappings().all()
    return {"machine": machine, "key": key,
            "history": [dict(r) | {"set_at": r["set_at"].isoformat()} for r in rows]}


@router.put("/{machine}/settings/{key}", dependencies=[Depends(canonical_only)])
async def set_setting(machine: str, key: str, body: SettingChange, request: Request,
                      db: AsyncSession = Depends(get_db)) -> dict:
    who, _via = await actor(request, db, body.by)
    await _node(db, machine)
    if body.task is None:
        raise _refused(409, {"error": "task_required",
                             "fix": "name the task this change is for: \"task\": <kura_task id> (the lead 12-06)"})
    if (await db.execute(text("SELECT 1 FROM kura_task WHERE id = :t"), {"t": body.task})).first() is None:
        raise _refused(409, {"error": "task_unknown", "fix": f"no task {body.task}"})
    why = node_registry.check_value(key, body.value)
    if why:
        raise _refused(422, {"error": "value_refused", "fix": why})
    old = (await db.execute(text("SELECT value, ord, revision FROM kura_node_setting WHERE machine = :m AND key = :k "
                                 "FOR UPDATE"), {"m": machine, "k": key})).mappings().first()
    if old is not None and old["value"] == body.value:
        return {"machine": machine, "key": key, "revision": old["revision"], "changed": False}
    ord_ = old["ord"] if old else (await db.execute(text(
        "SELECT coalesce(max(ord) + 1, 0) FROM kura_node_setting WHERE machine = :m"), {"m": machine})).scalar_one()
    p = {"m": machine, "k": key, "v": json.dumps(body.value), "o": ord_, "r": (old["revision"] + 1) if old else 1,
         "b": who, "w": body.why.strip(), "t": body.task}
    await db.execute(text(
        "INSERT INTO kura_node_setting (machine, key, value, ord, revision, set_by, why, task_id) "
        "VALUES (:m, :k, CAST(:v AS jsonb), :o, :r, :b, :w, :t) ON CONFLICT (machine, key) DO UPDATE SET "
        "value = EXCLUDED.value, revision = EXCLUDED.revision, set_by = EXCLUDED.set_by, set_at = now(), "
        "why = EXCLUDED.why, task_id = EXCLUDED.task_id"), p)
    await db.execute(text(
        "INSERT INTO kura_node_setting_history (machine, key, value, ord, revision, set_by, set_at, why, task_id) "
        "VALUES (:m, :k, CAST(:v AS jsonb), :o, :r, :b, now(), :w, :t)"), p)
    await db.commit()
    return {"machine": machine, "key": key, "revision": p["r"], "changed": True, "set_by": who}
