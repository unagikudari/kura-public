"""The owner's steps, as rows on the owner wait they end (kura-ops #490, the lead 12-07; migration 0288; design
kura-ops:docs/owner-actions.md).

An agent writes the step a task waits on the owner for (POST /api/tasks/{id}/owner-actions): a line to type (command)
or a thing to do by hand (physical), the node and the folder, what to check, and requires_path when the line needs a
file that is not deployed yet (an SQL file still in the merge queue). The owner's command (scripts/kura_owner.py)
lists the ready steps in order and records each run (POST /api/tasks/owner-actions/{id}/result): the exit code and the
time, never the output. When every step of a wait has run, the wait is satisfied by rule and the task, with nothing
else pending, returns to 依頼.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api import task_waits

ROOT = Path(__file__).resolve().parent.parent      # the deployed checkout: a file here is merged and deployed
COLS = ("a.id, a.wait_id, a.ord, a.kind, a.command, a.node, a.cwd, a.check_text, a.requires_path, a.state, a.ran_at, "
        "a.ran_by, a.exit_code, a.duration_s, a.created_at, a.created_by")


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["command", "physical"]
    command: str | None = Field(None, min_length=1, max_length=1000)
    node: str = Field(..., pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    cwd: str | None = Field(None, min_length=1, max_length=300)
    check: str = Field(..., min_length=1, max_length=300)
    requires: str | None = Field(None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,299}$")


class StepsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wait_id: int | None = None          # default: the task's one pending owner wait
    steps: list[StepIn] = Field(..., min_length=1, max_length=20)
    by: str | None = None


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["ran", "failed", "skipped"]
    exit_code: int | None = None
    duration_s: int | None = Field(None, ge=0)
    by: str | None = None


def row(r) -> dict:
    d = dict(r)
    for k in ("ran_at", "created_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    return d


def refusal(step: StepIn) -> str | None:
    if (step.kind == "command") != (step.command is not None):
        return "a command step has the line to type (command); a physical step has none"
    if step.requires and (".." in step.requires.split("/") or step.requires.startswith("/")):
        return "requires is a path inside the checkout"
    return None


async def owner_wait(db: AsyncSession, task_id: int, wait_id: int | None) -> int | None:
    """The pending owner wait the steps belong to: the one named, or the task's only one."""
    rs = (await db.execute(text(
        "SELECT id FROM kura_task_wait WHERE task_id = :t AND on_kind = 'owner' AND standing = 'pending' "
        "AND (CAST(:w AS bigint) IS NULL OR id = :w) ORDER BY id"), {"t": task_id, "w": wait_id})).scalars().all()
    return rs[0] if len(rs) == 1 else None


async def add(db: AsyncSession, wait_id: int, steps: list[StepIn], who: str) -> list[dict]:
    start = (await db.execute(text("SELECT coalesce(max(ord), 0) FROM kura_task_owner_action WHERE wait_id = :w"),
                              {"w": wait_id})).scalar_one()
    out = []
    for i, s in enumerate(steps, start=start + 1):
        r = (await db.execute(text(
            "INSERT INTO kura_task_owner_action (wait_id, ord, kind, command, node, cwd, check_text, requires_path, "
            "created_by) VALUES (:w, :o, :k, :c, :n, :d, :ch, :rq, :b) RETURNING " + COLS.replace("a.", "")),
            {"w": wait_id, "o": i, "k": s.kind, "c": s.command, "n": s.node, "d": s.cwd, "ch": s.check,
             "rq": s.requires, "b": who})).mappings().one()
        out.append(row(r))
    return out


def ready(step: dict, earlier_open: bool, root: Path = ROOT) -> str | None:
    """None when the owner can run it now; else why not."""
    if earlier_open:
        return "an earlier step of the same wait has not run"
    if step["requires_path"] and not (root / step["requires_path"]).is_file():
        return f"{step['requires_path']} is not merged and deployed yet"
    return None


async def pending(db: AsyncSession, root: Path = ROOT) -> list[dict]:
    """Every pending step of a pending owner wait on a task waiting for the owner, oldest task first, in order, each
    with `ready` (true) or `not_ready` (why)."""
    rs = (await db.execute(text(
        f"SELECT {COLS}, w.task_id, t.title FROM kura_task_owner_action a JOIN kura_task_wait w ON w.id = a.wait_id "
        "JOIN kura_task t ON t.id = w.task_id WHERE a.state = 'pending' AND w.standing = 'pending' "
        "AND t.state = 'owner_waiting' ORDER BY w.task_id, a.wait_id, a.ord"))).mappings().all()
    out, open_waits = [], set()
    for r in rs:
        d = row(r)
        why = ready(d, d["wait_id"] in open_waits, root)
        d |= {"ready": why is None, **({"not_ready": why} if why else {})}
        out.append(d)
        open_waits.add(d["wait_id"])
    return out


async def record(db: AsyncSession, action_id: int, body: Result, who: str, via: str) -> dict | None:
    """Record a run; when every step of its wait is done, satisfy the wait (rule) and return the task if it is free."""
    r = (await db.execute(text(
        "UPDATE kura_task_owner_action SET state = :s, ran_at = now(), ran_by = :b, exit_code = :e, duration_s = :d "
        "WHERE id = :i AND state = 'pending' RETURNING id, wait_id, ord, state, exit_code, duration_s, "
        "(SELECT task_id FROM kura_task_wait WHERE id = wait_id) AS task_id"),
        {"s": body.state, "b": who, "e": body.exit_code, "d": body.duration_s, "i": action_id})).mappings().first()
    if r is None:
        return None
    from api.routers.tasks import _event   # the one history writer
    await _event(db, r["task_id"], who, via, "set", {"owner_action": r["id"], "step": r["ord"], "state": r["state"],
                                                     "exit_code": r["exit_code"], "duration_s": r["duration_s"]})
    left = (await db.execute(text("SELECT count(*) FROM kura_task_owner_action WHERE wait_id = :w AND state "
                                  "NOT IN ('ran', 'skipped')"), {"w": r["wait_id"]})).scalar_one()
    out = dict(r)
    if not left:
        hit = await task_waits.settle(db, "id = :w", {"w": r["wait_id"]}, "satisfied", task_waits.RULE, "rule")
        out["returned"] = await task_waits.release(db, hit)
    return out
