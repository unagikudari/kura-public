"""What a waiting task waits on (0246 kura_task_wait; kura-ops #227, design kura-ops:docs/task-waits-design.md).

A task enters 待ち / owner待ち only with at least one pending wait, and owner待ち with an `owner` wait. A wait is
satisfied by a rule (the task it names becomes 済, its time passes, its event fires) or by hand (an agent or the owner
answered). When a waiting task's last pending wait is settled, the task returns to 依頼 by itself (an event with
via = rule), so `next` offers it again — #209 and #153 (12-05) stayed in 待ち after their conditions were met.

The standing words are Review's prerequisite words (kawalead 12-05): a `task` wait maps to a Review prerequisite 1:1, an
`owner` wait to an owner request; `at`, `event` and `agent` stay Kura's notes in the export.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

KINDS = ("task", "agent", "owner", "at", "event")
STANDINGS = ("pending", "satisfied", "failed", "retired")
WAITING = ("waiting", "owner_waiting")
TZ = timezone(timedelta(hours=9))
RULE = "kura"            # the actor of the server's own moves (via = rule)
COLS = ("id, task_id, on_kind, on_ref, on_task, on_at, what, standing, created_at, created_by, settled_at, settled_by, "
        "settled_via")


class WaitIn(BaseModel):
    """One condition: {"on": "task", "ref": "43"} · {"on": "agent", "ref": "kura-cc-comfy", "what": "restart desk"} ·
    {"on": "owner", "ref": "owner", "what": "…"} · {"on": "at", "ref": "2026-12-06T05:30+09:00"} · {"on": "event",
    "ref": "deploy:1.506.1"}."""
    model_config = ConfigDict(extra="forbid")
    on: str
    ref: str = Field(min_length=1, max_length=120)
    what: str = Field("", max_length=300)

    @field_validator("on")
    @classmethod
    def _on(cls, v):
        if v not in KINDS:
            raise ValueError(f"on: one of {', '.join(KINDS)}")
        return v

    @field_validator("ref", "what")
    @classmethod
    def _strip(cls, v):
        return v.strip()


class Settle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    standing: str = "satisfied"
    by: str | None = None
    note: str = Field("", max_length=300)

    @field_validator("standing")
    @classmethod
    def _standing(cls, v):
        if v not in STANDINGS[1:]:
            raise ValueError(f"standing: one of {', '.join(STANDINGS[1:])}")
        return v


def parse_at(ref: str) -> datetime:
    """An ISO time; without a zone it is Japan time (the table's people write local times)."""
    at = datetime.fromisoformat(ref.replace(" ", "T"))
    return at if at.tzinfo else at.replace(tzinfo=TZ)


def row(r) -> dict:
    d = dict(r)
    for k in ("on_at", "created_at", "settled_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    return d


async def add(db: AsyncSession, task_id: int, waits: list[WaitIn], who: str) -> list[dict]:
    """Insert the waits; a `task` wait must name another existing task. ValueError says what is wrong."""
    out = []
    for w in waits:
        on_task = on_at = None
        if w.on == "task":
            m = re.fullmatch(r"#?(\d+)", w.ref)
            if not m:
                raise ValueError(f"a task wait names a task id, not {w.ref!r}")
            on_task = int(m.group(1))
            if on_task == task_id:
                raise ValueError("a task cannot wait on itself")
            if (await db.execute(text("SELECT 1 FROM kura_task WHERE id = :i"), {"i": on_task})).first() is None:
                raise ValueError(f"no task {on_task} to wait on")
        elif w.on == "at":
            try:
                on_at = parse_at(w.ref)
            except ValueError:
                raise ValueError(f"an at wait names a time (2026-12-06T05:30 or 2026-12-06 05:30), not {w.ref!r}") from None
        r = (await db.execute(text(
            f"INSERT INTO kura_task_wait (task_id, on_kind, on_ref, on_task, on_at, what, created_by) "
            f"VALUES (:t, :k, :r, :ot, :oa, :w, :b) RETURNING {COLS}"),
            {"t": task_id, "k": w.on, "r": str(on_task) if on_task else w.ref, "ot": on_task, "oa": on_at,
             "w": w.what, "b": who})).mappings().one()
        out.append(row(r))
    return out


async def pending(db: AsyncSession, task_id: int) -> list[dict]:
    rs = (await db.execute(text(f"SELECT {COLS} FROM kura_task_wait WHERE task_id = :t AND standing = 'pending' "
                                "ORDER BY id"), {"t": task_id})).mappings().all()
    return [row(r) for r in rs]


async def of_tasks(db: AsyncSession, *, only_pending: bool = True) -> dict[int, list[dict]]:
    """{task id: its waits}; {} on a database before 0246, so the task list never breaks on the order of a deploy."""
    if not (await db.execute(text("SELECT to_regclass('public.kura_task_wait') IS NOT NULL"))).scalar_one():
        return {}
    where = "WHERE standing = 'pending'" if only_pending else ""
    out: dict[int, list[dict]] = {}
    for r in (await db.execute(text(f"SELECT {COLS} FROM kura_task_wait {where} ORDER BY id"))).mappings().all():
        out.setdefault(r["task_id"], []).append(row(r))
    return out


async def settle(db: AsyncSession, where: str, params: dict, standing: str, who: str, via: str) -> list[int]:
    """Settle the pending waits matching `where`; returns the task ids that had one settled."""
    rs = (await db.execute(text(
        f"UPDATE kura_task_wait SET standing = :s, settled_at = now(), settled_by = :b, settled_via = :v "
        f"WHERE standing = 'pending' AND ({where}) RETURNING task_id, id, on_kind, on_ref"),
        {**params, "s": standing, "b": who, "v": via})).mappings().all()
    from api.routers.tasks import _event   # the one history writer
    for r in rs:
        await _event(db, r["task_id"], who, via, "set",
                     {"wait": r["id"], "on": f"{r['on_kind']}:{r['on_ref']}", "standing": standing})
    return sorted({r["task_id"] for r in rs})


async def release(db: AsyncSession, task_ids: list[int]) -> list[int]:
    """Return each waiting task with no pending wait left to 依頼 (via rule). Returns the ids moved."""
    if not task_ids:
        return []
    from api.routers.tasks import _event
    moved = (await db.execute(text(
        "UPDATE kura_task t SET state = 'requested', updated_at = now() WHERE t.id = ANY(:ids) "
        "AND t.state IN ('waiting', 'owner_waiting') AND NOT EXISTS (SELECT 1 FROM kura_task_wait w "
        "WHERE w.task_id = t.id AND w.standing = 'pending') RETURNING t.id"), {"ids": task_ids})).scalars().all()
    for tid in moved:
        await _event(db, tid, RULE, "rule", "set", {"state": "requested", "why": "every wait is settled"})
    return sorted(moved)


async def after_done(db: AsyncSession, task_id: int) -> list[int]:
    """A task became 済: the waits on it are satisfied, and the tasks that waited only on it return to 依頼."""
    return await release(db, await settle(db, "on_kind = 'task' AND on_task = :d", {"d": task_id},
                                          "satisfied", RULE, "rule"))


async def after_withdrawn(db: AsyncSession, task_id: int, who: str, via: str) -> list[int]:
    """A task was withdrawn (#225): what waited on it will not come. Those waits fail; the waiting tasks stay where
    they are — their owners decide what now — and each gets the event saying so (settle writes it)."""
    return await settle(db, "on_kind = 'task' AND on_task = :d", {"d": task_id}, "failed", who, via)


async def sweep(db: AsyncSession) -> dict:
    """The rule clears the server can check by itself: times passed, tasks done (a belt to after_done's braces)."""
    hit = await settle(db, "on_kind = 'at' AND on_at <= now()", {}, "satisfied", RULE, "rule")
    hit += await settle(db, "on_kind = 'task' AND on_task IN (SELECT id FROM kura_task WHERE state = 'done')", {},
                        "satisfied", RULE, "rule")
    return {"settled_for": sorted(set(hit)), "returned": await release(db, sorted(set(hit)))}


async def fire(db: AsyncSession, key: str, who: str, via: str) -> dict:
    hit = await settle(db, "on_kind = 'event' AND on_ref = :k", {"k": key}, "satisfied", who, via)
    return {"event": key, "settled_for": hit, "returned": await release(db, hit)}


def gate_waiting(old_state: str | None, new_state: str, open_waits: list[dict]) -> dict | None:
    """The refusal (a 409 body) for a task entering or staying in 待ち/owner待ち without what it waits on."""
    if new_state not in WAITING:
        return None
    if not open_waits:
        return {"error": "blocked_by_required",
                "fix": "Say what the task waits on: blocked_by = [{\"on\": \"task\"|\"agent\"|\"owner\"|\"at\"|\"event\", "
                       "\"ref\": …, \"what\": …}] (kura_task.py set N --state 待ち --on '#43' --on 'kura-cc-comfy: …') — "
                       "kuralead 12-05 #227: a met condition returns the task to 依頼 by itself"}
    if new_state == "owner_waiting" and not any(w["on_kind"] == "owner" for w in open_waits):
        return {"error": "owner_wait_required",
                "fix": "owner待ち waits on the owner: add {\"on\": \"owner\", \"ref\": \"owner\", \"what\": …} "
                       "(--on 'owner: what you need')"}
    return None


def dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False)
