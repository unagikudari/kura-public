"""Estimate a candidate's production precision before the owner is asked to judge it.

2026-12-02: dildo_riding, anal_object_insertion and object_insertion passed the held-out floor (P .93/.96/.89) and the
owner then judged 180 images to find production precision .08/.02/.00. The held-out was not wrong — it measures the
model at the held-out's own mix: ~40% positives, and negatives that were 81–89% sex_toy/solo images (the reviewed
mistakes), while the catalog is 0.4–1.3% positive and half penis-sex. The model fired on 5–29% of a uniform catalog
frame where only 16/26/51 posts carry the tag.

The frame the candidate review samples from is already scored, so the same numbers predict the answer for free:
posts in the frame that carry the tag now, over the posts the candidate predicts present. When the candidate predicts
the tag on many times more posts than carry it, the owner's sample can only come back mostly wrong. Over 54 earlier
registrations every validated one sat at ≥0.99 and the failures mostly far below (see CHANGELOG 1.427.0).

The bound assumes current tags are roughly complete: an under-tagged tag reads low. That costs a re-measurement, not a
wrong deploy — the gate only withholds the owner's review set; it never validates anything.

The floor is the registration's own precision floor, config `min_precision` (owner 2026-12-02 「0.85でいい」): an
estimate below what the owner's sample must reach is not worth the owner's time. No separate constant.
"""
from __future__ import annotations

from sqlalchemy import text

KEY = "min_precision"
REASON = "production_precision_estimate_below_floor"


def estimate(scores, threshold: float, tagged: set[int]) -> dict | None:
    """`scores` is the frozen frame's [(post_id, score)] pairs; `tagged` the posts that carry the tag now."""
    ids = [int(pid) for pid, _ in scores]
    predicted = sum(1 for _, score in scores if score >= threshold)
    if not ids or not predicted:
        return None
    in_frame = len(tagged.intersection(ids))
    return {"schema": "production-precision-estimate/1", "frame_n": len(ids), "predicted_positive": predicted,
            "tagged_in_frame": in_frame, "estimate": in_frame / predicted}


def frame_of(metrics: dict | None):
    review = (metrics or {}).get("production_review")
    frame = review.get("frame") if isinstance(review, dict) else None
    if not isinstance(frame, dict) or not isinstance(frame.get("scores"), list):
        return None, None
    return frame["scores"], frame.get("threshold", (metrics or {}).get("threshold"))


async def estimate_for(db, tag_id: int, metrics: dict | None) -> dict | None:
    scores, threshold = frame_of(metrics)
    if scores is None or threshold is None:
        return None
    ids = [int(pid) for pid, _ in scores]
    tagged = set((await db.execute(text(
        "SELECT post_id FROM post_tag WHERE tag_id = :tag AND post_id = ANY(:ids)"
    ), {"tag": tag_id, "ids": ids})).scalars().all())
    return estimate(scores, float(threshold), tagged)


def below_floor(found: dict | None, config) -> bool:
    floor = float((config or {}).get(KEY) or 0)
    return found is not None and floor > 0 and found["estimate"] < floor
