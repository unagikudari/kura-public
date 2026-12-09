"""The owner's age check as one mechanism (#194, owner 2026-12-05 『child 判定は特別な作業にならないよう』).

docs/notes/age-question-design.md. Workers, the judge and the LoRA gate only ask (age_question); only the owner answers
(age_answer), from any screen; the gate reads age_state. Nothing here touches a tag or a post (age-check ruling 4).

    POST /api/age/questions                 ask about posts                 any signed-in user or agent token
    POST /api/age/questions/{id}/withdraw   withdraw a question asked by mistake, with a reason   its asker or the owner
    POST /api/age/answers                   the owner's answer              the owner's browser session only
    GET  /api/age/pools/{id}/pending        one pool's answer coverage + the ids with no answer yet
    POST /api/age/pools/{id}/answers        the owner's bulk answer for a whole pool   the owner's browser session only
    GET  /api/age/queue                     the waiting posts, oldest first (list shape)
    GET  /api/age/state?post_ids=           the state of up to 500 posts (machine shape: thumbnails, gates)
    GET  /api/age/posts/{id}                one post's questions and answers (detail shape)

Who may answer is checked twice: here (a browser-session token of the owner's user; an agent token, the machine key or
another user's session is refused) and by age_answer_record in the database (condition 1, kuralead 2026-12-05).
"""
from __future__ import annotations

import json
import os
import re
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import _parse_token_header, get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError

HUMAN_NOTE = "local human login"          # api/human_login.py: the token a browser sign-in issues
ASKABLE = ("youth_tag", "tagger_youth_tag", "age_doubt", "character_guess", "judge_flag", "age_tag_sample",
           "age_tag_uncertain")   # 0268, 0275 (#342)   # 'migrated' is written by the migration only
MAX_IDS = 500
# owner 12-05: height, build, head-to-body ratio or small breasts are no ground for a child. A worker who doubts from the
# picture names where they looked, from these kinds only (the table's CHECK says the same).
DOUBT_KINDS = ("face", "body_without_secondary_sex_characteristics", "clothes_or_belongings", "context")


def canonical():
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "age_canonical_required", fix="Use the canonical Kura API.")


router = APIRouter(prefix="/api/age", dependencies=[Depends(canonical)])


async def _session_user(request: Request, db: AsyncSession) -> tuple[int, str] | None:
    """(user id, name) when the request carries a browser-session token (a human sign-in), else None."""
    creds = await _parse_token_header(request)
    if creds is None:
        return None
    username, token = creds
    row = (await db.execute(text(
        'SELECT u.id, u.name, t.note FROM user_token t JOIN "user" u ON u.id = t.user_id WHERE t.token = :t AND t.enabled '
        "AND (t.expiration_time IS NULL OR t.expiration_time > now())"), {"t": token})).first()
    if row is None or row.name != username or row.note != HUMAN_NOTE:
        return None
    key = (await db.execute(text("SELECT 1 FROM human_login_key WHERE user_id = :u AND revoked_at IS NULL LIMIT 1"),
                            {"u": row.id})).first()
    return (row.id, row.name) if key else None


async def owner_session(request: Request, db: AsyncSession) -> int | None:
    """The user id when the request is a browser session of one of the owner's users (kura_owner — the database list
    the recording function checks too), else None."""
    s = await _session_user(request, db)
    if s is None:
        return None
    row = (await db.execute(text("SELECT 1 FROM kura_owner WHERE user_id = :u"), {"u": s[0]})).first()
    return s[0] if row else None


# The recording functions' refusals (migration 0235) as answers, not 500s.
_SQLSTATE = {"42501": (403, "age_owner_only"), "55000": (409, "age_question_withdrawn"),
             "23514": (409, "age_owner_already_answered"),     # 0236: not_child / not_minor is not asked again
             "P0002": (404, "age_question_not_found"), "22023": (422, "age_bad_value")}


def _refusal(exc: Exception) -> KuraError | None:
    code = getattr(getattr(exc, "orig", None), "sqlstate", None) or getattr(getattr(exc, "orig", None), "pgcode", None)
    if code in _SQLSTATE:
        status, error = _SQLSTATE[code]
        return KuraError(status, error, fix=str(getattr(exc, "orig", exc)).splitlines()[0][:300])
    return None


