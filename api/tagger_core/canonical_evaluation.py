"""Evaluate a frozen scored frame against canonical checker answers."""

import hashlib
import json
import math
import os
from pathlib import Path
from random import Random

from .learning_artifacts import digest, read_verified, write_once

from .human_evaluation_action import assess
from .stratified_evaluation import require


# The owner's production check (2026-11-28, owner 「それでいい」): what matters most is how many wrong tags a new
# version ships, so the sample is mostly the images it tags. 50 tagged + 10 untagged instead of 250 + 250 —
# missed tags are measured on the held-out already. Estimates stay stratified (stratified_evaluation weights).
PRODUCTION_SAMPLE = {"predicted_present": 50, "predicted_absent": 10}


def decided_subsample(sample, judgments, sizes=None):
    """owner 2026-11-28 「300や500件を確認するのはとても疲れる。10%でいい」: a production check frozen before the
    60-image sample (250 + 250) is decided on its answered images once every stratum has at least
    PRODUCTION_SAMPLE[stratum] decisive answers (or all of a smaller stratum). The frame was a uniform sample, so
    its answered part stands as the sample; unanswered images are left out instead of counted as unknown.
    Returns the reduced sample, or None while answers are still too few."""
    sizes = sizes or PRODUCTION_SAMPLE
    decided = {i for i, v in judgments.items() if v in ("present", "absent")}
    reduced = {}
    for name, ids in sample.items():
        have = sorted(i for i in ids if i in decided)
        if len(have) < min(len(ids), sizes.get(name, len(ids))):
            return None
        reduced[name] = have
    return reduced


def freeze_scored_frame(model_sha256, scores, *, threshold, per_stratum, seed):
    """Select reproducible uniform samples from both prediction strata (per_stratum: one size, or one per stratum)."""
    require(isinstance(model_sha256, str) and len(model_sha256) == 64
            and all(c in "0123456789abcdef" for c in model_sha256),
            "frame_model_invalid")
    require(type(threshold) in (int, float) and 0 < threshold < 1,
            "threshold_invalid")
    sizes = per_stratum if isinstance(per_stratum, dict) else {
        "predicted_present": per_stratum, "predicted_absent": per_stratum}
    require(set(sizes) == {"predicted_present", "predicted_absent"}
            and all(type(n) is int and 1 <= n <= 250 for n in sizes.values()),
            "review_sample_budget_invalid")
    require(isinstance(scores, dict) and scores
            and all(type(i) is int and i > 0 and type(v) in (int, float)
                    and math.isfinite(v) and 0 <= v <= 1
                    for i, v in scores.items()), "scores_invalid")
    ordered = sorted(scores.items())
    rng = Random(seed)
    sample = {}
    for name, positive in (("predicted_present", True), ("predicted_absent", False)):
        members = [i for i, score in ordered if (score >= threshold) == positive]
        sample[name] = sorted(rng.sample(members, min(len(members), sizes[name])))
    return {
        "schema": "tagger-scored-review-frame/1",
        "model_sha256": model_sha256,
        "threshold": threshold,
        "scores": [list(item) for item in ordered],
        "sample": sample,
    }


def candidate_review_document(*, tag, frame, display_hashes,
                                   snapshot_sha256, measurement_sha256):
    """Register the exact selected population and its frozen display hashes."""
    post_ids = sorted(i for ids in frame["sample"].values() for i in ids)
    require(all(i in display_hashes for i in post_ids), "evaluation_display_hash_missing")
    return {
        "schema": "human-review-set/3",
        "tag": tag,
        "purpose": "candidate_evaluation",
        "frame_sha256": digest(frame),
        "model_sha256": frame["model_sha256"],
        "post_ids": post_ids,
        "media_sha256": {str(i): display_hashes[i] for i in post_ids},
        "source_provenance": {
            "kind": "dedicated_candidate",
            "snapshot_sha256": snapshot_sha256,
            "measurement_sha256": measurement_sha256,
        },
    }


async def request_candidate_review(db, **inputs):
    from api.services.review_set_registry import register_candidate_set

    return await register_candidate_set(db, candidate_review_document(**inputs))


