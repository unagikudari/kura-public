"""The production check compares a candidate with the current tagger on the same catalogue frame.

Owner 2026-11-28: 「そもそも間違った対象にタグがつくほうが問題なので」「なぜリジェクトされるのか理解できない。しきい値に問題がある」.
An absolute precision floor (0.85) cannot be met by any head on a rare tag: no_humans 1797 had ~5 true images in a
3,972-image frame (prevalence 0.13 %), so 0.85 would need a false-positive rate of 0.02 %. The check rejected
candidates without asking whether they are better than what Kura ships now.

The frame splits into A (both tag), B (candidate only), C (current tagger only), D (neither). The production check's
predicted_present sample is a uniform sample of A∪B, so it already estimates A and B. One more uniform sample of C
(30 images) estimates the current tagger's own part. Then on the same frame:

    candidate     = A + B          current tagger = A + C

The candidate passes when it puts no more wrong tags and keeps at least as many right ones, better on one
(the held-out gate's `beats_incumbent`, 1.360.62). The current tagger "tags" a post when a machine ever added the
tag there (the held-out gate's definition). When the current tagger tags nothing in the frame, the absolute floor
stays the only test.

Estimates are point estimates weighted by stratum size, descriptive like the rest of the production check: they
are not confidence bounds or a future-traffic guarantee.
"""
from __future__ import annotations

from random import Random

from sqlalchemy import text

from .learning_artifacts import digest
from .stratified_evaluation import require

SCHEMA = "tagger-incumbent-comparison-frame/1"
INCUMBENT_SAMPLE = 30
MIN_DECIDED = 20


async def incumbent_tagged(db, tag, post_ids) -> list[int]:
    rows = (await db.execute(text("""
        SELECT DISTINCT a.post_id FROM post_tag_audit a
        WHERE a.post_id = ANY(:ids) AND a.actor_type <> 'human' AND :tag = ANY(a.added_tags)
    """), {"tag": tag, "ids": list(post_ids)})).scalars().all()
    return sorted(int(i) for i in rows)


def predicted(frame) -> set[int]:
    return {int(i) for i, v in frame["scores"] if v >= frame["threshold"]}


def freeze_comparison(frame, incumbent, *, seed, size=INCUMBENT_SAMPLE):
    """Fix the current tagger's frame members and a uniform sample of C before any answer."""
    population = {int(i) for i, _ in frame["scores"]}
    inc = sorted(set(incumbent) & population)
    only = sorted(set(inc) - predicted(frame))
    return {
        "schema": SCHEMA,
        "frame_sha256": digest(frame),
        "model_sha256": frame["model_sha256"],
        "incumbent": inc,
        "incumbent_only_sample": sorted(Random(seed).sample(only, min(len(only), size))),
    }


def comparison_review_document(*, tag, comparison, display_hashes, provenance):
    ids = comparison["incumbent_only_sample"]
    require(ids, "comparison_sample_empty")
    require(all(i in display_hashes for i in ids), "evaluation_display_hash_missing")
    return {
        "schema": "human-review-set/3",
        "tag": tag,
        "purpose": "candidate_evaluation",
        "frame_sha256": digest(comparison),
        "model_sha256": comparison["model_sha256"],
        "post_ids": ids,
        "media_sha256": {str(i): display_hashes[i] for i in ids},
        "source_provenance": dict(provenance),
    }


def _decided(ids, judgments):
    return [i for i in ids if judgments.get(i) in ("present", "absent")]


def compare(frame, comparison, judgments):
    """Estimated right/wrong tags of both on the frame, or None while answers are too few."""
    require(comparison["frame_sha256"] == digest(frame), "comparison_frame_mismatch")
    fired = predicted(frame)
    inc = set(comparison["incumbent"])
    sample_p = _decided(frame["sample"]["predicted_present"], judgments)
    only = inc - fired
    sample_c = _decided(comparison["incumbent_only_sample"], judgments)
    if fired and not sample_p:
        return None
    if only and len(sample_c) < min(len(comparison["incumbent_only_sample"]), MIN_DECIDED):
        return None
    w_p = len(fired) / len(sample_p) if sample_p else 0.0
    w_c = len(only) / len(sample_c) if sample_c else 0.0

    def part(ids, weight, keep):
        tp = weight * sum(1 for i in ids if keep(i) and judgments[i] == "present")
        fp = weight * sum(1 for i in ids if keep(i) and judgments[i] == "absent")
        return tp, fp

    tp_a, fp_a = part(sample_p, w_p, lambda i: i in inc)
    tp_b, fp_b = part(sample_p, w_p, lambda i: i not in inc)
    tp_c, fp_c = part(sample_c, w_c, lambda i: True)
    return {
        "candidate": {"tp": tp_a + tp_b, "fp": fp_a + fp_b, "tagged": len(fired)},
        "incumbent": {"tp": tp_a + tp_c, "fp": fp_a + fp_c, "tagged": len(inc)},
        "judged": {"candidate_sample": len(sample_p), "incumbent_only_sample": len(sample_c)},
    }


def beats(result, min_fp_reduction=0.0) -> bool:
    """No more wrong tags (fewer by `min_incumbent_fp_reduction` of them), no fewer right ones, better on one."""
    if result is None or result["incumbent"]["tagged"] == 0:
        return False
    c, i = result["candidate"], result["incumbent"]
    eps = 1e-9
    return (0 <= min_fp_reduction <= 1
            and c["fp"] <= (1 - min_fp_reduction) * i["fp"] + eps
            and c["tp"] + eps >= i["tp"]
            and (c["fp"] < i["fp"] - eps or c["tp"] > i["tp"] + eps))