async def _call(db: AsyncSession, sql: str, params: dict):
    from sqlalchemy.exc import DBAPIError
    try:
        return await db.execute(text(sql), params)
    except DBAPIError as exc:
        await db.rollback()
        refusal = _refusal(exc)
        if refusal is None:
            raise
        raise refusal from exc


async def _asker(request: Request, db: AsyncSession) -> tuple[int, str]:
    """(user id, via) of whoever asks. The machine key alone names no one, so it cannot ask."""
    user = getattr(request.state, "kura_authenticated_user", None)
    if user is None and request.headers.get("authorization"):
        user = await get_current_user(request, db)
    if user is None:
        raise KuraError(401, "age_asker_required",
                        fix="Ask with your own user token (Authorization: Token base64(user:token)) — the asker is recorded.")
    return user.user_id, ("session" if await _session_user(request, db) else "token")


def _ids(raw: str | None) -> list[int]:
    try:
        ids = sorted({int(x) for x in (raw or "").split(",") if x.strip()})
    except ValueError:
        raise KuraError(422, "age_bad_post_ids", fix="post_ids is a comma-separated list of post ids.")
    if not ids or len(ids) > MAX_IDS:
        raise KuraError(422, "age_bad_post_ids", fix=f"Give 1 to {MAX_IDS} post ids.")
    return ids


def _check_ground(reason: str, evidence: dict) -> None:
    if len(json.dumps(evidence)) > 4000:
        raise KuraError(422, "age_evidence_too_large", fix="Keep evidence under 4 KB: name the source, not its content.")
    if reason == "age_doubt" and evidence.get("kind") not in DOUBT_KINDS:
        raise KuraError(422, "age_doubt_kind_required",
                        fix=f"With reason age_doubt, evidence.kind names where you looked: one of {', '.join(DOUBT_KINDS)} "
                            "(height, build or small breasts are not grounds — owner 2026-12-05).")


async def _known_and_states(db: AsyncSession, ids: list[int]) -> tuple[set[int], dict[int, str]]:
    """The posts that exist, and the ones already waiting or answered 『子どもではない』 (their own or an exact copy's)."""
    known = {r[0] for r in await db.execute(text("SELECT id FROM post WHERE id = ANY(:ids)"), {"ids": ids})}
    states = {r[0]: r[1] for r in await db.execute(text(
        "SELECT post_id, state FROM age_state WHERE post_id = ANY(:ids) AND state IN ('pending', 'not_child')"), {"ids": ids})}
    return known, states


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post_ids: list[int] = Field(min_length=1, max_length=MAX_IDS)
    reason: Literal[ASKABLE]  # type: ignore[valid-type]
    evidence: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)