async def evaluate_queue(db, queue_sha256, frame, *, policy):
    """Return descriptive evidence bound to both the frame and answer revision.

    The scored frame carries the artifact, threshold, population scores and
    selected strata. The registry must already bind its exact digest.
    """
    from api.services.review_set_registry import evaluation_answers

    answers = await evaluation_answers(db, queue_sha256)
    if answers is None:
        return None
    require(set(frame) == {"schema", "model_sha256", "threshold", "scores", "sample"}
            and frame["schema"] == "tagger-scored-review-frame/1",
            "scored_review_frame_invalid")
    require(answers["frame_sha256"] == digest(frame)
            and answers["model_sha256"] == frame["model_sha256"],
            "scored_review_frame_binding_mismatch")
    requested = [post_id for ids in frame["sample"].values() for post_id in ids]
    judgments = {row["post_id"]: row["decision"] for row in answers["answers"]}
    require(sorted(requested) == sorted(judgments), "evaluation_membership_mismatch")
    sample = frame["sample"]
    if any(v not in ("present", "absent") for v in judgments.values()):
        sample = decided_subsample(sample, judgments) or sample
    report = assess([{"scores": dict(frame["scores"]), "sample": sample}],
                    {i: judgments[i] for ids in sample.values() for i in ids},
                    threshold=frame["threshold"], policy=policy)
    receipt = {
        "schema": "tagger-canonical-evaluation/1",
        "queue_sha256": queue_sha256,
        "answers_sha256": answers["sha256"],
        "frame_sha256": answers["frame_sha256"],
        "model_sha256": answers["model_sha256"],
        "report": report,
    }
    return {**receipt, "sha256": digest(receipt)}


POLICY_KEYS = ("min_precision", "min_recall", "min_val_pos_support", "min_pred_pos_support")


async def _review_evidence(db, row, config):
    """Classify current descriptive evidence without deriving admission."""
    from sqlalchemy import text
    from api.services.review_set_registry import evaluation_answers

    try:
        request = row["metrics"]["production_review"]["request"]
        ref = digest(request)
        answers = await evaluation_answers(db, ref)
        if answers is None:
            return "production_evaluation_queue_unavailable", None, None
        if any(item["decision"] not in ("present", "absent") for item in answers["answers"]):
            frame = row["metrics"]["production_review"].get("frame") or {}
            if decided_subsample(frame.get("sample") or {},
                                 {item["post_id"]: item["decision"] for item in answers["answers"]}) is None:
                return "awaiting_production_checker_answers", None, None
        rows = (await db.execute(text("""
            SELECT receipt_sha256, document FROM tagger_candidate_evaluation
            WHERE registration_id = :id AND queue_sha256 = :queue AND answers_sha256 = :answers
            ORDER BY recorded_at DESC
        """), {"id": row["id"], "queue": ref, "answers": answers["sha256"]})).all()
        for sha, raw in rows:
            record = json.loads(raw)
            report = record["report"]
            require(digest(record) == sha and record["registration_id"] == row["id"]
                    and record["queue_sha256"] == ref
                    and record["answers_sha256"] == answers["sha256"]
                    and record["frame_sha256"] == request["frame_sha256"]
                    and record["model_sha256"] == row["artifact_sha256"]
                    and report["threshold"] == row["metrics"]["threshold"],
                    "production_evaluation_binding_invalid")
            if report["policy"] != {key: config[key] for key in POLICY_KEYS}:
                continue
            state = {
                "measured_floor_not_met": "production_evaluation_floor_not_met",
                "insufficient_observed_support": "production_evaluation_insufficient_support",
                "point_floors_met_review_required": "awaiting_production_scope_and_fleet_qualification",
            }.get(report["state"], "production_evaluation_unresolved")
            if state in ("production_evaluation_floor_not_met", "production_evaluation_insufficient_support"):
                # owner 2026-11-28/29: a tag on the wrong image is the problem — a candidate that puts fewer wrong
                # tags than the current tagger on the same frame, without losing right ones, is not held to the
                # absolute floor (incumbent_comparison).
                frame = row["metrics"]["production_review"].get("frame")
                if frame is not None:
                    compared, comparison = await _incumbent_state(db, row, frame, answers)
                    if compared is not None:
                        state = compared
                        report = dict(report, incumbent_comparison=comparison)
            return state, report, answers["sha256"]
        return "awaiting_current_production_evaluation", None, None
    except (ValueError, KeyError, TypeError):
        return "production_evaluation_binding_invalid", None, None


async def publication_evaluation_summary(db, row, config):
    """Project the current, verified checker evidence for the review page."""
    state, report, review_answers_sha256 = await _review_evidence(db, row, config)
    summary = {"state": state}
    if report is not None:
        summary.update(
            estimates=(report.get("measurement") or {}).get("weighted_estimate"),
            responses=report["responses"],
            checks=report["point_floor_checks"],
            incumbent_comparison=report.get("incumbent_comparison"),
            answers_sha256=review_answers_sha256,
        )
    return summary


