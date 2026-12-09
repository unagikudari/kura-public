"""The reconciler's per-tag decisions (tagger_candidate_state, 0266 — formerly tagger/reconciler_disposition.json),
written once per tick and read by the dashboard and the agent API.

A dispatch/lifecycle transition is not evidence that a trainer is running.
The live control row takes precedence over the last completed tick's decisions.
"""
from datetime import datetime, timezone
import json

from sqlalchemy import text

# Two 15-minute auto-cycle periods, plus timer accuracy. This is observation
# freshness, never a deadline that authorizes lifting a training restriction.
MAX_AGE_SECONDS = 32 * 60


# The tick's write: every decided tag in one statement; the table's trigger appends an event only where the
# disposition or reason changed (the lead 12-06: last_checked_at is overwritten, not an event).
WRITE_STATE = """
INSERT INTO tagger_candidate_state AS s (tag, tag_id, disposition, reason, detail, decided_at, last_checked_at)
SELECT d.key, n.tag_id, d.value->>'disposition', d.value->>'reason', d.value, now(), now()
FROM jsonb_each(CAST(:disp AS jsonb)) d LEFT JOIN tag_name n ON n.name = d.key AND n.ord = 0
ORDER BY d.key
ON CONFLICT (tag) DO UPDATE SET
    tag_id = EXCLUDED.tag_id, detail = EXCLUDED.detail, last_checked_at = EXCLUDED.last_checked_at,
    decided_at = CASE WHEN (s.disposition, s.reason) IS DISTINCT FROM (EXCLUDED.disposition, EXCLUDED.reason)
                      THEN EXCLUDED.decided_at ELSE s.decided_at END,
    disposition = EXCLUDED.disposition, reason = EXCLUDED.reason
"""
WRITE_PASS = """
INSERT INTO tagger_candidate_state_pass (id, checked_at, min_gt_positive, min_gt_negative, min_gt_labels)
VALUES (true, now(), :pos, :neg, :labels)
ON CONFLICT (id) DO UPDATE SET checked_at = EXCLUDED.checked_at, min_gt_positive = EXCLUDED.min_gt_positive,
    min_gt_negative = EXCLUDED.min_gt_negative, min_gt_labels = EXCLUDED.min_gt_labels
"""
READ_PASS = "SELECT checked_at, min_gt_negative FROM tagger_candidate_state_pass WHERE id"
READ_TAGS = "SELECT tag, detail FROM tagger_candidate_state WHERE last_checked_at >= :checked_at"


async def write_state(db, disp, *, min_gt_positive, min_gt_negative, min_gt_labels):
    """One tick's decisions (the reconciler's per-tag dict) and the floors it used; the caller commits."""
    await db.execute(text(WRITE_STATE), {"disp": json.dumps(disp, ensure_ascii=False, default=str)})
    await db.execute(text(WRITE_PASS), {"pos": int(min_gt_positive), "neg": int(min_gt_negative),
                                        "labels": int(min_gt_labels)})


async def read_state(db, *, now=None):
    """The last tick's decisions as the document observe() checks (None when no tick has written yet)."""
    row = (await db.execute(text(READ_PASS))).mappings().one_or_none()
    if row is None:
        return observe(None, now=now)
    tags = {r["tag"]: (json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"])
            for r in (await db.execute(text(READ_TAGS), {"checked_at": row["checked_at"]})).mappings()}
    return observe({"generated_at": row["checked_at"].isoformat(), "tags": tags,
                    "min_gt_negative": row["min_gt_negative"]}, now=now)


def observe(doc, *, now=None):
    result = {"scope": "automatic_reconciler", "includes_dedicated_jobs": False,
              "observation_state": "missing", "generated_at": None,
              "age_seconds": None, "max_age_seconds": MAX_AGE_SECONDS,
              "tags": {}, "min_gt_negative": None}
    if doc is None:
        return result
    try:
        stamp = datetime.fromisoformat(doc["generated_at"])
        if stamp.tzinfo is None:
            raise ValueError("timestamp must include timezone")
        tags = doc["tags"]
        if not isinstance(tags, dict) or any(
            not isinstance(row, dict) or not isinstance(row.get("disposition"), str)
            or (row.get("reason") is not None and not isinstance(row["reason"], str))
            for row in tags.values()
        ):
            raise ValueError("invalid tag dispositions")
        minimum = doc.get("min_gt_negative")
        if minimum is not None and (type(minimum) is not int or minimum < 0):
            raise ValueError("invalid minimum negative count")
        age = ((now or datetime.now(timezone.utc)) - stamp).total_seconds()
        if age < -60:
            raise ValueError("timestamp is in the future")
        result.update(observation_state="current" if age <= MAX_AGE_SECONDS else "stale",
                      generated_at=stamp.isoformat(), age_seconds=max(0, age),
                      tags=tags, min_gt_negative=minimum)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        result["observation_state"] = "invalid"
    return result


async def progress(db, *, now=None):
    result = await read_state(db, now=now)
    control = (await db.execute(text(
        "SELECT paused, halt_reason FROM tagger_reconciler_state WHERE id"
    ))).mappings().one_or_none()
    result.update(paused=True if control is None else bool(control["paused"]),
                  halt_reason="control_row_missing" if control is None else control["halt_reason"],
                  execution_state="unobserved")
    result["current"] = not result["paused"] and result["observation_state"] == "current"
    # Keep old tags as historical evidence, explicitly not current decisions.
    return result


def describe_decision(row):
    """Plain text only; the HTML caller must escape both known and future reasons."""
    disposition = row.get("disposition", "unknown")
    reason = row.get("reason") or "理由未記録"
    if reason == "downstream_saturated":
        return f"学習待ち行列の上限（{row.get('backlog', '?')}/{row.get('backlog_max', '?')}）"
    labels = {"decision_defer": "再開条件待ち", "decision_block": "決定により停止",
              "decision_dismiss": "対象外の決定", "dispatch_failed": "学習依頼の送信失敗",
              "in_flight": "学習依頼済・実行未確認", "dispatch": "学習依頼済・実行未確認",
              "hold": "待機", "held": "保留", "hold_noop": "保留の記録失敗"}
    reason = {"awaiting_dedicated_retrain": "専用の再学習待ち",
              "awaiting_trainer_capability": "学習機能の対応待ち",
              "dispatch_cap": "今回の依頼件数の上限",
              "insufficient_labels": "教師データ不足"}.get(reason, reason)
    return f"{labels.get(disposition, disposition)}: {reason}"