@router.post("/questions")
async def ask(body: Ask, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Ask the owner about posts. A post already waiting is counted, not asked again; an unknown id is named. A post the
    owner answered 『子どもではない』 (its own or an exact copy's latest answer) is refused, never sent to the owner again
    (owner 2026-12-05: 『not child を振っているものを、更に検証に投げないこと』) — the database refuses it too."""
    uid, via = await _asker(request, db)
    _check_ground(body.reason, body.evidence)
    ids = sorted(set(body.post_ids))
    known, states = await _known_and_states(db, ids)
    waiting = {i for i, st in states.items() if st == "pending"}
    answered = sorted(i for i, st in states.items() if st == "not_child")
    new = [i for i in ids if i in known and i not in states]
    if new:
        await _call(db, (
            "INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
            "SELECT unnest(CAST(:ids AS int[])), CAST(:reason AS text), CAST(:ev AS jsonb), :note, :uid, :via"),
            {"ids": new, "reason": body.reason, "ev": json.dumps(body.evidence), "note": body.note, "uid": uid, "via": via})
        await db.commit()
    out = {"asked": new, "already_waiting": sorted(waiting), "unknown_posts": sorted(set(ids) - known)}
    if answered:
        out["refused_owner_answered_not_child"] = answered
        out["refused_reason"] = "owner が『子どもではない』と答えた画像には問いを立てない (owner 2026-12-05)"
    return out


class AskItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post_id: int
    reason: Literal[ASKABLE]  # type: ignore[valid-type]
    evidence: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)


class AskBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[AskItem] = Field(min_length=1, max_length=MAX_IDS)


@router.post("/questions/batch")
async def ask_batch(body: AskBatch, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Ask about many posts, each with its own reason and evidence (a sweep that found different grounds per post).
    The same rules as POST /questions, per item: one result per post — asked, already_waiting,
    refused_owner_answered_not_child, unknown_post, or a refusal of the ground itself (its error code); a refused item
    does not stop the others. A post listed twice is asked once, with its first item."""
    uid, via = await _asker(request, db)
    first: dict[int, AskItem] = {}
    for item in body.items:
        first.setdefault(item.post_id, item)
    ids = sorted(first)
    known, states = await _known_and_states(db, ids)
    results, new = {}, []
    for pid in ids:
        item = first[pid]
        if pid not in known:
            results[pid] = "unknown_post"
        elif states.get(pid) == "not_child":
            results[pid] = "refused_owner_answered_not_child"
        elif states.get(pid) == "pending":
            results[pid] = "already_waiting"
        else:
            try:
                _check_ground(item.reason, item.evidence)
            except KuraError as e:
                results[pid] = e.error
                continue
            new.append(item)
    if new:
        await _call(db, (
            "INSERT INTO age_question (post_id, reason, evidence, note, asked_by_user_id, via) "
            "SELECT i.post_id, i.reason, i.evidence, i.note, :uid, :via "
            "FROM unnest(CAST(:ids AS int[]), CAST(:reasons AS text[]), CAST(:evs AS jsonb[]), CAST(:notes AS text[])) "
            "AS i(post_id, reason, evidence, note)"),
            {"ids": [i.post_id for i in new], "reasons": [i.reason for i in new],
             "evs": [json.dumps(i.evidence) for i in new], "notes": [i.note for i in new], "uid": uid, "via": via})
        await db.commit()
        results.update({i.post_id: "asked" for i in new})
    counts: dict[str, int] = {}
    for r in results.values():
        counts[r] = counts.get(r, 0) + 1
    out = {"results": [{"post_id": pid, "result": results[pid]} for pid in ids], "counts": counts}
    if counts.get("refused_owner_answered_not_child"):
        out["refused_reason"] = "owner が『子どもではない』と答えた画像には問いを立てない (owner 2026-12-05)"
    return out


class Withdraw(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/questions/{question_id}/withdraw")
async def withdraw(question_id: int, body: Withdraw, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid, _via = await _asker(request, db)
    row = (await db.execute(text("SELECT asked_by_user_id, withdrawn_at FROM age_question WHERE id = :id"),
                            {"id": question_id})).first()
    if row is None:
        raise KuraError(404, "age_question_not_found", fix="Check the question id (GET /api/age/posts/{post_id}).")
    if row.withdrawn_at is not None:
        raise KuraError(409, "age_question_withdrawn", fix="It is already withdrawn.")
    if uid != row.asked_by_user_id and await owner_session(request, db) is None:
        raise KuraError(403, "age_withdraw_not_yours", fix="Only its asker or the owner withdraws a question.")
    await _call(db, "SELECT age_question_withdraw(:id, :uid, :reason)",
                {"id": question_id, "uid": uid, "reason": body.reason})
    await db.commit()
    return {"withdrawn": question_id}


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post_id: int
    answer: Literal["child", "not_child", "unknown"]     # 『子どもではない』— the owner does not state an age
    question_id: int | None = None
    note: str = Field(default="", max_length=500)


async def _pin_child_absent(db: AsyncSession, post_ids: list[int], uid: int) -> int:
    """The owner's not-a-child answer is also a tag judgment (owner 2026-12-10): take the `child` tag off where
    present and pin it absent — the same audit+pin shape as the tag endpoints, so the pin-fed paths (tagger GT,
    the teacher gate's pin union) record the same judgment as age_state. Returns how many posts lost the tag.
    A retracted answer does not undo the pin: it stands as the owner's recorded tag judgment."""
    if not post_ids:
        return 0
    tid = (await db.execute(text("SELECT tag_id FROM tag_name WHERE name = 'child' AND ord = 0"))).scalar()
    if tid is None:
        return 0
    actor = (await db.execute(text('SELECT name FROM "user" WHERE id = :uid'), {"uid": uid})).scalar() or str(uid)
    await db.execute(text("SELECT set_config('kura.tag_actor', 'human', true)"))
    removed = (await db.execute(text(
        "DELETE FROM post_tag WHERE post_id = ANY(:ids) AND tag_id = :tid RETURNING post_id"),
        {"ids": post_ids, "tid": tid})).scalars().all()
    if removed:
        await db.execute(text("UPDATE post SET version = version + 1, last_edit_time = now() WHERE id = ANY(:ids)"),
                         {"ids": list(removed)})
    await db.execute(text(
        "WITH aud AS ("
        "  INSERT INTO post_tag_audit (post_id, actor_type, actor_id, source, added_tags, removed_tags) "
        "  SELECT pid, 'human', :actor, 'pin_absent:child', '{}', '{}' "
        "  FROM unnest(CAST(:ids AS int[])) AS pid "
        "  RETURNING id, post_id"
        ") "
        "INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by, audit_id) "
        "SELECT aud.post_id, :tid, 'absent', :by, aud.id FROM aud "
        "ON CONFLICT (post_id, tag_id) DO UPDATE SET "
        "  state = 'absent', pinned_by = EXCLUDED.pinned_by, "
        "  audit_id = EXCLUDED.audit_id, pinned_at = now()"),
        {"ids": post_ids, "actor": actor, "tid": tid, "by": actor})
    return len(removed)


@router.post("/answers")
async def answer(body: Answer, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """The owner's answer. Refused for an agent token, the machine key and any other user's session (403); the database
    function refuses again if the answering user is not the owner."""
    uid = await owner_session(request, db)
    if uid is None:
        raise KuraError(403, "age_owner_only",
                        fix="年齢の答えは owner のブラウザからだけ (agent のトークン・機械用キー・他の利用者は答えられません)。")
    exists = (await db.execute(text("SELECT 1 FROM post WHERE id = :id"), {"id": body.post_id})).first()
    if exists is None:
        raise KuraError(404, "age_post_not_found", fix="Check the post id.")
    await _call(db, "SELECT age_answer_record(:post_id, :answer, :qid, :uid, 'session', :note)",
                {"post_id": body.post_id, "answer": body.answer, "qid": body.question_id, "uid": uid, "note": body.note})
    if body.answer == "not_child":
        await _pin_child_absent(db, [body.post_id], uid)
    await db.commit()
    return await _detail(db, body.post_id)


async def _askable(db: AsyncSession, post_id: int, state: str | None) -> bool:
    """Whether a screen offers 「年齢を問う」 for this post (owner 12-06: only where it is plausible — a mistap next to the
    answers must not ask about every picture): it carries an age tag (age_tag, 0268; before it the exclusion list) or
    has a judge's flag, and the owner has not answered not_child."""
    if state == "not_child":
        return False
    if (await db.execute(text("SELECT to_regclass('public.age_tag') IS NOT NULL"))).scalar():
        tagged = "EXISTS (SELECT 1 FROM post_tag pt JOIN age_tag a ON a.tag_id = pt.tag_id WHERE pt.post_id = :id)"
        params: dict = {"id": post_id}
    else:
        from api.tagger_core.post_exclusion import YOUTH_NAMED_TAGS, YOUTH_TAGS
        tagged = ("EXISTS (SELECT 1 FROM post_tag pt JOIN tag_name n ON n.tag_id = pt.tag_id "
                  "WHERE pt.post_id = :id AND lower(n.name) = ANY(:names))")
        params = {"id": post_id, "names": list(YOUTH_TAGS + YOUTH_NAMED_TAGS)}
    flagged = "EXISTS (SELECT 1 FROM age_question q WHERE q.post_id = :id AND q.reason = 'judge_flag')"
    return bool((await db.execute(text(f"SELECT {tagged} OR {flagged}"), params)).scalar())


@router.post("/answers/{answer_id}/retract")
async def retract(answer_id: int, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """The owner takes an answer back (取り消し, owner 12-06): the post goes back to the answer before it, or to pending
    with its question open again (0269 age_answer_retract — the answer itself is never rewritten). Owner only."""
    uid = await owner_session(request, db)
    if uid is None:
        raise KuraError(403, "age_owner_only", fix="取り消せるのは owner のブラウザだけ。")
    post = (await db.execute(text("SELECT post_id FROM age_answer WHERE id = :id"), {"id": answer_id})).scalar()
    if post is None:
        raise KuraError(404, "age_answer_not_found", fix="Check the answer id (GET /api/age/posts/{post_id}).")
    reopened = (await _call(db, "SELECT age_answer_retract(:id, :uid)", {"id": answer_id, "uid": uid})).scalar()
    await db.commit()
    return {"retracted": answer_id, "reopened_questions": int(reopened or 0), **(await _detail(db, post))}


def _state_row(r) -> dict:
    return {"state": r.state, "reasons": list(r.reasons or []), "answered_on": r.answered_on}


@router.get("/state")
async def state(response: Response, post_ids: str = Query(...), db: AsyncSession = Depends(get_db),
                user: User = Depends(get_current_user)) -> dict:
    """{states: {post_id: {state, reasons, answered_on}}} — posts with neither a question nor an answer are absent."""
    response.headers["Cache-Control"] = "private, no-store"
    rows = await db.execute(text("SELECT post_id, state, reasons, answered_on FROM age_state WHERE post_id = ANY(:ids)"),
                            {"ids": _ids(post_ids)})
    return {"states": {str(r.post_id): _state_row(r) for r in rows}}


async def _pool_age(db: AsyncSession, pool_id: int) -> tuple[dict, list[int]]:
    """(counts by age state, ids a bulk answer would record) for one pool's members: no state row (never asked)
    or pending (asked, not answered). Members already answered keep their answer and are only counted."""
    rows = (await db.execute(text(
        "SELECT pp.post_id, s.state FROM pool_post pp LEFT JOIN age_state s ON s.post_id = pp.post_id "
        "WHERE pp.pool_id = :pid ORDER BY pp.ord"), {"pid": pool_id})).all()
    counts = {"members": len(rows), "not_child": 0, "child": 0, "unknown": 0, "pending": 0, "unanswered": 0}
    answerable: list[int] = []
    for pid_, st in rows:
        if st is None:
            counts["unanswered"] += 1
            answerable.append(pid_)
        elif st == "pending":
            counts["pending"] += 1
            answerable.append(pid_)
        elif st in counts:
            counts[st] += 1
    return counts, answerable


@router.get("/pools/{pool_id}/pending")
async def pool_pending(pool_id: int, response: Response, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)) -> dict:
    """Age-answer coverage of one pool: counts by state, plus the member ids with no answer yet (never asked or
    waiting) — the set a bulk answer records. Deformation and art style read better across a pool than one picture
    at a time (owner 2026-12-10), which is why the bulk answer is by pool."""
    response.headers["Cache-Control"] = "private, no-store"
    if (await db.execute(text("SELECT 1 FROM pool WHERE id = :id"), {"id": pool_id})).first() is None:
        raise KuraError(404, "age_pool_not_found", fix="Check the pool id.")
    counts, answerable = await _pool_age(db, pool_id)
    return {"pool_id": pool_id, "counts": counts, "answerable_ids": answerable}


class PoolAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: Literal["child", "not_child", "unknown"] = "not_child"
    note: str = Field(default="", max_length=400)


@router.post("/pools/{pool_id}/answers")
async def pool_answer(pool_id: int, body: PoolAnswer, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """The owner's bulk answer for a whole pool: every member with no answer yet gets this answer in one transaction
    (a waiting member's open question is carried as the answer's question, so it closes); members already answered
    keep their answer. A not_child answer also takes the child tag off and pins it absent (owner 2026-12-10).
    Owner session only, like POST /answers — the database refuses again."""
    uid = await owner_session(request, db)
    if uid is None:
        raise KuraError(403, "age_owner_only",
                        fix="年齢の答えは owner のブラウザからだけ (agent のトークン・機械用キー・他の利用者は答えられません)。")
    if (await db.execute(text("SELECT 1 FROM pool WHERE id = :id"), {"id": pool_id})).first() is None:
        raise KuraError(404, "age_pool_not_found", fix="Check the pool id.")
    counts, answerable = await _pool_age(db, pool_id)
    recorded = closed = child_tag_removed = 0
    if answerable:
        note = (f"pool {pool_id} bulk" + (f": {body.note.strip()}" if body.note.strip() else ""))[:500]
        rows = (await db.execute(text(
            "SELECT pid, (SELECT q.id FROM age_question q WHERE q.post_id = pid AND q.withdrawn_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.question_id = q.id) "
            "ORDER BY q.asked_at DESC LIMIT 1) AS qid FROM unnest(CAST(:ids AS int[])) AS pid"),
            {"ids": answerable})).all()
        closed = sum(1 for _, qid in rows if qid is not None)
        await _call(db, "SELECT age_answer_record(t.pid, :answer, t.qid, :uid, 'session', :note) "
                        "FROM unnest(CAST(:ids AS int[]), CAST(:qids AS bigint[])) AS t(pid, qid)",
                    {"ids": [r[0] for r in rows], "qids": [r[1] for r in rows],
                     "answer": body.answer, "uid": uid, "note": note})
        if body.answer == "not_child":
            child_tag_removed = await _pin_child_absent(db, [r[0] for r in rows], uid)
        await db.commit()
        recorded = len(rows)
    return {"pool_id": pool_id, "answer": body.answer, "recorded": recorded,
            "closed_questions": closed, "child_tag_removed": child_tag_removed, "counts_before": counts}


@router.get("/waiting")
async def waiting(request: Request, response: Response, db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)) -> dict:
    """{pending, can_answer}: the count behind the header's entry to the age check (owner 12-06: every screen shows
    where the waiting questions are, hidden at 0). One count over age_state; the queue itself is /queue."""
    response.headers["Cache-Control"] = "private, no-store"
    n = (await db.execute(text("SELECT count(*) FROM age_state WHERE state = 'pending'"))).scalar()
    return {"pending": int(n or 0), "can_answer": await owner_session(request, db) is not None}


@router.get("/tags")
async def age_tags(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    """{tags}: the age tags (age_tag) — the workers send their scores for these with each completion (#342 step 3)."""
    rows = (await db.execute(text("SELECT name FROM age_tag ORDER BY name"))).scalars().all()
    return {"tags": list(rows)}


@router.get("/tag-precision")
async def tag_precision(response: Response, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)) -> dict:
    """{rows, computed_at}: per age tag, the owner's answers on its random sample — precision = child / answered with
    its 95% Wilson interval, and how many of the tag's posts the owner has answered (#342). Read from the 2-minute
    statistic (dashboard_stats 'age_tag_precision'), never the view per request."""
    from api.services import dashboard_stats
    response.headers["Cache-Control"] = "private, no-store"
    rows, at = await dashboard_stats.read(db, "age_tag_precision", [])
    return {"rows": rows or [], "computed_at": at.isoformat() if at else None}


_EVIDENCE_TAG_KEYS = ("tag", "tags", "character_tags")
_QUOTED = re.compile(r"""['"]([^'"]{1,128})['"]""")


def _evidence_tags(evidence) -> list[str]:
    """Tag names a question's evidence gives (#388): the one tag a sample asks about (evidence.tag), a list, or the text
    of one as a worker wrote it ("['a', 'b']").
    Read only; the evidence is never rewritten."""
    names: list[str] = []
    for key in _EVIDENCE_TAG_KEYS:
        v = evidence.get(key) if isinstance(evidence, dict) else None
        if isinstance(v, str) and not _QUOTED.search(v):
            v = [v]                                   # one plain name: the sampled tag
        items = v if isinstance(v, list) else _QUOTED.findall(v) if isinstance(v, str) else []
        names += [str(x).strip() for x in items if str(x).strip()]
    return list(dict.fromkeys(names))[:12]


async def _tag_descriptions(db: AsyncSession, names: set[str]) -> dict[str, str | None]:
    """{name: tag.description or None} in one query for a whole page of questions (the description's only source)."""
    if not names:
        return {}
    rows = await db.execute(text("SELECT n.name, t.description FROM tag_name n JOIN tag t ON t.id = n.tag_id "
                                 "WHERE n.name = ANY(:names)"), {"names": sorted(names)})
    return {name: (d or "").strip() or None for name, d in rows}


@router.get("/queue")
async def queue(request: Request, response: Response, reason: str | None = Query(None), limit: int = Query(50, ge=1, le=200),
                offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                user: User = Depends(get_current_user)) -> dict:
    """The waiting posts, oldest question first: {rows, total, facets: {reason: {key: n}}, can_answer}."""
    response.headers["Cache-Control"] = "private, no-store"
    if reason is not None and reason not in ASKABLE + ("migrated",):
        raise KuraError(422, "age_bad_reason", fix=f"reason is one of {', '.join(ASKABLE + ('migrated',))}.")
    where = "s.state = 'pending'" + (" AND CAST(:reason AS text) = ANY(s.reasons)" if reason else "")
    params = {"reason": reason, "limit": limit, "offset": offset}
    rows = (await db.execute(text(f"""
        SELECT s.post_id, s.reasons, p.version, q.asked_at, q.id AS question_id, q.evidence, q.note,
               coalesce(u.name, 'migration') AS asked_by
        FROM age_state s JOIN post p ON p.id = s.post_id
        LEFT JOIN LATERAL (SELECT * FROM age_question q WHERE q.withdrawn_at IS NULL
                      AND q.post_id IN (SELECT s.post_id UNION ALL SELECT d.id FROM post d WHERE d.duplicate_of = s.post_id)
                      ORDER BY q.asked_at DESC LIMIT 1) q ON true
        LEFT JOIN "user" u ON u.id = q.asked_by_user_id
        WHERE {where} ORDER BY q.asked_at NULLS LAST, s.post_id LIMIT :limit OFFSET :offset"""), params)).mappings().all()
    total = (await db.execute(text(f"SELECT count(*) FROM age_state s WHERE {where}"), params)).scalar()
    facets = {r[0]: r[1] for r in await db.execute(text(
        "SELECT r, count(*) FROM age_state s, unnest(s.reasons) r WHERE s.state = 'pending' GROUP BY r"))}
    named = {r["post_id"]: _evidence_tags(r["evidence"]) for r in rows}
    known = await _tag_descriptions(db, {n for ns in named.values() for n in ns})
    out = [{"post_id": r["post_id"], "reasons": list(r["reasons"] or []), "question_id": r["question_id"],
            "asked_at": r["asked_at"].isoformat() if r["asked_at"] else None, "asked_by": r["asked_by"],
            "evidence": r["evidence"], "note": r["note"],
            "tags": [{"name": n, "description": known.get(n)} for n in named[r["post_id"]]],
            "thumbnail_url": f"/api/post/{r['post_id']}/thumbnail?v={r['version']}"} for r in rows]
    return {"rows": out, "total": total, "facets": {"reason": facets}, "limit": limit, "offset": offset,
            "can_answer": await owner_session(request, db) is not None}


async def _detail(db: AsyncSession, post_id: int) -> dict:
    st = (await db.execute(text("SELECT post_id, state, reasons, answered_on FROM age_state WHERE post_id = :id"),
                           {"id": post_id})).first()
    qs = (await db.execute(text("""
        SELECT q.id, q.post_id, q.reason, q.evidence, q.note, q.asked_at, coalesce(u.name, 'migration') AS asked_by,
               q.withdrawn_at, q.withdrawn_reason
        FROM age_question q LEFT JOIN "user" u ON u.id = q.asked_by_user_id
        WHERE q.post_id IN (SELECT id FROM post WHERE id = :id OR duplicate_of = :id
                            OR id = (SELECT duplicate_of FROM post WHERE id = :id AND status IN ('exact_dup', 'pixel_dup')))
        ORDER BY q.asked_at DESC LIMIT 50"""), {"id": post_id})).mappings().all()
    ans = (await db.execute(text("""
        SELECT a.id, a.post_id, a.answer, a.answered_at, a.note,
               EXISTS (SELECT 1 FROM age_answer_retraction r WHERE r.answer_id = a.id) AS retracted
        FROM age_answer a
        WHERE a.post_id IN (SELECT id FROM post WHERE id = :id OR duplicate_of = :id
                            OR id = (SELECT duplicate_of FROM post WHERE id = :id AND status IN ('exact_dup', 'pixel_dup')))
        ORDER BY a.answered_at DESC LIMIT 20"""), {"id": post_id})).mappings().all()
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"post_id": post_id, **(_state_row(st) if st else {"state": None, "reasons": [], "answered_on": None}),
            "questions": [dict(q, asked_at=iso(q["asked_at"]), withdrawn_at=iso(q["withdrawn_at"])) for q in qs],
            "answers": [dict(a, answered_at=iso(a["answered_at"])) for a in ans]}


@router.get("/posts/{post_id}")
async def post_detail(post_id: int, request: Request, response: Response, db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    out = await _detail(db, post_id)
    out["askable"] = await _askable(db, post_id, out.get("state"))
    out["can_answer"] = await owner_session(request, db) is not None
    return out