async def review_evidence_state(db, row, config):
    state, _, _ = await _review_evidence(db, row, config)
    return state


async def require_publication_review(db, row, config, *, answers_sha256):
    """Lock the complete current answers and require matching evaluation evidence.

    The caller owns the transaction and must separately enforce fleet and
    publication policy before changing the active head.
    """
    from api.services.review_set_registry import require_current_evaluation_answers

    metrics = row["metrics"]
    review = metrics["production_review"]
    request = review["request"]
    require(review.get("scope") == "catalog_sample_outside_frozen_gt_groups",
            "publication_review_scope_ineligible")
    require(request.get("purpose") == "candidate_evaluation", "publication_review_purpose_invalid")
    require(request["model_sha256"] == row["artifact_sha256"]
            and request["frame_sha256"] == review["frame_sha256"]
            and request["source_provenance"]["snapshot_sha256"] == metrics["snapshot_sha256"]
            and request["source_provenance"]["measurement_sha256"] == review["measurement_sha256"],
            "publication_review_candidate_mismatch")
    await require_current_evaluation_answers(db, digest(request), answers_sha256)
    state, report, review_answers_sha256 = await _review_evidence(db, row, config)
    require(state == "awaiting_production_scope_and_fleet_qualification", state)
    require(review_answers_sha256 == answers_sha256, "evaluation_answers_stale")
    estimate = report["measurement"]["weighted_estimate"]
    counts = estimate["counts"]
    negatives = counts["fp"] + counts["tn"]
    return {"measured_recall": estimate["recall"],
            "measured_fpr": counts["fp"] / negatives if negatives else None}


def _jobs_root(root=None):
    return Path(root) if root is not None else (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "kura-tagger" / "learning-jobs"
    )


def _received(row, root=None):
    key = hashlib.sha256(f'{row["tag"]}@{row["lifecycle_event_id"]}'.encode()).hexdigest()[:24]
    return _jobs_root(root) / key / "received"


COMPARISON_FILE = "incumbent-comparison.json"
COMPARISON_REQUEST_FILE = "incumbent-comparison-request.json"


async def _display_hashes(db, post_ids):
    from sqlalchemy import text

    rows = (await db.execute(text("""
        SELECT p.id, encode(CASE WHEN p.data IS NOT NULL THEN sha256(p.data) ELSE r.sha256 END, 'hex')
        FROM post p LEFT JOIN post_rendition r ON r.post_id = p.id AND r.kind = 'view'
        WHERE p.id = ANY(:ids)
    """), {"ids": list(post_ids)})).all()
    return {int(i): sha for i, sha in rows if sha}


async def ensure_incumbent_comparison(db, row, frame, *, root=None):
    """After a production check misses the absolute floor, fix the current tagger's part of the same frame and
    register its 30-image sample (incumbent_comparison)."""
    from api.services.review_set_registry import register_candidate_set
    from . import incumbent_comparison as ic

    received = _received(row, root)
    path = received / COMPARISON_FILE
    if path.exists():
        comparison = read_verified(path, ic.SCHEMA)
        comparison.pop("sha256")
    else:
        incumbent = await ic.incumbent_tagged(db, row["tag"], [i for i, _ in frame["scores"]])
        comparison = ic.freeze_comparison(frame, incumbent, seed=int(digest(frame)[:8], 16))
        write_once(path, comparison)
    if not comparison["incumbent_only_sample"]:
        return None
    request_path = received / COMPARISON_REQUEST_FILE
    if request_path.exists():
        request = read_verified(request_path, "human-review-set/3")
        request.pop("sha256")
    else:
        request = ic.comparison_review_document(
            tag=row["tag"], comparison=comparison,
            display_hashes=await _display_hashes(db, comparison["incumbent_only_sample"]),
            provenance=row["metrics"]["production_review"]["request"]["source_provenance"])
        write_once(request_path, request)
    return await register_candidate_set(db, request)


