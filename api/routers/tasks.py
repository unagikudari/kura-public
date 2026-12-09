"""Kura's task table (owner 2026-12-05 via kuralead: 『タスクは客観的な場所に積まれているか。頭の中だけになっていないか』).

Every request an agent takes goes here, and the agent keeps its state here: GET /api/tasks for the dashboard
(/dashboards/tasks) and scripts/kura_task.py list; POST /api/tasks adds one; PATCH /api/tasks/{id} changes state, note,
owner, area or title. Every add and change also writes one kura_task_event row (append-only, migration 0231) with who
and how.

Who: CommandAuthMiddleware has already let the write in with a user token (the agent's own, ~/.config/kura/agent/
<name>.env) or the machine key. With a token the actor is the token's user — a body `by` is ignored. With the machine
key there is no user, so `by` is required and recorded with via=machine_key.

Cause types (0232, kuralead 12-05): a task may name `cause` — the type of what went wrong that it fixes — and
`fixes_cause` — it is the fix of the mechanism behind that type. Both are chosen from kura_task_cause (key or label),
which POST /api/tasks/causes extends. GET /api/tasks counts each type, so a type seen twice without a fixing task
shows on the dashboard. "" clears either field.

Kind and design (0233, owner 12-05 via kuralead: 『先に理想のデータ構造を作れ』, kura-ops:docs/task-design-gate.md): every
new task says its `kind`; a feature / screen / table task does not start (working, testing, done) until `design_doc`
names its data-structure design, and an untriaged one (or one from before 0233) is not worked on until it has a kind.
The API refuses with 409 and says what to add — the gate does not rely on an agent remembering.

Waits (0246, kura-ops #227, kuralead 12-05): a task enters 待ち / owner待ち only with `blocked_by` — what it waits on
(another task, an agent, the owner, a time, an event); a met one (the task done, the time passed, the event fired, or
settled by hand) is satisfied, and a waiting task with none pending returns to 依頼 by itself (api/task_waits.py).

Canonical only: the tables are not replicated (CANONICAL_ONLY_TABLES), so a replica answers 503.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from api.errors import KuraError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api import api_key, owner_actions, task_waits
from api.auth import get_current_user
from api.db.session import get_db

STATES = ("requested", "working", "testing", "waiting", "owner_waiting", "done", "withdrawn")
CLOSED = ("done", "withdrawn")   # ends: done has a result, withdrawn has a reason and who decided (#225)
WITHDRAW_REASONS = ("superseded", "cancelled", "obsolete")   # Review's retire reasons (kawalead 12-06)
# the words people use for the states (kuralead 12-05): the API and the CLI take either
STATE_WORDS = {"依頼": "requested", "作業中": "working", "試験中": "testing", "待ち": "waiting",
               "owner待ち": "owner_waiting", "済": "done", "済み": "done", "取り下げ": "withdrawn"}
FIELDS = ("area", "title", "owner", "state", "requested_by", "note")
KINDS = ("feature", "screen", "table", "fix", "ops", "research", "untriaged")
KIND_WORDS = {"機能": "feature", "画面": "screen", "表": "table", "直し": "fix", "運用": "ops", "調査": "research",
              "未分類": "untriaged"}
DESIGN_KINDS = ("feature", "screen", "table")       # these need a data-structure design before they start
STARTED = ("working", "testing", "done")
IN_PROGRESS = ("working", "testing")
REPO = Path(__file__).resolve().parents[2]
_OTHER_REPO = re.compile(r"^[a-z0-9][a-z0-9_.-]*:[^\s:]+$")
CAUSE_FIELDS = ("cause", "fixes_cause")
_COLS = ("id, area, title, owner, state, requested_by, note, cause, fixes_cause, kind, design_doc, created_at, "
         "updated_at, done_at, withdrawn_at, withdrawn_reason, withdrawn_superseded_by, withdrawn_why, withdrawn_by, priority")

def _refused(status: int, d: dict) -> "KuraError":
    """A refusal dict {error, fix, …} as the envelope: its other keys become context."""
    rest = {k: v for k, v in d.items() if k not in ("error", "fix")}
    return KuraError(status, d["error"], fix=d.get("fix"), context=rest or None)


router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def canonical_only():
    if os.environ.get("KURA_DB_ROLE", "canonical").strip().lower() != "canonical":
        raise HTTPException(503, "The task table is on the canonical Kura server only")


def state_key(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    v = STATE_WORDS.get(v, v)
    if v not in STATES:
        raise ValueError(f"unknown state {v!r}: one of {', '.join(STATES)} (or {', '.join(STATE_WORDS)})")
    return v


def kind_key(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    v = KIND_WORDS.get(v, v)
    if v not in KINDS:
        raise ValueError(f"unknown kind {v!r}: one of {', '.join(KINDS)} (or {', '.join(KIND_WORDS)})")
    return v


def design_ref(v: str | None) -> str | None:
    """None: not given; "": clear; else a design document the reader can open — an https URL, <repo>:<path> in
    another repository, or a path in this repository that exists (docs/notes/…)."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return ""
    if len(v) > 300:
        raise ValueError("at most 300 characters")
    if v.startswith(("https://", "http://")) or _OTHER_REPO.match(v):
        return v
    path = (REPO / v).resolve()
    if not path.is_relative_to(REPO) or not path.is_file():
        raise ValueError(f"{v!r} is not a file in the kura repository (or give <repo>:<path> or an https URL)")
    return v


