"""What the tagger is learning now, and why each recent tag stopped (owner 2026-11-28).

Read model only: registrations, learning executions, lifecycle events, review
sets and patches. Nothing here starts, retries or approves work.
"""
import asyncio
from datetime import datetime, timezone

from sqlalchemy import bindparam, text

from api.tagger_core.dashboard_actions import learning_rows, learning_reason, label_fixable

WINDOW = "7 days"

LATEST_REGISTRATIONS = text(f"""
    WITH recent AS (
        SELECT r.*, count(*) OVER (PARTITION BY r.tag_id) AS attempts,
               row_number() OVER (PARTITION BY r.tag_id ORDER BY r.requested_at DESC, r.id DESC) AS rank
        FROM tagger_registration_request r
        WHERE r.requested_at > now() - interval '{WINDOW}'
    )
    SELECT n.name AS tag, r.id, r.status, r.review_class, r.rejected_reason,
           r.metrics->'support' AS support, r.requested_at, r.attempts
    FROM recent r JOIN tag_name n ON n.tag_id=r.tag_id AND n.ord=0
    WHERE r.rank=1
    ORDER BY r.requested_at DESC
""")

RUNNING = text("""
    SELECT n.name AS tag, e.event_id, e.state, e.updated_at, e.retry_after, e.failure_count
    FROM tagger_learning_execution e JOIN tag_name n ON n.tag_id=e.tag_id AND n.ord=0
    WHERE e.state IN ('measuring', 'registration_pending', 'retry_wait')
    ORDER BY e.updated_at
""")

# A lifecycle event that queued training and has no execution yet.
QUEUED = text(f"""
    SELECT DISTINCT ON (l.tag_id) n.name AS tag, l.id, l.to_stage, l.occurred_at
    FROM tagger_lifecycle_event l JOIN tag_name n ON n.tag_id=l.tag_id AND n.ord=0
    WHERE l.occurred_at > now() - interval '{WINDOW}'
    ORDER BY l.tag_id, l.occurred_at DESC, l.id DESC
""")

EXECUTED = text("SELECT event_id FROM tagger_learning_execution WHERE event_id IN :ids").bindparams(
    bindparam("ids", expanding=True))

def open_sets_sql(population: str):
    return text(f"""
    SELECT tag, purpose, lane, queue_sha256, schema_version, total - answered AS remaining, created_at
    FROM ({population}) counts
    WHERE answered < total AND purpose IN ('training_support', 'historical_label_recheck')
""")

RESULTS = text(f"""
    SELECT (SELECT count(*) FROM tagger_registration_request
             WHERE requested_at > now() - interval '{WINDOW}') AS judged,
           (SELECT count(DISTINCT tag_id) FROM tagger_patch
             WHERE status='approved' AND updated_at > now() - interval '{WINDOW}') AS approved,
           (SELECT jsonb_build_object('tag', tag, 'version', version, 'at', updated_at)
              FROM tagger_patch WHERE status='approved' ORDER BY updated_at DESC, id DESC LIMIT 1) AS last_approved,
           (SELECT jsonb_build_object('release_id', a.release_id, 'generation', a.generation, 'at', r.created_at)
              FROM tagger_release_active a JOIN tagger_release r ON r.id=a.release_id WHERE a.id=1) AS release
""")

AWAITING_RELEASE = text("""
    SELECT DISTINCT ON (p.tag_id) p.tag, p.version, p.updated_at
    FROM tagger_patch p
    WHERE p.status='approved'
      AND p.updated_at > (SELECT r.created_at FROM tagger_release_active a
                          JOIN tagger_release r ON r.id=a.release_id WHERE a.id=1)
    ORDER BY p.tag_id, p.version DESC
""")