async def _incumbent_state(db, row, frame, main_answers):
    """The production check's state once the absolute floor is missed: better than the current tagger on the same
    frame → awaiting_production_scope_and_fleet_qualification; not better → floor not met; else still waiting."""
    from api.services.review_set_registry import evaluation_answers
    from . import incumbent_comparison as ic

    if row.get("lifecycle_event_id") is None:
        return None, None
    received = _received(row)
    path = received / COMPARISON_FILE
    if not path.exists():
        # refresh_registered_evaluations freezes it on the next qualification pass. Until then the candidate waits:
        # a registration measured in the learning pass is reviewed before that pass runs, and keeping the floor
        # verdict here rejected it before the comparison existed (no_humans 1816, 2026-11-29 09:13).
        return "awaiting_incumbent_comparison", None
    comparison = read_verified(path, ic.SCHEMA)
    comparison.pop("sha256")
    if not comparison["incumbent"]:
        return "production_evaluation_floor_not_met", None
    judgments = {item["post_id"]: item["decision"] for item in main_answers["answers"]}
    if comparison["incumbent_only_sample"]:
        request_path = received / COMPARISON_REQUEST_FILE
        if not request_path.exists():
            return "awaiting_incumbent_comparison", None
        request = read_verified(request_path, "human-review-set/3")
        request.pop("sha256")
        answers = await evaluation_answers(db, digest(request))
        if answers is None:
            return "awaiting_incumbent_comparison", None
        require(answers["frame_sha256"] == digest(comparison)
                and answers["model_sha256"] == row["artifact_sha256"], "comparison_binding_mismatch")
        judgments.update({item["post_id"]: item["decision"] for item in answers["answers"]})
    result = ic.compare(frame, comparison, judgments)
    if result is None:
        return "awaiting_incumbent_comparison", None
    from .config import load_config

    config = await load_config(db)
    if ic.beats(result, float(config.get("min_incumbent_fp_reduction", 0.0))):
        return "awaiting_production_scope_and_fleet_qualification", result
    return "production_evaluation_floor_not_met", result


async def refresh_registered_evaluations(db, *, root=None):
    """Recompute descriptive quality whenever canonical answers change."""
    from sqlalchemy import text

    from api.tagger_core.config import load_config

    candidates = (await db.execute(text("""
        SELECT * FROM (
            SELECT DISTINCT ON (tag_id) id, tag, lifecycle_event_id,
                   artifact_sha256, metrics, status, rejected_reason
            FROM tagger_registration_request
            ORDER BY tag_id, requested_at DESC, id DESC
        ) latest
        WHERE lifecycle_event_id IS NOT NULL AND metrics ? 'production_review'
        ORDER BY id
    """))).mappings().all()
    if not candidates:
        return {"evaluated": 0, "unavailable": []}
    config = await load_config(db)
    policy = {key: config[key] for key in POLICY_KEYS}
    evaluated = 0
    unavailable = []
    withheld = []
    for row in candidates:
        # A candidate the production pre-estimate rejected never had its review set registered (1.427.0: the owner
        # is not asked about a head that cannot reach the floor), so there is nothing to evaluate. Asking for it
        # anyway failed every learning tick from 2026-12-02 18:23 (golden_shower, food, pig: EvaluationRefused).
        if row["status"] == "rejected" and (row["rejected_reason"] or "").startswith(
                "production_precision_estimate_below_floor"):
            withheld.append(row["id"])
            continue
        received = _received(row, root)
        try:
            review = row["metrics"]["production_review"]
            request = review["request"]
            if "frame" in review:
                frame = review["frame"]
            else:
                frame = read_verified(received / "review-frame.json", "tagger-scored-review-frame/1")
                frame.pop("sha256")
            require(digest(frame) == request["frame_sha256"] == review["frame_sha256"]
                    and frame["model_sha256"] == row["artifact_sha256"],
                    "registered_frame_binding_mismatch")
            receipt = await evaluate_queue(db, digest(request), frame, policy=policy)
            require(receipt is not None, "registered_review_queue_unavailable")
            path = received / "evaluations" / (receipt["sha256"] + ".json")
            body = {k: v for k, v in receipt.items() if k != "sha256"}
            record = {**body, "registration_id": row["id"]}
            raw = json.dumps(record, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()
            await db.execute(text("""
                INSERT INTO tagger_candidate_evaluation
                    (receipt_sha256, registration_id, queue_sha256, answers_sha256, document)
                VALUES (:sha, :registration, :queue, :answers, :document)
                ON CONFLICT (receipt_sha256) DO NOTHING
            """), {"sha": digest(record), "registration": row["id"],
                   "queue": receipt["queue_sha256"], "answers": receipt["answers_sha256"],
                   "document": raw})
            write_once(path, body)
            evaluated += 1
            if receipt["report"].get("state") in ("measured_floor_not_met", "insufficient_observed_support"):
                await ensure_incumbent_comparison(db, row, frame, root=root)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            unavailable.append({"registration_id": row["id"], "reason": type(exc).__name__})
    return {"evaluated": evaluated, "unavailable": unavailable, "withheld": withheld}