def gate(old: dict | None, new: dict) -> None:
    """Refuse (409) a task starting without what it needs (kura-ops:docs/task-design-gate.md). old: the row before (None
    for an add); new: the row after."""
    state, kind, design = new["state"], new.get("kind"), new.get("design_doc")
    starting = state in STARTED and (old is None or (old["state"] != state and old["state"] not in IN_PROGRESS))
    fix_kind = {"error": "kind_required", "kind": kind,
                "fix": f"Say what the task is first: kind = one of {', '.join(KINDS[:-1])} (or {', '.join(list(KIND_WORDS)[:-1])})"}
    fix_design = {"error": "design_required", "kind": kind,
                  "fix": "A feature / screen / table task starts once its data-structure design is written: set "
                         "design_doc (docs/notes/<design>.md, <repo>:<path>, or an https URL) — owner 2026-12-05 『先に理想のデータ構造を作れ』"}
    if starting and state in IN_PROGRESS and kind in (None, "untriaged"):
        raise _refused(409, fix_kind)
    if kind in DESIGN_KINDS and not design and state in STARTED:
        changed = old is None or starting or old.get("kind") != kind or old.get("design_doc") != design
        if changed:
            raise _refused(409, fix_design)


def _clean(v: str | None, limit: int, blank_ok: bool = False) -> str | None:
    if v is None:
        return v
    v = v.strip()
    if not v and not blank_ok:
        raise ValueError("must not be blank")
    if len(v) > limit:
        raise ValueError(f"at most {limit} characters")
    return v


_LIMITS = {"area": 40, "title": 300, "owner": 80, "requested_by": 80, "by": 80}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    by: str | None = Field(None, description="the actor's name — required with the machine key, ignored with a token")

    @field_validator("area", "title", "owner", "requested_by", "by", check_fields=False)
    @classmethod
    def _short(cls, v, info):
        return _clean(v, _LIMITS[info.field_name])

    @field_validator("note", check_fields=False)
    @classmethod
    def _note(cls, v):
        return _clean(v, 2000, blank_ok=True)

    @field_validator("state", check_fields=False)
    @classmethod
    def _state(cls, v):
        return state_key(v)

    @field_validator("kind", check_fields=False)
    @classmethod
    def _kind(cls, v):
        return kind_key(v)

    @field_validator("design_doc", check_fields=False)
    @classmethod
    def _design(cls, v):
        return design_ref(v)


class NewTask(_Body):
    area: str
    title: str
    owner: str
    requested_by: str
    state: str = "requested"
    note: str = ""
    cause: str | None = None
    fixes_cause: str | None = None
    kind: str = Field(description="feature / screen / table (need design_doc before they start), fix / ops / research, untriaged")
    design_doc: str | None = None
    blocked_by: list[task_waits.WaitIn] | None = None
    priority: int = Field(50, ge=0, le=100, description="the lead's order among takeable tasks: smaller is sooner (#208)")


