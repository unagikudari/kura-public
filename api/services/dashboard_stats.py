"""Report statistics over the large tables, computed on a cadence instead of per request (incident #153).

Owner 2026-11-29: a page answers in 40 ms; over 200 ms is an incident; 「二度と特殊化させるな」. The tagger dashboard
recomputed these aggregates on every request — character coverage over 69 M post_tag rows (1.9 s), human evidence
(420 ms), the release's sweep (340 ms), throughput and churn over seven days of audit, human support (675 ms).
They are statistics: a few minutes of lag is honest when the page says when they were computed. A timer
(scripts/dashboard_stats_refresh.py, every 2 minutes) stores each as one row of dashboard_stat; pages read the rows.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from decimal import Decimal

from sqlalchemy import text

THROUGHPUT = (
    "SELECT actor_id, host, release_id, "
    "count(*) FILTER (WHERE created_at > now() - interval '24 hours') AS n24h, "
    "count(*) AS n7d, "
    "coalesce(sum(cardinality(added_tags)), 0) AS added_7d, "
    "coalesce(sum(cardinality(removed_tags)), 0) AS removed_7d, "
    "max(created_at) AS last_seen "
    "FROM post_tag_audit "
    "WHERE source = 'auto_tag' AND created_at > now() - interval '7 days' "
    "GROUP BY actor_id, host, release_id "
    "ORDER BY n7d DESC LIMIT 30"
)
TAG_CHURN = (
    "WITH ev AS ("
    "  SELECT source, actor_type, unnest(added_tags) AS tag, 1 AS is_add, 0 AS is_rm FROM post_tag_audit "
    "    WHERE (source='auto_tag' OR actor_type='human') AND created_at > now() - interval '7 days' "
    "  UNION ALL "
    "  SELECT source, actor_type, unnest(removed_tags) AS tag, 0 AS is_add, 1 AS is_rm FROM post_tag_audit "
    "    WHERE (source='auto_tag' OR actor_type='human') AND created_at > now() - interval '7 days'"
    ") "
    "SELECT tag, "
    "  coalesce(sum(is_add) FILTER (WHERE source='auto_tag'), 0) AS auto_add, "
    "  coalesce(sum(is_rm)  FILTER (WHERE source='auto_tag'), 0) AS auto_rm, "
    "  coalesce(sum(is_add) FILTER (WHERE actor_type='human'),   0) AS man_add, "
    "  coalesce(sum(is_rm)  FILTER (WHERE actor_type='human'),   0) AS man_rm "
    "FROM ev GROUP BY tag"
)
# The automation panel's short-term figures (#152: 92 ms per dashboard request on primary): the last 24 h of the
# tagger's own work, and for each reap-authorized tag its current count and what reap removed in 24 h.
# Both walk the last 24 h of post_tag_audit (~276k rows a day, 99% the tagger's: 150 ms warm, 1.3 s cold — #432,
# EXPLAIN 12-06), so only the stats timer runs them; the screen reads the stored row (auto_activity_shown). The
# marker in the text is the slow-query watch's background declaration (scripts/slow_query_watch.py); the comment
# alone does not change pg_stat_statements' entry (it keeps the text it saw first), so each statement also says
# `created_at IS NOT NULL` and is a new entry carrying the comment.
STAT_TIMER_MARK = "/* kura:background dashboard_stat_timer */ "
AUTO_ACTIVITY_24H = (
    STAT_TIMER_MARK + "SELECT "
    "count(*) FILTER (WHERE created_at > now()-interval '1 hour') AS c1h, "
    "coalesce(sum(cardinality(added_tags)) FILTER (WHERE created_at > now()-interval '1 hour'),0) AS a1h, "
    "coalesce(sum(cardinality(removed_tags)) FILTER (WHERE created_at > now()-interval '1 hour'),0) AS r1h, "
    "count(*) AS c24h, "
    "coalesce(sum(cardinality(added_tags)),0) AS a24h, "
    "coalesce(sum(cardinality(removed_tags)),0) AS r24h "
    "FROM post_tag_audit WHERE source='auto_tag' AND created_at IS NOT NULL AND created_at > now()-interval '24 hours'"
)
REAP_TAG_COUNTS = (
    "SELECT tn.name, count(*) AS cur FROM post_tag pt JOIN tag_name tn ON tn.tag_id = pt.tag_id "
    "WHERE tn.name = ANY(:tags) GROUP BY tn.name"
)
# unnest once (a correlated subquery per tag seq-scanned 99k rows each time, ~1.7 s, 2026-07-22).
REAP_24H = (
    STAT_TIMER_MARK + "SELECT rt AS tag, count(*) AS n FROM post_tag_audit a, unnest(a.removed_tags) rt "
    "WHERE a.source='auto_tag' AND a.created_at IS NOT NULL AND a.created_at > now()-interval '24 hours' "
    "AND rt = ANY(:tags) "
    "GROUP BY rt"
)
DATETIME_FIELDS = {"throughput": ("last_seen",)}


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


async def _rows(db, sql, params=None):
    return [dict(r) for r in (await db.execute(text(sql), params or {})).mappings().all()]


async def _evidence(db):
    from api.tagger_core.dashboard_evidence import EVIDENCE_SQL
    return await _rows(db, EVIDENCE_SQL)


async def _sweep(db):
    from api.services import tagger_situation
    rid = (await db.execute(text("SELECT release_id FROM tagger_release_active WHERE id = 1"))).scalar_one_or_none()
    return await tagger_situation.sweep_coverage(db, rid) if rid is not None else None


async def _character(db):
    from api.services import tagger_situation
    return await tagger_situation.character_coverage(db)


async def _provenance(db):
    from api.services import tagger_situation
    return await tagger_situation.provenance_marker_counts(db)


async def _viewing_copy_gaps(db):
    from api.services import viewing_copy
    return await viewing_copy.gaps(db)


async def _human_support(db):
    from api.services.dashboard_human_support import read_human_support
    return await read_human_support(db)


async def _tagging_queue(db):
    from api.services import tagging_queue
    return await tagging_queue.by_status(db)


async def auto_activity(db, tags) -> dict:
    """{"activity": the tagger's last 1 h / 24 h, "tags": {tag: {"cur", "reaped_24h"}}} for these reap tags."""
    row = (await db.execute(text(AUTO_ACTIVITY_24H))).mappings().one()
    activity = {k: int(row[k] or 0) for k in ("c1h", "a1h", "r1h", "c24h", "a24h", "r24h")}
    counts, reaped = {}, {}
    if tags:
        counts = {r["name"]: int(r["cur"]) for r in await _rows(db, REAP_TAG_COUNTS, {"tags": list(tags)})}
        reaped = {r["tag"]: int(r["n"]) for r in await _rows(db, REAP_24H, {"tags": list(tags)})}
    return {"activity": activity,
            "tags": {t: {"cur": counts.get(t, 0), "reaped_24h": reaped.get(t, 0)} for t in sorted(tags)}}


ACTIVITY_KEYS = ("c1h", "a1h", "r1h", "c24h", "a24h", "r24h")


def auto_activity_shown(stored, tags) -> dict:
    """What the dashboard shows from the timer's stored auto_activity, never counting itself (#432): zeros before the
    first computation, and a reap tag only once the timer has counted it (a newly authorized tag appears at the next
    pass, within 2 minutes) — not a 0 that was never measured."""
    stored = stored or {}
    activity = {k: int((stored.get("activity") or {}).get(k) or 0) for k in ACTIVITY_KEYS}
    counted = stored.get("tags") or {}
    return {"activity": activity, "tags": {t: counted[t] for t in sorted(tags) if t in counted}}


def reap_authorized_tags() -> list[str]:
    """The tags the server's reap gate allows (tagger/reap_authorized.json), [] when unreadable."""
    from api.state_paths import reap_authority_path
    try:
        return sorted(set(json.loads(reap_authority_path().read_text()).get("authorized") or []))
    except Exception:  # noqa: BLE001 - an unreadable file means no authorized tags, as the dashboard reads it
        return []


async def _gt_counts(db):
    rows = await _rows(db, "SELECT tag, count(*) FILTER (WHERE verdict='positive') AS pos, "
                           "count(*) FILTER (WHERE verdict='negative') AS neg FROM tagger_gt_label GROUP BY tag")
    return {r["tag"]: [int(r["pos"]), int(r["neg"])] for r in rows}


async def _review_blocked(db):
    from api.services import dashboard_learning as L
    blocked = await L._blocked_tags(db)
    return {"blocked": blocked, "shortfall": await L._blocked_shortfall(db, blocked)}


REVIEW_PROGRESS_DRIFT = """
WITH recount AS (
    SELECT m.queue_sha256, count(*) AS members, count(a.event_id) AS answered
    FROM tagger_review_set_member m LEFT JOIN tagger_review_member_answer a USING (queue_sha256, post_id)
    GROUP BY 1)
SELECT count(*) FROM recount r LEFT JOIN tagger_review_set_progress p USING (queue_sha256)
WHERE (p.queue_sha256 IS NULL AND r.answered > 0) OR p.members <> r.members OR p.answered <> r.answered"""


async def _review_progress_drift(db):
    """#488: the sets whose kept counts (tagger_review_set_progress, 0287) differ from a recount — 0 is the only
    right answer; the lifecycle health turns red otherwise. A set with no answer has no row (it is open)."""
    if not (await db.execute(text("SELECT to_regclass('public.tagger_review_set_progress') IS NOT NULL"))).scalar():
        return None
    return {"sets": int((await db.execute(text(REVIEW_PROGRESS_DRIFT))).scalar())}


STATS = {
    "tagging_queue": _tagging_queue,
    "gt_counts": _gt_counts,
    "throughput": lambda db: _rows(db, THROUGHPUT),
    "tag_churn": lambda db: _rows(db, TAG_CHURN),
    "evidence": _evidence,
    "sweep_coverage": _sweep,
    "character_coverage": _character,
    "human_support": _human_support,
    "auto_activity": lambda db: auto_activity(db, reap_authorized_tags()),
    "provenance_markers": _provenance,
    "viewing_copy_gaps": _viewing_copy_gaps,
    # #342: each age tag's precision from the owner's answers on its random sample (view age_tag_precision, 0268) —
    # the tagged_posts count walks post_tag, so the age page reads this row; every 2 minutes (no cadence entry)
    "age_tag_precision": lambda db: _rows(db, "SELECT * FROM age_tag_precision ORDER BY tagged_posts DESC"),
    # #488: the review screen's blocked tags and what each still needs (~1 s cold per request, 12-06 23:5x) — every 2
    # minutes here; the screen reads this row (dashboard_learning.kept_blocked)
    "review_blocked": _review_blocked,
    "review_progress_drift": _review_progress_drift,   # #488: kept review counts against a recount, once a day
}


# How often each statistic is worth recomputing, in seconds; the timer runs every 2 minutes and anything not listed
# is recomputed each time. kuralead 2026-12-04: the slow-query watch's first notices were these aggregates — 7 s of
# database work every 2 minutes, character coverage alone ~2.9 s — for numbers that move over hours or a week.
CADENCE_S = {
    "character_coverage": 1800,   # 69 M post_tag rows; coverage moves by a fraction of a percent a day
    "tag_churn": 600,             # seven days of audit
    "throughput": 600,            # 24 h / 7 d counts
    "evidence": 600,
    "sweep_coverage": 600,
    "provenance_markers": 1800,   # an importer's marker over ~700k post_tag rows; read by /api/tagger/situation (#278)
    "viewing_copy_gaps": 1800,    # one pass over post and post_rendition; read by the status card (#309)
    "review_progress_drift": 86400,   # every set's members and answers recounted once a day (#488)
}


async def _due(db, keys, now) -> list:
    """The statistics whose last computation is older than their cadence (all of them before the first run)."""
    try:
        rows = (await db.execute(text("SELECT key, extract(epoch FROM computed_at) FROM dashboard_stat"))).all()
    except Exception:  # noqa: BLE001 - no table yet: everything is due
        await db.rollback()
        return list(keys)
    last = {k: float(t) for k, t in rows}
    return [k for k in keys if now - last.get(k, 0.0) >= CADENCE_S.get(k, 0)]


async def refresh(db, keys=None, *, now=None) -> dict:
    """Compute and store each statistic that is due; one transaction per statistic so a failure costs only that
    row. Naming keys computes them regardless of cadence."""
    done = {}
    if keys is None:
        keys = await _due(db, list(STATS), time.time() if now is None else now)
    for key in keys:
        started = time.perf_counter()
        try:
            value = _plain(await STATS[key](db))
        except Exception as e:  # noqa: BLE001 - a timeout costs only this row: it keeps its last value and computed_at
            await db.rollback()
            done[key] = f"failed: {type(e).__name__}"
            continue
        ms = int((time.perf_counter() - started) * 1000)
        await db.execute(text("""
            INSERT INTO dashboard_stat(key, value, computed_at, compute_ms)
            VALUES (:key, CAST(:value AS jsonb), now(), :ms)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, computed_at = EXCLUDED.computed_at,
                                            compute_ms = EXCLUDED.compute_ms
        """), {"key": key, "value": json.dumps(value), "ms": ms})
        await db.commit()
        done[key] = ms
    return done


async def store(db, key, value) -> None:
    """Keep a value computed outside refresh() (the dashboards' cards, written by the same timer) as a row."""
    await db.execute(text("""
        INSERT INTO dashboard_stat(key, value, computed_at, compute_ms) VALUES (:key, CAST(:value AS jsonb), now(), 0)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, computed_at = EXCLUDED.computed_at
    """), {"key": key, "value": json.dumps(_plain(value))})
    await db.commit()


async def read(db, key, default=None):
    """(value, computed_at) of a statistic, or (default, None) before its first computation or on a node without
    the table (the replica: it is canonical-only)."""
    if not (await db.execute(text("SELECT to_regclass('public.dashboard_stat') IS NOT NULL"))).scalar_one():
        return default, None
    row = (await db.execute(text("SELECT value, computed_at FROM dashboard_stat WHERE key = :key"),
                            {"key": key})).one_or_none()
    if row is None or row.value is None:
        return default, None
    value = row.value
    for field in DATETIME_FIELDS.get(key, ()):
        for item in value:
            if item.get(field):
                item[field] = datetime.fromisoformat(item[field])
    return value, row.computed_at
