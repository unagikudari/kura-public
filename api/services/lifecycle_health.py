"""Read-only lifecycle health for the tagger dashboard (owner ruling 2026-11-23:
alerts live on the kura dashboard, nothing is sent elsewhere).

It answers the questions an operator would otherwise ask an agent:
when did the loop last publish, does every expected worker actually run each
published head (and if not, why), what is each pending candidate waiting on,
and why did recent candidates stop.
"""
import json
import os
import time
from pathlib import Path

from sqlalchemy import text

from api import site_rules

HEARTBEAT_WINDOW_MINUTES = 5
CHECKOUT_LAG_FILE = (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                     / "kura-tagger" / "checkout-lag.json")
CHECKOUT_LAG_STALE_S = 1800  # the measuring timer runs every 10 min
LAG_PROBLEMS = {"behind", "unreachable", "unknown_commit", "serving_stale"}


GPU_STATE_DIR = Path(os.environ.get("KURA_GPU_STATE_DIR") or Path.home() / ".local/state/kura-gpu")
GPU_STATE_STALE_S = 120  # written every 30 s


def gpu_state(directory=GPU_STATE_DIR, *, host=None, now=time.time):
    """This node's GPU state (scripts/gpu_state.py, every 30 s; kuralead 2026-11-30): amdgpu kernel errors in the last
    hour by source (kernel / agent-vlm / comfy / tagger) and whether agent-vlm is paused. Any error pauses agent-vlm to protect the owner's ComfyUI generations."""
    import socket
    path = Path(directory) / f"{host or socket.gethostname()}.json"
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"state": "unmeasured"}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-gpu-state/1":
        return {"state": "unmeasured"}
    import datetime
    try:
        age = now() - datetime.datetime.fromisoformat(doc["updated_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return {"state": "unmeasured"}
    errors = doc.get("amdgpu_errors") or {}
    vlm = doc.get("agent_vlm") or {}
    count = errors.get("count")
    state = "stale" if age > GPU_STATE_STALE_S else ("unknown" if count is None else ("errors" if count else "ok"))
    sources = {k: v.get("count") for k, v in (errors.get("sources") or {}).items() if isinstance(v, dict)}
    return {"state": state, "age_s": int(age), "count": count, "last": errors.get("last"), "sources": sources,
            "paused": bool(vlm.get("paused")), "last_action": vlm.get("last_action"),
            "comfy_busy": doc.get("comfy_busy")}


def checkout_lag(path=CHECKOUT_LAG_FILE, *, now=time.time):
    """Each node's checkout against origin/main (scripts/checkout_lag.py, every 10 min on primary).

    2026-11-29: nodec ran three versions behind for hours and nobody knew. A node is a
    problem when it has lacked a commit of origin/main for longer than the measurement's
    max lag, cannot be reached, or runs a commit the canonical node does not know. A missing
    or old measurement is itself reported: silence is not evidence that every node is current."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"state": "unmeasured", "nodes": []}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-checkout-lag/1" or not isinstance(doc.get("nodes"), list):
        return {"state": "unmeasured", "nodes": []}
    age = now() - float(doc.get("observed_at") or 0)
    nodes = [n for n in doc["nodes"] if isinstance(n, dict) and isinstance(n.get("host"), str)]
    problems = [n for n in nodes if n.get("state") in LAG_PROBLEMS]
    return {"state": "stale" if age > CHECKOUT_LAG_STALE_S else ("lagging" if problems else "current"),
            "observed_age_s": int(age), "max_lag_s": doc.get("max_lag_s"), "nodes": nodes,
            "problems": [n["host"] for n in problems]}


INGEST_STALL_S = 3 * 3600      # no new post for this long while work waits is a stall


def ingest_state(last_post_age_s, posts_last_hour, backlog, oldest_pending_age_s, *, stall_s=INGEST_STALL_S):
    """Is anything reaching the archive? (owner 2026-11-29: no post for 9 hours while 604
    tasks waited, and "completed 4/h" — all "already complete" skips — hid it.) Measured by what matters: new
    posts per hour and the age of the oldest waiting task, not completed tasks."""
    stalled = backlog > 0 and (last_post_age_s is None or last_post_age_s >= stall_s)
    return {"state": "stalled" if stalled else "flowing" if posts_last_hour else "idle",
            "last_post_age_s": last_post_age_s, "posts_last_hour": posts_last_hour,
            "backlog": backlog, "oldest_pending_age_s": oldest_pending_age_s}


async def ingest_health(db):
    """Bounded reads: the newest post by primary key, posts of the last hour among the newest 20 000, and the pending
    work queue's count with its oldest age (absent queue reads as 0)."""
    last = (await db.execute(text("""
        SELECT EXTRACT(EPOCH FROM (now() AT TIME ZONE 'utc') - creation_time)::bigint FROM post ORDER BY id DESC LIMIT 1
    """))).scalar()
    hour = (await db.execute(text("""
        SELECT count(*) FROM post WHERE id > (SELECT COALESCE(max(id), 0) - 20000 FROM post)
          AND creation_time > (now() AT TIME ZONE 'utc') - interval '1 hour'
    """))).scalar() or 0
    backlog, oldest = 0, None
    return ingest_state(last, hour, backlog or 0, oldest)


def worker_reason(worker):
    """Why a worker has not confirmed a published head. None when confirmed."""
    if worker["confirmed"]:
        return None
    if worker["reported_at"] is None or not worker["fresh"]:
        return "heartbeat_missing"
    if worker["expected_provider"] and worker["provider"] != worker["expected_provider"]:
        return "provider_mismatch"
    if worker["release_id"] != worker["active_release_id"]:
        return "release_mismatch"
    return "not_executed_since_publication"


REASON_TEXT = {
    "heartbeat_missing": "ワーカーの報告が {window} 分以上ありません（停止中か不調）",
    "provider_mismatch": "期待する実行環境 {expected} に対して {provider} で動いています",
    "release_mismatch": "ワーカーが別の release {release} で動いています",
    "not_executed_since_publication": ("公開後、現在の受領・閾値・適用方法でこの head を実行した記録がありません"
                                       "（未実行か、ワーカー再起動後の受領がまだ）"),
}


async def published_head_health(db):
    from api.services.execution_receipts import published_candidate_coverage

    coverage = await published_candidate_coverage(db)
    if not coverage:
        return []
    state = (await db.execute(text("""
        SELECT e.host, e.profile, e.expected_provider,
               h.provider, h.release_id, h.reported_at,
               coalesce(h.reported_at >= clock_timestamp() - make_interval(mins => :window), false) AS fresh,
               (SELECT release_id FROM tagger_release_active WHERE id = 1) AS active_release_id
        FROM tagger_expected_worker e
        LEFT JOIN LATERAL (
            SELECT provider, release_id, reported_at FROM tagger_worker_heartbeat hb
            WHERE hb.host = e.host AND hb.profile = e.profile
            ORDER BY reported_at DESC LIMIT 1
        ) h ON true
        WHERE NOT e.opportunistic
    """), {"window": HEARTBEAT_WINDOW_MINUTES})).mappings().all()
    by_worker = {(row["host"], row["profile"]): dict(row) for row in state}
    heads = []
    for tag, result in sorted(coverage.items()):
        workers = []
        for worker in result["workers"]:
            row = by_worker.get((worker["host"], worker["profile"]), {})
            merged = {**row, **worker}
            merged.setdefault("reported_at", None)
            merged.setdefault("fresh", False)
            workers.append({"host": worker["host"], "profile": worker["profile"],
                            "confirmed": worker["confirmed"], "reason": worker_reason(merged),
                            "expected_provider": merged.get("expected_provider"),
                            "provider": merged.get("provider"),
                            "release_id": merged.get("release_id"),
                            "reported_at": merged.get("reported_at")})
        heads.append({"tag": tag, "complete": result["complete"], "workers": workers})
    return heads


PENDING_LIMIT = 50


async def pending_candidates(db):
    """One query for every pending candidate's latest recorded evaluation; the
    worker-trial count is computed only where the floors were met."""
    from api.services.qualification_evidence import runtime_report_coverage

    rows = (await db.execute(text("""
        SELECT r.id, r.tag, r.requested_at, r.metrics->'production_review'->>'scope' AS scope,
               (SELECT convert_from(ce.document, 'UTF8')::jsonb->'report'->>'state'
                FROM tagger_candidate_evaluation ce
                WHERE ce.registration_id = r.id
                ORDER BY ce.recorded_at DESC LIMIT 1) AS evaluation,
               count(*) OVER () AS total
        FROM tagger_registration_request r
        WHERE r.status = 'pending'
          AND r.id = (SELECT newer.id FROM tagger_registration_request newer
                      WHERE newer.tag_id = r.tag_id ORDER BY requested_at DESC, id DESC LIMIT 1)
        ORDER BY r.requested_at
        LIMIT :limit
    """), {"limit": PENDING_LIMIT})).mappings().all()
    result = []
    for row in rows:
        entry = {key: row[key] for key in ("id", "tag", "requested_at", "scope", "evaluation")}
        if row["evaluation"] == "point_floors_met_review_required":
            try:
                coverage = await runtime_report_coverage(db, row["id"])
                entry["workers_passed"] = sum(w["state"] == "reported_pass" for w in coverage["workers"])
                entry["workers_expected"] = len(coverage["workers"])
            except (ValueError, KeyError, TypeError):
                entry["evaluation"] = "unreadable"
        entry["waiting_on"] = waiting_on(entry)
        result.append(entry)
    total = rows[0]["total"] if rows else 0
    return {"candidates": result, "hidden": max(0, total - len(result))}


def waiting_on(entry):
    """The next step a pending candidate needs, from its latest recorded evaluation."""
    scope = entry.get("scope")
    if scope is None:
        return "legacy_without_production_review"
    if scope != "catalog_sample_outside_frozen_gt_groups":
        return "publication_scope_ineligible"
    evaluation = entry.get("evaluation")
    if evaluation is None:
        return "no_evaluation_recorded"
    if evaluation == "unreadable":
        return "evidence_unreadable"
    if evaluation == "awaiting_human_judgments":
        return "human_review_answers"
    if evaluation == "measured_floor_not_met":
        return "quality_floor_not_met"
    if evaluation == "insufficient_observed_support":
        return "more_review_support"
    if evaluation != "point_floors_met_review_required":
        return "evaluation_unresolved"
    if entry.get("workers_passed", 0) < entry.get("workers_expected", 0):
        return "worker_trials"
    return "verification_and_publication"


WAITING_TEXT = {
    "legacy_without_production_review": "旧形式の登録（本番審査の範囲がない）",
    "publication_scope_ineligible": "評価専用の範囲なので公開対象外",
    "no_evaluation_recorded": "評価の記録がまだない（審査キュー未作成の可能性）",
    "evidence_unreadable": "評価や試験の記録が読めない（要調査）",
    "human_review_answers": "人の審査の回答待ち",
    "quality_floor_not_met": "精度の基準に届いていない",
    "more_review_support": "審査件数が足りない",
    "evaluation_unresolved": "評価が未確定",
    "worker_trials": "ワーカー試験待ち",
    "verification_and_publication": "検証と公開の手前（次の tick で進むはず）",
}


async def recent_stops(db, days=7):
    rows = (await db.execute(text("""
        SELECT coalesce(review_class, '-') AS review_class,
               split_part(coalesce(rejected_reason, ''), ' gt(', 1) AS reason,
               count(*) AS n, count(DISTINCT tag) AS tags
        FROM tagger_registration_request
        WHERE status = 'rejected' AND requested_at >= now() - make_interval(days => :days)
        GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 12
    """), {"days": days})).mappings().all()
    return [dict(row) for row in rows]


REPEATED_FAILURES = 3


async def repeated_learning_failures(db, minimum=REPEATED_FAILURES):
    """Training that keeps failing (kuralead 2026-11-29: smegma failed 11 times over 5 days
    and nothing said so). Unfinished executions only; a settled or registered one is done."""
    rows = (await db.execute(text("""
        SELECT n.name AS tag, e.event_id, e.state, e.failure_count, e.reason, e.retry_after, e.updated_at
        FROM tagger_learning_execution e JOIN tag_name n ON n.tag_id = e.tag_id AND n.ord = 0
        WHERE e.failure_count >= :minimum AND e.state IN ('measuring', 'registration_pending', 'retry_wait')
        ORDER BY e.failure_count DESC, e.updated_at
    """), {"minimum": minimum})).mappings().all()
    return [dict(row) for row in rows]


async def last_publication(db):
    row = (await db.execute(text("""
        SELECT max(created_at) AS at, count(*) FILTER (WHERE created_at >= now() - interval '30 days') AS last_30d
        FROM tagger_patch WHERE status = 'approved'
    """))).mappings().one()
    return dict(row)


def learning_progress():
    """The learning controller's latest progress (api/tagger_core/learning_status.py), or None."""
    try:
        from api.tagger_core import learning_status
        return learning_status.read()
    except Exception:  # noqa: BLE001 - an unreadable hint is "no learning here"
        return None


API_SERVING_FILE = (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                    / "kura" / "api-serving.json")


def api_serving(path=API_SERVING_FILE):
    """The last kura-api reload or migration restart on this node (scripts/kura_api_reload.py)."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"state": "none"}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-api-serving/1":
        return {"state": "none"}
    return {"state": doc.get("state") or ("ok" if doc.get("ok") else "failed"), "detail": doc.get("detail"),
            "head": doc.get("head"), "at": doc.get("at")}


EXTENSION_TREES_FILE = (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                        / "kura" / "status" / "kura-extension-trees.json")


def extension_trees(path=EXTENSION_TREES_FILE):
    """The pins' extension trees this node runs units from (scripts/extension_sync.py, every checkout-pull tick):
    red when one is not at its pinned commit or has uncommitted changes (the lead 12-06). Not put back automatically."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"state": "unmeasured", "rows": []}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-status/1" or not isinstance(doc.get("rows"), list):
        return {"state": "unmeasured", "rows": []}
    return {"state": "red" if doc["rows"] else "ok", "rows": doc["rows"], "at": doc.get("updated_at")}


HTTP_ERRORS_FILE = (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                    / "kura" / "http-errors.json")
HTTP_ERRORS_STALE_S = 1200


def http_errors(path=HTTP_ERRORS_FILE, *, now=time.time):
    """Errors users were answered with in the last hour (scripts/http_errors.py, every 5 min).

    Owner 2026-11-29: 「500 が頻繁でまともに閲覧できない」. As with page time (40 ms, over 200 ms
    is an incident), the target is zero: any count is an incident."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"state": "unmeasured"}
    if not isinstance(doc, dict) or doc.get("schema") != "kura-http-errors/1":
        return {"state": "unmeasured"}
    total = (int(doc.get("api_5xx") or 0) + int(doc.get("proxy_upstream_failures") or 0)
             + int(doc.get("machine_workers_down") or 0))   # the machine workers' split silently gone (#579)
    state = "stale" if now() - float(doc.get("at") or 0) > HTTP_ERRORS_STALE_S else ("incident" if total else "clean")
    return {"state": state, "total": total, **{k: doc.get(k) for k in
            ("api_5xx", "proxy_upstream_failures", "machine_workers_down", "api_paths", "proxy_paths", "busiest_minutes")}}


def replica_propagation(now=time.time):
    """The last migration's replica ledger stamp (api/replica_propagation.py), or its absence."""
    from api.replica_propagation import STATE_FILE
    try:
        doc = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {"state": "none"}
    doc["age_s"] = max(0, int(now() - doc.get("at", 0)))
    return doc


STOCK_FLOOR = 50


def stock_state(n, floor):
    """red at 0 (the owner has nothing to verify and the tagger idles), low under the floor, ok otherwise."""
    if n is None:
        return "unmeasured"
    return "empty" if n == 0 else "low" if n < floor else "ok"


async def review_stock(db):
    """What the owner can verify right now (owner 12-06 「何で検証して欲しい画像が無いんだ。そこが生成されないとtaggerが暇なままに
    なるのは道理だろ」): open age questions and open tag-review items, each against its floor in tagger_config."""
    import json as _json
    floors = dict((await db.execute(text(
        "SELECT key, value FROM tagger_config WHERE key IN ('age_open_floor', 'review_open_floor')"))).all())
    age = (await db.execute(text("""SELECT count(*) FROM age_question q WHERE q.withdrawn_at IS NULL
        AND NOT EXISTS (SELECT 1 FROM age_answer a WHERE a.question_id = q.id)"""))).scalar()
    review = None
    try:
        from api.services.dashboard_review_catalog import population_sql
        from api.tagger_core import review_kind_marks
        review = (await db.execute(text(
            f"SELECT coalesce(sum(total - answered), 0) FROM ({await population_sql(db)}) c WHERE answered < total"),
            {"blocked": [], "marks": _json.dumps(review_kind_marks.load())})).scalar()
    except Exception:  # noqa: BLE001 - the review registry is optional (the tagging capability may be off)
        review = None
    out = {}
    if (await db.execute(text("SELECT to_regclass('public.tagger_review_need') IS NOT NULL"))).scalar():
        # owner 12-06 「知らないタグを判定できない」: a tag waiting for answers but without a description is not asked
        out["no_description"] = list((await db.execute(text(
            "SELECT tag FROM tagger_review_need WHERE NOT described ORDER BY tag"))).scalars().all())
    try:
        from api.services import dashboard_stats
        drift, at = await dashboard_stats.read(db, "review_progress_drift")
        if isinstance(drift, dict):
            # #488: the kept review counts against the daily recount — any difference is red
            out["progress_drift"] = {"sets": int(drift.get("sets") or 0), "checked_at": at.isoformat() if at else None}
    except Exception:  # noqa: BLE001
        pass
    for key, n, floor_key in (("age", age, "age_open_floor"), ("review", review, "review_open_floor")):
        floor = int(floors.get(floor_key) or STOCK_FLOOR)
        out[key] = {"open": None if n is None else int(n), "floor": floor, "state": stock_state(n, floor)}
    return out


async def snapshot(db, *, timeout_ms=3000):
    """Bounded: each statement here may take at most ``timeout_ms``; the caller's
    statement_timeout is restored afterwards (SET LOCAL would otherwise outlive
    a released savepoint and constrain the rest of the dashboard)."""
    previous = (await db.execute(text("SELECT current_setting('statement_timeout')"))).scalar_one()
    await db.execute(text("SELECT set_config('statement_timeout', :v, true)"), {"v": f"{int(timeout_ms)}ms"})
    try:
        return {"last_publication": await last_publication(db),
                "published_heads": await published_head_health(db),
                "pending": await pending_candidates(db),
                "recent_stops": await recent_stops(db),
                "repeated_failures": await repeated_learning_failures(db),
                "checkout_lag": checkout_lag(),
                "gpu_state": gpu_state(),
                "replica_propagation": replica_propagation(),
                "api_serving": api_serving(),
                "extension_trees": extension_trees(),
                "http_errors": http_errors(),
                "learning_progress": learning_progress(),
                "ingest": await ingest_health(db),
                **{key: reader() for key, _label, reader, _renderer in site_rules.state_guards()},
                "review_stock": await _review_stock_or_none(db),
                "learning_alarms": await _learning_alarms_or_none(db)}
    finally:
        try:
            await db.execute(text("SELECT set_config('statement_timeout', :v, true)"), {"v": previous})
        except Exception:  # noqa: BLE001 - aborted transaction; the savepoint rollback restores it
            pass


# The lead 12-07: a worker turned every measurement away for two days ('less than … bytes free') and nothing showed —
# the queue went round and round. Two red checks; the numbers are tagger_config's (the owner's seed), these until then.
LEARNING_ALARM_KEYS = {"learning_refusal_streak": 5, "learning_measuring_max_hours": 6}

REFUSAL_STREAKS = """
WITH open AS (SELECT x.event_id, x.tag_id FROM tagger_learning_execution x
              WHERE x.state NOT IN ('registered', 'refused', 'settled')),
ev AS (SELECT e.event_id, e.detail, row_number() OVER (PARTITION BY e.event_id ORDER BY e.revision DESC) AS rn
       FROM tagger_learning_execution_event e JOIN open o USING (event_id)
       WHERE e.reason = 'progress' AND e.detail IS NOT NULL)
SELECT n.name AS tag, ev.event_id, min(ev.detail->>'kind') AS kind, count(*) AS n
FROM ev JOIN open o USING (event_id) JOIN tag_name n ON n.tag_id = o.tag_id AND n.ord = 0
WHERE ev.rn <= :streak
GROUP BY n.name, ev.event_id
HAVING count(*) >= :streak AND bool_and(ev.detail->>'phase' = 'refused')
   AND count(DISTINCT ev.detail->>'kind') = 1
ORDER BY n.name"""

MEASURING_TOO_LONG = """
SELECT n.name AS tag, x.event_id,
       round(extract(epoch FROM now() - (SELECT max(e.occurred_at) FROM tagger_learning_execution_event e
                                         WHERE e.event_id = x.event_id AND e.reason = 'started')) / 3600, 1) AS hours
FROM tagger_learning_execution x JOIN tag_name n ON n.tag_id = x.tag_id AND n.ord = 0
WHERE x.state = 'measuring'
  AND (SELECT max(e.occurred_at) FROM tagger_learning_execution_event e
       WHERE e.event_id = x.event_id AND e.reason = 'started') < now() - make_interval(hours => :hours)
ORDER BY hours DESC"""


async def learning_alarms(db):
    """Two red checks on the tagger's learning: a job the worker turned away for the same reason `learning_refusal_streak`
    times in a row, and a row 'measuring' for more than `learning_measuring_max_hours`. Kura keeps the data; Review's
    watch reads this (watch-checks.json) and sends the one line (the lead 12-07, #180)."""
    cfg = dict((await db.execute(text("SELECT key, value FROM tagger_config WHERE key = ANY(:k)"),
                                 {"k": list(LEARNING_ALARM_KEYS)})).all())
    streak = int(cfg.get("learning_refusal_streak") or LEARNING_ALARM_KEYS["learning_refusal_streak"])
    hours = float(cfg.get("learning_measuring_max_hours") or LEARNING_ALARM_KEYS["learning_measuring_max_hours"])
    refused = [dict(r) for r in (await db.execute(text(REFUSAL_STREAKS), {"streak": streak})).mappings().all()]
    stuck = [dict(r) for r in (await db.execute(text(MEASURING_TOO_LONG), {"hours": hours})).mappings().all()]
    return {"state": "red" if refused or stuck else "ok", "refusal_streak": streak, "measuring_max_hours": hours,
            "refused": refused, "measuring_too_long": stuck}


async def _learning_alarms_or_none(db):
    try:
        async with db.begin_nested():
            return await learning_alarms(db)
    except Exception:  # noqa: BLE001 - a failing check must not take the panel down
        return None


async def _review_stock_or_none(db):
    try:
        async with db.begin_nested():
            return await review_stock(db)
    except Exception:  # noqa: BLE001 - a slow or failing count must not take the panel down
        return None


def render_learning_alarms(alarms, e):
    if not alarms:
        return ""
    rows = "".join(
        f"<tr><td>{e(r['tag'])}<td class=perf-bad>{e(r['kind'])} で {e(r['n'])} 回続けて断られた (event {e(r['event_id'])})</tr>"
        for r in alarms["refused"])
    rows += "".join(
        f"<tr><td>{e(r['tag'])}<td class=perf-bad>measuring のまま {e(r['hours'])} 時間 (event {e(r['event_id'])})</tr>"
        for r in alarms["measuring_too_long"])
    if not rows:
        rows = "<tr><td colspan=2 class=perf-ok>学習の測定に止まりは無い</tr>"
    return f"<h3>学習の測定</h3><table>{rows}</table>"


def render_review_stock(stock, e):
    if not stock:
        return ""
    names = {"age": "年齢の問い", "review": "タグの判定"}
    cls = {"empty": "perf-bad", "low": "perf-warn", "ok": "perf-ok", "unmeasured": "mut"}
    text_ = {"empty": "在庫 0 — owner が検証できる物が無い (tagger が暇になる)", "low": "下限を割っている",
             "ok": "足りている", "unmeasured": "測れない"}
    cells = "".join(
        f"<tr><td>{e(names[k])}<td class={cls[v['state']]}>{e(v['open'] if v['open'] is not None else '-')} / 下限 "
        f"{e(v['floor'])}<td class={cls[v['state']]}>{e(text_[v['state']])}</tr>"
        for k, v in stock.items() if k in names)
    drift = stock.get("progress_drift")
    if drift:
        bad = drift["sets"] > 0
        cells += (f"<tr><td>数の照合 (毎日)<td class={'perf-bad' if bad else 'perf-ok'}>{e(drift['sets'])} set"
                  f"<td class={'perf-bad' if bad else 'perf-ok'}>"
                  f"{'記録した数と数え直しが食い違う' if bad else '記録した数と数え直しが一致'} ({e(drift['checked_at'] or '-')})</tr>")
    blocked = stock.get("no_description") or []
    if blocked:
        cells += (f"<tr><td>説明の無いタグ<td class=perf-warn>{e(len(blocked))}<td class=perf-warn>"
                  f"blocked: no_description — 判定に出せない: {e(', '.join(blocked))}</tr>")
    return f"<h3>検証の在庫</h3><table>{cells}</table>"


def render_gpu_state(g, e):
    vlm = "agent-vlm は停止中" if g.get("paused") else "agent-vlm は稼働を許可"
    by = " / ".join(f"{k} {'?' if v is None else v}" for k, v in (g.get("sources") or {}).items())
    text, cls = {
        "ok": (f"直近 1 時間の GPU エラー 0 件 ({by}) · {vlm}", "perf-ok"),
        "errors": (f"直近 1 時間の GPU エラー {g.get('count')} 件 ({by}) · {vlm} · 最後: {g.get('last')}", "perf-warn"),
        "unknown": (f"GPU の記録に読めないものがある ({by}) · {vlm}", "perf-warn"),
        "stale": (f"GPU の状態ファイルが古い ({g.get('age_s')} 秒前、kura-gpu-state.timer を確認) · {vlm}", "perf-warn"),
        "unmeasured": ("GPU の状態を測っていません (kura-gpu-state.timer)", "perf-warn"),
    }[g["state"]]
    return f"<p>primary の GPU: <span class={cls}>{e(text)}</span></p>"


def render(report, e):
    """HTML panel for the dashboard iframe; ``e`` is the caller's escape function."""
    last = report["last_publication"]
    rows = []
    for head in report["published_heads"]:
        for worker in head["workers"]:
            if worker["reason"] is None:
                note, cls = "本番で実行を確認", "perf-ok"
            else:
                note = REASON_TEXT[worker["reason"]].format(
                    window=HEARTBEAT_WINDOW_MINUTES, expected=worker["expected_provider"],
                    provider=worker["provider"], release=worker["release_id"])
                cls = "perf-warn"
            rows.append(f"<tr><td>{e(head['tag'])}<td>{e(worker['host'])}/{e(worker['profile'])}"
                        f"<td class={cls}>{e(note)}</tr>")
    pending = "".join(
        f"<tr><td>{e(p['tag'])}<td>#{e(p['id'])}<td>{e(WAITING_TEXT.get(p['waiting_on'], p['waiting_on']))}"
        f"<td>{e(p.get('workers_passed', '-'))}/{e(p.get('workers_expected', '-'))}"
        f"<td class=mut>{e(p.get('evaluation'))}</tr>" for p in report["pending"]["candidates"])
    if report["pending"]["hidden"]:
        pending += f"<tr><td colspan=5 class=mut>ほかに {e(report['pending']['hidden'])} 件（古い順に {PENDING_LIMIT} 件まで表示）</tr>"
    stops = "".join(
        f"<tr><td>{e(s['review_class'])}<td>{e(s['reason'])}<td>{e(s['n'])}<td>{e(s['tags'])}</tr>"
        for s in report["recent_stops"])
    lag = report.get("checkout_lag") or {"state": "unmeasured", "nodes": []}
    lag_text = {"behind": "origin/main から遅れています", "catching_up": "追従中（猶予内）",
                "current": "最新", "ahead": "origin/main より先行（配備されません）",
                "unreachable": "測定できません（ノードに届かない）",
                "away": "不在（電源が切れているか持ち出し中。戻れば測ります）",
                "unknown_commit": "canonical の知らない commit で動いています",
                "serving_stale": "checkout は更新済みだが kura-api が古い commit を配っている（再起動が効いていない）"}
    lag_rows = "".join(
        f"<tr><td>{e(n['host'])}<td class={'perf-warn' if n.get('state') in LAG_PROBLEMS else 'perf-ok'}>"
        f"{e(lag_text.get(n.get('state'), n.get('state')))}"
        f"<td>{e(n.get('behind_commits', '-'))}<td>{e(round(n['lag_s'] / 60) if isinstance(n.get('lag_s'), int) else '-')}"
        f"<td class=mut>{e((n.get('head') or '')[:8])}"
        f"{e(' / API ' + ','.join(n['served'])) if n.get('served') else ''}</tr>" for n in lag["nodes"])
    lag_headline = {"current": ("全ノードの checkout が main に追従", "perf-ok"),
                    "lagging": (f"checkout が遅れているノード: {', '.join(lag.get('problems', []))}", "perf-warn"),
                    "stale": ("checkout の測定が古い（kura-checkout-lag.timer を確認）", "perf-warn"),
                    "unmeasured": ("checkout の遅れを測定していません（kura-checkout-lag.timer）", "perf-warn")}[lag["state"]]
    ig = report.get("ingest")
    ig_html = ""
    if ig:
        hours = lambda s_: "-" if s_ is None else f"{s_ / 3600:.1f} 時間"
        ig_text = {"stalled": (f"取り込みが止まっています: 最後の画像から {hours(ig['last_post_age_s'])}、待っている取得 {ig['backlog']} 件（最古 {hours(ig['oldest_pending_age_s'])}）", "perf-warn"),
                   "flowing": (f"直近 1 時間に {ig['posts_last_hour']} 枚取り込み、待っている取得 {ig['backlog']} 件（最古 {hours(ig['oldest_pending_age_s'])}）", "perf-ok"),
                   "idle": (f"取り込み待ちなし（最後の画像から {hours(ig['last_post_age_s'])}）", "perf-ok")}[ig["state"]]
        ig_html = f"<p>画像の取り込み: <span class={ig_text[1]}>{e(ig_text[0])}</span></p>"
    for _key, _label, _reader, renderer in site_rules.state_guards():
        if renderer is not None:
            ig_html += renderer(report.get(_key), e)
    failing = report.get("repeated_failures") or []
    failing_rows = "".join(
        f"<tr><td>{e(f['tag'])}<td>#{e(f['event_id'])}<td class=perf-warn>{e(f['failure_count'])} 回"
        f"<td>{e(f['reason'])}<td class=mut>{e(f['retry_after'] or '-')}</tr>" for f in failing)
    lp = report.get("learning_progress")
    learning_line = ""
    if lp and lp.get("state") in ("waiting_resources", "stopped"):
        learning_line = (f"<p>学習の進行: <span class=perf-warn>{e(lp['tag'])} (event {e(lp['event'])}) — "
                         f"{e(lp['label'])}{e(': ' + lp['reason'] if lp.get('reason') else '')}</span></p>")
    rp = report.get("replica_propagation") or {"state": "none"}
    span = f"{rp.get('pre')} → {rp.get('post')}"
    rp_text, rp_cls = {
        "none": ("migration 後の伝播記録はまだありません", "mut"),
        "stamped": (f"{span}: replica の台帳を自動で進めました (DDL なし)", "perf-ok"),
        "no_replica": (f"{span}: replica が宣言されていません (nodes.json canonical.read_replicas)", "perf-warn"),
        "needs_manual": (f"{span}: 要手動伝播 — revision {', '.join(rp.get('manual_revisions') or [])} は replica に DDL が要ります。"
                         f"手順: {rp.get('runbook')} (replica に DDL → 台帳)", "perf-warn"),
        "attention": (f"{span}: 台帳を進められませんでした — "
                      + "; ".join(f"{r['host']}: {r['state']} {r.get('detail', '')}" for r in rp.get("replicas", []))
                      + f" (手順: {rp.get('runbook')})", "perf-warn"),
        "failed": (f"{span}: 伝播の処理が失敗しました — {rp.get('detail')} (手順: {rp.get('runbook')})", "perf-warn"),
    }.get(rp.get("state"), (f"{span}: {rp.get('state')}", "perf-warn"))
    sv = report.get("api_serving") or {"state": "none"}
    sv_text, sv_cls = {
        "none": ("kura-api の反映記録はまだありません", "mut"),
        "ok": (f"kura-api は HEAD を配信中 ({sv.get('detail')})", "perf-ok"),
        "awaiting_replica_ddl": (f"migration 待ち (replica DDL 未済) — {sv.get('detail')}", "perf-warn"),
        "failed": (f"kura-api の反映に失敗 (自動では戻しません) — {sv.get('detail')}", "perf-warn"),
        "mixed": (f"kura-api が新旧の worker 混在のまま — {sv.get('detail')} (systemctl --user restart kura-api で揃える; migration の有無を先に確認)", "perf-warn"),
    }.get(sv.get("state"), (f"kura-api: {sv.get('state')} {sv.get('detail')}", "perf-warn"))
    et = report.get("extension_trees") or {"state": "unmeasured", "rows": []}
    et_text, et_cls = {
        "unmeasured": ("まだ測っていません (checkout-pull の次の tick)", "mut"),
        "ok": ("pin どおり", "perf-ok"),
        "red": ("pin と違う木: " + "; ".join(
            f"{r.get('name')} {r.get('state')} ({str(r.get('observed'))[:8]} / pin {str(r.get('declared'))[:8]}, "
            f"{r.get('last_move')})" for r in et["rows"]) + " — 自動では戻しません、動かした人が戻す", "perf-warn"),
    }.get(et.get("state"), (str(et.get("state")), "perf-warn"))
    he = report.get("http_errors") or {"state": "unmeasured"}
    he_where = "、".join(f"{p} ×{n}" for p, n in (he.get("api_paths") or []) + (he.get("proxy_paths") or []))
    he_when = "、".join(f"{t} ×{n}" for t, n in he.get("busiest_minutes") or [])
    he_text, he_cls = {
        "clean": ("直近 1 時間のエラー応答 0 件", "perf-ok"),
        "incident": (f"インシデント: 直近 1 時間にエラー応答 {he.get('total')} 件 (API 5xx {he.get('api_5xx')}、"
                     f"web proxy の API 不通 {he.get('proxy_upstream_failures')}、機械用 worker 不在で API が代行 "
                     f"{he.get('machine_workers_down') or 0}) — {he_where} — 多い時刻: {he_when}", "perf-warn"),
        "stale": ("エラー応答の測定が古い (kura-http-errors.timer を確認)", "perf-warn"),
        "unmeasured": ("エラー応答を測定していません (kura-http-errors.timer)", "perf-warn"),
    }.get(he.get("state"), (str(he.get("state")), "perf-warn"))
    if rp.get("applied_ahead"):
        rp_text = f"{span}: replica の DDL と台帳は先に済んでいました (revision {', '.join(rp.get('manual_revisions') or [])})"
    unhealthy = sum(1 for head in report["published_heads"] if not head["complete"])
    headline = ("すべての公開 head が全ワーカーで実行を確認済み" if not unhealthy
                else f"{unhealthy} 個の公開 head で、実行を確認できていないワーカーがあります")
    return f"""<div class=panel data-tagger-category=overview><h1>ライフサイクルの健康状態</h1>
<p>最後の自動公開: <b>{e(last['at'] or 'なし')}</b>（直近 30 日の公開 {e(last['last_30d'])} 件） · <span class={'perf-ok' if not unhealthy else 'perf-warn'}>{e(headline)}</span></p>
{render_review_stock(report.get("review_stock"), e)}
{render_learning_alarms(report.get("learning_alarms"), e)}
<details open><summary>公開した head の本番実行</summary><div class=wrap><table><tr><th>tag<th>worker<th>状態</tr>{''.join(rows) or '<tr><td colspan=3 class=mut>審査を経て公開した head はまだありません</tr>'}</table></div></details>
<details open><summary>保留中の候補が待っているもの</summary><div class=wrap><table><tr><th>tag<th>登録<th>待っているもの<th>試験合格<th>最新の評価記録</tr>{pending or '<tr><td colspan=5 class=mut>保留中の候補はありません</tr>'}</table></div></details>
<p>学習: <span class={'perf-warn' if failing else 'perf-ok'}>{e(f"{len(failing)} 件の学習が {REPEATED_FAILURES} 回以上続けて失敗しています" if failing else "続けて失敗している学習はありません")}</span></p>
<details{' open' if failing else ''}><summary>続けて失敗している学習</summary><div class=wrap><table><tr><th>tag<th>event<th>失敗<th>最後の理由<th>次の再試行</tr>{failing_rows or '<tr><td colspan=5 class=mut>なし</tr>'}</table></div></details>
{learning_line}
<p>replica の台帳: <span class={rp_cls}>{e(rp_text)}</span></p>
<p>kura-api の反映: <span class={sv_cls}>{e(sv_text)}</span></p>
<p>拡張の pin の木: <span class={et_cls}>{e(et_text)}</span></p>
<p>エラー応答: <span class={he_cls}>{e(he_text)}</span></p>
<p>ノードの配備: <span class={lag_headline[1]}>{e(lag_headline[0])}</span></p>
{render_gpu_state(report.get("gpu_state") or {"state": "unmeasured"}, e)}
{ig_html}
<details{' open' if lag["state"] != "current" else ''}><summary>ノードの checkout と origin/main</summary><div class=wrap><table><tr><th>node<th>状態<th>遅れ commit<th>遅れ (分)<th>HEAD</tr>{lag_rows or '<tr><td colspan=5 class=mut>測定がありません</tr>'}</table></div></details>
<details><summary>直近 7 日に止まった候補の理由</summary><div class=wrap><table><tr><th>分類<th>理由<th>件数<th>タグ数</tr>{stops or '<tr><td colspan=4 class=mut>なし</tr>'}</table></div></details>
</div>"""