class Withdraw(BaseModel):
    """Why a task ends without being done (#225): Review's retire reason, the task that replaces it when superseded,
    a sentence, and who decided — someone other than the task's owner (the requester, the lead or the owner)."""
    model_config = ConfigDict(extra="forbid")
    reason: str
    superseded_by: int | None = None
    why: str = Field(min_length=8, max_length=300)
    decided_by: str = Field(min_length=1, max_length=80)

    @field_validator("reason")
    @classmethod
    def _reason(cls, v):
        if v not in WITHDRAW_REASONS:
            raise ValueError(f"reason: one of {', '.join(WITHDRAW_REASONS)}")
        return v

    @field_validator("why", "decided_by")
    @classmethod
    def _strip(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v


class TaskChange(_Body):
    area: str | None = None
    title: str | None = None
    owner: str | None = None
    requested_by: str | None = None
    state: str | None = None
    note: str | None = None
    cause: str | None = None
    fixes_cause: str | None = None
    kind: str | None = None
    design_doc: str | None = None
    blocked_by: list[task_waits.WaitIn] | None = None
    withdraw: Withdraw | None = None
    priority: int | None = Field(None, ge=0, le=100, description="the lead's order among takeable tasks: smaller is sooner")


class NewCause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str
    by: str | None = None

    @field_validator("label")
    @classmethod
    def _label(cls, v):
        return _clean(v, 40)


async def _causes(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(text("SELECT key, label FROM kura_task_cause ORDER BY created_at, key"))).mappings().all()
    return [dict(r) for r in rows]


async def cause_keys(db: AsyncSession, body) -> dict:
    """{field: key or None} for the cause fields the body sets — a key or a label in, the key out; "" clears."""
    given = {f: getattr(body, f) for f in CAUSE_FIELDS if getattr(body, f) is not None}
    if not given:
        return {}
    known = await _causes(db)
    by_word = {c["key"]: c["key"] for c in known} | {c["label"]: c["key"] for c in known}
    out = {}
    for f, v in given.items():
        v = v.strip()
        if not v:
            out[f] = None
        elif v in by_word:
            out[f] = by_word[v]
        else:
            raise HTTPException(422, {"error": "unknown_cause", "field": f, "value": v,
                                      "known": [f"{c['key']} ({c['label']})" for c in known],
                                      "fix": "Choose one, or add the type first: POST /api/tasks/causes"})
    return out


async def actor(request: Request, db: AsyncSession, by: str | None) -> tuple[str, str]:
    """(actor, via) for a write the command boundary has already let in.

    A signed-in user wins over the machine key: the web proxy forwards the user's Authorization *and* the machine
    key, and CommandAuthMiddleware then admits on the key without resolving the user — so a token that came along
    is verified here (get_current_user refuses a bad one) and names the writer."""
    user = getattr(request.state, "kura_authenticated_user", None)
    if user is None and request.headers.get("authorization"):
        user = await get_current_user(request, db)
    if user is not None:
        return user.name, "token"
    if api_key.key_matches(request.headers.get(api_key.HEADER_NAME)):
        if not by:
            raise HTTPException(422, {"error": "by_required",
                                      "fix": "With the machine key, name who is writing: \"by\": \"<agent name>\""})
        return by, "machine_key"
    raise HTTPException(401, "authentication_required")


def _row(r) -> dict:
    d = dict(r)
    for k in ("created_at", "updated_at", "done_at", "withdrawn_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    return d


@router.get("", dependencies=[Depends(canonical_only)])
async def list_tasks(response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    rows = (await db.execute(text(f"SELECT {_COLS} FROM kura_task ORDER BY id"))).mappings().all()
    now = (await db.execute(text("SELECT now()"))).scalar_one()
    waits = await task_waits.of_tasks(db)
    tasks = [_row(r) | {"waits": waits.get(r["id"], [])} for r in rows]
    causes = [{**c, "count": sum(t["cause"] == c["key"] for t in tasks),
               "fixes": [{"id": t["id"], "state": t["state"]} for t in tasks if t["fixes_cause"] == c["key"]]}
              for c in await _causes(db)]
    return {"server_now": now.isoformat(), "states": list(STATES), "causes": causes, "tasks": tasks}


@router.post("/causes", dependencies=[Depends(canonical_only)], status_code=201)
async def add_cause(body: NewCause, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    who, _via = await actor(request, db, body.by)
    clash = (await db.execute(text("SELECT key, label FROM kura_task_cause WHERE key = :k OR label = :l"),
                              {"k": body.key, "l": body.label})).mappings().first()
    if clash:
        raise HTTPException(409, {"error": "cause_exists", "existing": dict(clash)})
    await db.execute(text("INSERT INTO kura_task_cause (key, label, created_by) VALUES (:k, :l, :w)"),
                     {"k": body.key, "l": body.label, "w": who})
    await db.commit()
    return {"key": body.key, "label": body.label, "created_by": who}


# ── who owns each kind of dashboard alarm (0244, #94 step 4): the Review lane a kura-status/1 row names. The longest
# declared prefix of a signal wins; the empty prefix is the catch-all for what nobody declared.
class SignalOwner(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefix: str = Field(pattern=r"^[a-z0-9_:.-]{0,120}$")
    owner_lane: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,79}$")
    note: str = Field("", max_length=300)
    by: str | None = None


def _owner_row(r) -> dict:
    return {**dict(r), "declared_at": r["declared_at"].isoformat()}


@router.get("/signal-owners", dependencies=[Depends(canonical_only)])
async def signal_owners(response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    rows = (await db.execute(text("SELECT prefix, owner_lane, declared_by, declared_at, note FROM kura_signal_owner "
                                  "ORDER BY prefix"))).mappings().all()
    return {"owners": [_owner_row(r) for r in rows]}


@router.put("/signal-owners", dependencies=[Depends(canonical_only)])
async def declare_signal_owner(body: SignalOwner, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    who, _via = await actor(request, db, body.by)
    row = (await db.execute(text(
        "INSERT INTO kura_signal_owner (prefix, owner_lane, declared_by, note) VALUES (:p, :l, :w, :n) "
        "ON CONFLICT (prefix) DO UPDATE SET owner_lane = EXCLUDED.owner_lane, declared_by = EXCLUDED.declared_by, "
        "declared_at = now(), note = EXCLUDED.note RETURNING prefix, owner_lane, declared_by, declared_at, note"),
        {"p": body.prefix, "l": body.owner_lane, "w": who, "n": body.note})).mappings().one()
    await db.commit()
    return _owner_row(row)


@router.delete("/signal-owners", dependencies=[Depends(canonical_only)])
async def clear_signal_owner(prefix: str, request: Request, by: str | None = None,
                             db: AsyncSession = Depends(get_db)) -> dict:
    await actor(request, db, by)
    gone = (await db.execute(text("DELETE FROM kura_signal_owner WHERE prefix = :p RETURNING prefix"),
                             {"p": prefix})).scalar()
    if gone is None:
        raise HTTPException(404, f"no owner declared for {prefix!r}")
    await db.commit()
    return {"cleared": prefix}


@router.get("/{task_id}", dependencies=[Depends(canonical_only)])
async def one_task(task_id: int, response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    row = (await db.execute(text(f"SELECT {_COLS} FROM kura_task WHERE id = :id"), {"id": task_id})).mappings().first()
    if row is None:
        raise KuraError(404, "no_task", context={"task": task_id},
                        fix="list the tasks (kura_task.py list --all) and use an id that exists")
    events = (await db.execute(text("SELECT id, at, actor, via, kind, change FROM kura_task_event WHERE task_id = :id "
                                    "ORDER BY id"), {"id": task_id})).mappings().all()
    waits = (await task_waits.of_tasks(db, only_pending=False)).get(task_id, [])
    return {**_row(row), "waits": waits, "events": [{**dict(e), "at": e["at"].isoformat()} for e in events]}


async def _event(db: AsyncSession, task_id: int, who: str, via: str, kind: str, change: dict) -> None:
    await db.execute(text("INSERT INTO kura_task_event (task_id, actor, via, kind, change) "
                          "VALUES (:t, :a, :v, :k, CAST(:c AS jsonb))"),
                     {"t": task_id, "a": who, "v": via, "k": kind, "c": json.dumps(change, ensure_ascii=False)})


@router.post("", dependencies=[Depends(canonical_only)], status_code=201)
async def add_task(body: NewTask, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    who, via = await actor(request, db, body.by)
    values = ({k: getattr(body, k) for k in FIELDS} | {"cause": None, "fixes_cause": None} | await cause_keys(db, body)
              | {"kind": body.kind, "design_doc": body.design_doc or None, "priority": body.priority})
    if values["state"] == "withdrawn":
        raise _refused(409, {"error": "withdraw_on_add", "fix": "add the task, then withdraw it with its reason"})
    gate(None, values)
    row = (await db.execute(text(
        f"INSERT INTO kura_task (area, title, owner, state, requested_by, note, cause, fixes_cause, kind, design_doc, "
        f"priority, done_at) VALUES (:area, :title, :owner, :state, :requested_by, :note, :cause, :fixes_cause, :kind, "
        f":design_doc, :priority, "
        f"CASE WHEN :state = 'done' THEN now() END) RETURNING {_COLS}"), values)).mappings().one()
    values = {k: v for k, v in values.items() if v is not None or k not in CAUSE_FIELDS + ("design_doc",)}
    added = await _waits(db, row["id"], body.blocked_by or [], who)
    refusal = task_waits.gate_waiting(None, row["state"], added)
    if refusal:
        await db.rollback()
        raise HTTPException(409, refusal)
    if added:
        values["blocked_by"] = [f"{w['on_kind']}:{w['on_ref']}" for w in added]
    await _event(db, row["id"], who, via, "add", values)
    await db.commit()
    return _row(row) | {"waits": added}


async def _waits(db: AsyncSession, task_id: int, waits: list, who: str) -> list[dict]:
    try:
        return await task_waits.add(db, task_id, waits, who)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(422, {"error": "bad_wait", "fix": str(exc)}) from None


async def _withdraw_refusal(db: AsyncSession, task_id: int, old: dict, change: dict, w: Withdraw | None) -> dict | None:
    """Why entering 取り下げ is refused, or None (#225). The design gate does not apply: dropping a feature that never
    got its design is the honest end. The kind cannot change in the same request (#206 closed a table task as ops)."""
    if w is None:
        return {"error": "withdraw_reason_required",
                "fix": "withdraw = {reason: superseded|cancelled|obsolete, superseded_by: <task id when superseded>, "
                       "why: <a sentence>, decided_by: <who decided — not the task's owner>} "
                       "(kura_task.py withdraw N --reason … --why … --decided-by …)"}
    if "kind" in change:
        return {"error": "withdraw_with_kind_change", "fix": "withdraw the task as it is; change its kind in another step"}
    if (w.reason == "superseded") != (w.superseded_by is not None):
        return {"error": "superseded_by_required" if w.reason == "superseded" else "superseded_by_only_when_superseded",
                "fix": "superseded names the task that replaces it (superseded_by); cancelled and obsolete name none"}
    if w.superseded_by is not None:
        if w.superseded_by == task_id or (await db.execute(text("SELECT 1 FROM kura_task WHERE id = :i"),
                                                           {"i": w.superseded_by})).first() is None:
            return {"error": "superseded_by_unknown", "fix": f"no other task {w.superseded_by}"}
    if w.decided_by == old["owner"]:
        return {"error": "withdraw_by_its_owner",
                "fix": "the owner of a task does not drop it alone: ask the requester or the lead, and record their name"}
    return None


@router.patch("/{task_id}", dependencies=[Depends(canonical_only)])
async def change_task(task_id: int, body: TaskChange, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    who, via = await actor(request, db, body.by)
    old = (await db.execute(text(f"SELECT {_COLS} FROM kura_task WHERE id = :id FOR UPDATE"),
                            {"id": task_id})).mappings().first()
    if old is None:
        raise KuraError(404, "no_task", context={"task": task_id},
                        fix="list the tasks (kura_task.py list --all) and use an id that exists")
    change = {k: getattr(body, k) for k in FIELDS if getattr(body, k) is not None and getattr(body, k) != old[k]}
    change |= {k: v for k, v in (await cause_keys(db, body)).items() if v != old[k]}
    if body.kind is not None and body.kind != old["kind"]:
        change["kind"] = body.kind
    if body.design_doc is not None and (body.design_doc or None) != old["design_doc"]:
        change["design_doc"] = body.design_doc or None
    if body.priority is not None and body.priority != old["priority"]:
        change["priority"] = body.priority
    if not change and not body.blocked_by:
        return _row(old)
    withdrawing = change.get("state") == "withdrawn"
    if withdrawing:
        refusal = await _withdraw_refusal(db, task_id, dict(old), change, body.withdraw)
        if refusal:
            raise _refused(409, refusal)
        change |= {"withdrawn_reason": body.withdraw.reason, "withdrawn_superseded_by": body.withdraw.superseded_by,
                   "withdrawn_why": body.withdraw.why, "withdrawn_by": body.withdraw.decided_by}
    elif body.withdraw is not None:
        raise _refused(409, {"error": "withdraw_without_state",
                             "fix": "withdraw goes with state = withdrawn (取り下げ)"})
    gate(dict(old), dict(old) | change)
    new_state = change.get("state", old["state"])
    added = await _waits(db, task_id, body.blocked_by or [], who)
    if (old["state"] in task_waits.WAITING and new_state not in task_waits.WAITING) or withdrawing:
        await task_waits.settle(db, "task_id = :t", {"t": task_id}, "retired", who, via)   # left 待ち by hand
    if new_state != old["state"] or added:
        refusal = task_waits.gate_waiting(old["state"], new_state, await task_waits.pending(db, task_id))
        if refusal:
            await db.rollback()
            raise _refused(409, refusal)
    if added:
        change_note = {"blocked_by": [f"{w['on_kind']}:{w['on_ref']}" for w in added]}
    else:
        change_note = {}
    if not change:
        await _event(db, task_id, who, via, "set", change_note)
        await db.commit()
        return _row(old) | {"waits": await task_waits.pending(db, task_id)}
    sets = ", ".join(f"{k} = :{k}" for k in change)
    row = (await db.execute(text(
        f"UPDATE kura_task SET {sets}, updated_at = now(), "
        f"done_at = CASE WHEN CAST(:new_state AS text) = 'done' THEN coalesce(done_at, now()) END, "
        f"withdrawn_at = CASE WHEN CAST(:new_state AS text) = 'withdrawn' THEN now() ELSE withdrawn_at END "
        f"WHERE id = :id RETURNING {_COLS}"),
        {**change, "id": task_id, "new_state": change.get("state", old["state"])})).mappings().one()
    await _event(db, task_id, who, via, "set", {k: ("" if v is None else v) for k, v in change.items()} | change_note)
    returned = await task_waits.after_done(db, task_id) if change.get("state") == "done" else []
    failed = await task_waits.after_withdrawn(db, task_id, who, via) if withdrawing else []
    await db.commit()
    return _row(row) | {"waits": await task_waits.pending(db, task_id), **({"returned": returned} if returned else {}),
                        **({"failed_for": failed} if failed else {})}


@router.post("/sweep", dependencies=[Depends(canonical_only)])
async def sweep_waits(request: Request, by: str | None = None, db: AsyncSession = Depends(get_db)) -> dict:
    """Satisfy the waits the server can check itself (times passed, tasks done) and return freed tasks to 依頼
    (scripts/task_watch.py every 15 min)."""
    await actor(request, db, by)
    out = await task_waits.sweep(db)
    await db.commit()
    return out


@router.post("/events/{key}", dependencies=[Depends(canonical_only)])
async def fire_event(key: str, request: Request, by: str | None = None, db: AsyncSession = Depends(get_db)) -> dict:
    """Fire an event: every pending wait on it is satisfied (kura_task.py event <key>)."""
    if not re.fullmatch(r"[^\s]{1,120}", key):
        raise HTTPException(422, {"error": "bad_event", "fix": "an event key is 1-120 characters without spaces"})
    who, via = await actor(request, db, by)
    out = await task_waits.fire(db, key, who, via)
    await db.commit()
    return out


@router.post("/{task_id}/waits/{wait_id}", dependencies=[Depends(canonical_only)])
async def settle_wait(task_id: int, wait_id: int, body: task_waits.Settle, request: Request,
                      db: AsyncSession = Depends(get_db)) -> dict:
    """Settle one wait by hand (the agent answered, the owner decided): satisfied, failed or retired."""
    who, via = await actor(request, db, body.by)
    hit = await task_waits.settle(db, "id = :w AND task_id = :t", {"w": wait_id, "t": task_id}, body.standing, who, via)
    if not hit:
        raise KuraError(404, "task_wait_not_found", context={"task": task_id, "wait": wait_id},
                        fix="List the task's waits (kura_task.py show N) and name a pending one.")
    if body.note:
        await _event(db, task_id, who, via, "set", {"wait": wait_id, "note": body.note})
    returned = await task_waits.release(db, hit)
    await db.commit()
    return {"task": task_id, "wait": wait_id, "standing": body.standing, "returned": returned,
            "waits": await task_waits.pending(db, task_id)}


# --- the owner's steps (kura-ops #490, migration 0288, api/owner_actions.py) ------------------------------------------

@router.get("/owner-actions/pending", dependencies=[Depends(canonical_only)])
async def owner_actions_pending(response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    """The owner's steps still to do, oldest task first and in order; each says whether it is ready and, if not, why
    (an earlier step has not run; its SQL file is not merged and deployed yet)."""
    response.headers["Cache-Control"] = "no-store"
    steps = await owner_actions.pending(db)
    return {"count": len(steps), "ready": sum(1 for s in steps if s["ready"]), "steps": steps}


@router.post("/{task_id}/owner-actions", dependencies=[Depends(canonical_only)], status_code=201)
async def add_owner_actions(task_id: int, body: owner_actions.StepsIn, request: Request,
                            db: AsyncSession = Depends(get_db)) -> dict:
    """Write the steps that end the task's owner wait (the exact line, the node, the folder, what to check)."""
    who, via = await actor(request, db, body.by)
    for s in body.steps:
        why = owner_actions.refusal(s)
        if why:
            raise HTTPException(422, {"error": "owner_action_shape", "fix": why})
    wait_id = await owner_actions.owner_wait(db, task_id, body.wait_id)
    if wait_id is None:
        raise HTTPException(409, {"error": "no_owner_wait",
                                  "fix": "The steps belong to a pending owner wait: put the task in owner待ち with "
                                         "blocked_by [{\"on\": \"owner\", ...}] first, or name wait_id when it has several."})
    added = await owner_actions.add(db, wait_id, body.steps, who)
    await _event(db, task_id, who, via, "set", {"owner_actions": [a["id"] for a in added], "wait": wait_id})
    await db.commit()
    return {"task": task_id, "wait": wait_id, "steps": added}


@router.post("/owner-actions/{action_id}/result", dependencies=[Depends(canonical_only)])
async def owner_action_result(action_id: int, body: owner_actions.Result, request: Request,
                              db: AsyncSession = Depends(get_db)) -> dict:
    """Record that a step ran (exit code and time, never the output); the last step of a wait satisfies it."""
    who, via = await actor(request, db, body.by)
    out = await owner_actions.record(db, action_id, body, who, via)
    if out is None:
        raise HTTPException(409, {"error": "owner_action_not_pending",
                                  "fix": f"Step {action_id} does not exist or was already recorded "
                                         "(GET /api/tasks/owner-actions/pending)."})
    await db.commit()
    return out