def _iso(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


def _short_of_floor_sql():
    from api.tagger_core.post_exclusion import training_label_in
    return text(f"""
WITH floors AS (
    SELECT sum(ceil(value::numeric)) FILTER (WHERE key IN ('min_gt_positive','min_val_pos_support'))::int AS positive,
           sum(ceil(value::numeric)) FILTER (WHERE key IN ('min_gt_negative','min_held_out_samples'))::int AS negative
    FROM tagger_config
    WHERE key IN ('min_gt_positive','min_val_pos_support','min_gt_negative','min_held_out_samples')
    HAVING count(*)=4 AND min(value::numeric)>0
), waiting AS (
    SELECT DISTINCT n.tag_id, c.tag FROM tagger_head_candidate c
    JOIN tag_name n ON n.name=c.tag AND n.ord=0
    WHERE c.status='candidate' OR (c.status='held' AND c.hold_reason_class='insufficient_gt')
), labels AS (
    SELECT g.tag_id, count(*) FILTER (WHERE g.verdict='positive') AS positive,
           count(*) FILTER (WHERE g.verdict='negative') AS negative
    FROM tagger_gt_label g
    WHERE g.tag_id IN (SELECT tag_id FROM waiting) AND g.derived_from='human_correction' AND {training_label_in('g')}
    GROUP BY g.tag_id
)
SELECT w.tag FROM waiting w CROSS JOIN floors f LEFT JOIN labels l ON l.tag_id=w.tag_id
WHERE coalesce(l.positive,0) < f.positive OR coalesce(l.negative,0) < f.negative
""")


def _deficits_sql():
    from api.tagger_core.post_exclusion import training_label_in
    return text(f"""
WITH floors AS (
    SELECT sum(ceil(value::numeric)) FILTER (WHERE key IN ('min_gt_positive','min_val_pos_support'))::int AS positive,
           sum(ceil(value::numeric)) FILTER (WHERE key IN ('min_gt_negative','min_held_out_samples'))::int AS negative
    FROM tagger_config
    WHERE key IN ('min_gt_positive','min_val_pos_support','min_gt_negative','min_held_out_samples')
    HAVING count(*)=4 AND min(value::numeric)>0
), tags AS (
    SELECT n.tag_id, n.name AS tag FROM tag_name n WHERE n.ord=0 AND n.name = ANY(CAST(:tags AS text[]))
), labels AS (
    SELECT g.tag_id, count(*) FILTER (WHERE g.verdict='positive') AS positive,
           count(*) FILTER (WHERE g.verdict='negative') AS negative
    FROM tagger_gt_label g
    WHERE g.tag_id IN (SELECT tag_id FROM tags) AND g.derived_from='human_correction' AND {training_label_in('g')}
    GROUP BY g.tag_id
)
SELECT t.tag, greatest(0, f.positive-coalesce(l.positive,0)) AS short_positive,
       greatest(0, f.negative-coalesce(l.negative,0)) AS short_negative,
       coalesce(l.positive,0) AS positive, coalesce(l.negative,0) AS negative
FROM tags t CROSS JOIN floors f LEFT JOIN labels l ON l.tag_id=t.tag_id
""")


def expected_images(short_positive, short_negative, positive, negative):
    """Images to answer before the floor is reached, at the tag's present positive rate: an answer does not choose
    its side (kuralead 2026-12-01). With no labels yet, half and half; a side never seen yet counts as one."""
    import math
    rate = (positive + 0.5) / (positive + negative + 1.0)
    need = 0.0
    if short_positive:
        need = max(need, short_positive / rate)
    if short_negative:
        need = max(need, short_negative / (1.0 - rate))
    return math.ceil(need)


_CACHE: dict = {}
CACHE_S = 60.0


async def _cached(key, compute):
    """Dashboard reads, held a minute per process: the compact review list asked both on every load (~0.4 s each,
    #152; kura-cc-tagger 2026-12-04). Answers move these numbers by a few labels; a minute's lag is honest here."""
    import time
    hit = _CACHE.get(key)
    if hit is not None and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    value = await compute()
    _CACHE[key] = (time.monotonic(), value)
    return value


async def blocked_shortfall(db, blocked):
    """{tag: images still needed} for the blocked tags (the rest of their sets is optional)."""
    if not blocked:
        return {}
    return await _cached(("shortfall", tuple(sorted(blocked))), lambda: _blocked_shortfall(db, blocked))


async def _blocked_shortfall(db, blocked):
    from api.tagger_core.label_identity import evaluation_audit_ids
    rows = (await db.execute(_deficits_sql(), {"tags": list(blocked),
                                               "evaluation_audits": await evaluation_audit_ids(db)})).mappings().all()
    return {r["tag"]: expected_images(r["short_positive"], r["short_negative"], r["positive"], r["negative"])
            for r in rows}


async def blocked_tags(db):
    return await _cached(("blocked",), lambda: _blocked_tags(db))


KEPT_FRESH_S = 600


async def kept_blocked(db):
    """(blocked tags, {tag: images still needed}) as the dashboard timer keeps them (#488: ~1 s cold per request, the
    owner's review screen); counted here only when the kept row is missing or older than KEPT_FRESH_S."""
    import datetime as _dt
    from api.services import dashboard_stats
    value, at = await dashboard_stats.read(db, "review_blocked")
    if isinstance(value, dict) and at is not None and (
            _dt.datetime.now(_dt.timezone.utc) - at).total_seconds() < KEPT_FRESH_S:
        return list(value.get("blocked") or []), dict(value.get("shortfall") or {})
    blocked = await blocked_tags(db)
    return blocked, await blocked_shortfall(db, blocked)


async def _blocked_tags(db):
    """Tags whose learning answers to images would unblock: the latest judgement stopped for missing labels, or
    (kuralead 2026-12-01) a candidate still short of the human labels learning needs before it can even start —
    its seed and negative sets are needed, not optional (bar_censor 0/1, dark_penis 96/9)."""
    rows = (await db.execute(LATEST_REGISTRATIONS)).mappings().all()
    # The evaluation-answer audit ids are passed in, read once a minute per process (1.440.1): recomputing them in the
    # statement re-parsed every review event's JSON and made the compact review list take ~1 s (#152, 2026-12-04).
    from api.tagger_core.label_identity import evaluation_audit_ids
    short = (await db.execute(_short_of_floor_sql(), {"evaluation_audits": await evaluation_audit_ids(db)})).scalars().all()
    return sorted({r["tag"] for r in rows if label_fixable(r)} | set(short))


async def _next_poll():
    """The learning timer's next start, when this API runs beside it (primary)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "--user", "show", "kura-tagger-learn.timer",
            "-p", "NextElapseUSecRealtime", "--timestamp=unix",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 1.0)
    except (OSError, asyncio.TimeoutError):
        return None
    value = out.decode(errors="replace").strip().partition("=")[2].lstrip("@")
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).isoformat() if value else None
    except ValueError:
        return None


async def read(db):
    registrations = [dict(r) for r in (await db.execute(LATEST_REGISTRATIONS)).mappings().all()]
    executions = [dict(r) for r in (await db.execute(RUNNING)).mappings().all()]
    latest_events = (await db.execute(QUEUED)).mappings().all()
    training = [r for r in latest_events if r["to_stage"] == "training"]
    executed = set()
    if training:
        executed = {r[0] for r in (await db.execute(EXECUTED, {"ids": [r["id"] for r in training]})).all()}
    queued = [dict(tag=r["tag"], at=r["occurred_at"]) for r in training if r["id"] not in executed]
    from api.services.dashboard_review_catalog import population_sql
    sets = [dict(r) for r in (await db.execute(open_sets_sql(await population_sql(db)))).mappings().all()]
    awaiting = [dict(r) for r in (await db.execute(AWAITING_RELEASE)).mappings().all()]
    results = dict((await db.execute(RESULTS)).mappings().one())

    last = None
    if registrations:
        latest = registrations[0]
        last = dict(tag=latest["tag"], at=_iso(latest["requested_at"]), passed=latest["status"] == "validated",
                    reason=learning_reason(latest))
    running = [dict(tag=e["tag"], since=_iso(e["updated_at"]),
                    state="retry" if e["state"] == "retry_wait" else "running",
                    retry_after=_iso(e["retry_after"]), failures=e["failure_count"]) for e in executions]
    nxt = None
    if not any(r["state"] == "running" for r in running):
        nxt = dict(tag=queued[0]["tag"] if queued else None, at=await _next_poll())
    rows = learning_rows(registrations, running, queued, awaiting, sets)
    return dict(
        jobs=dict(running=running, last=last, next=nxt),
        tags=[{k: _iso(v) for k, v in row.items()} for row in rows],
        results=dict(judged=results["judged"], approved=results["approved"],
                     last_approved=results["last_approved"], release=results["release"]),
    )
