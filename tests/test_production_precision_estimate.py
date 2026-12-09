"""2026-12-02: three candidates passed the held-out floor (P .89–.96) and the owner judged 180 images to find production
precision .08/.02/.00. The scored frame already said so: the candidate predicted the tag on 221/850/1150 catalog posts
where 16/26/51 carry it. Below the configured floor the owner is not asked."""
import asyncio

from api.tagger_core import production_estimate as pe
from api.tagger_core import registration_review as rr
from api.tagger_core.registration_review import Decision

# dildo_riding 2026-12-02 in miniature: 16 tagged posts in the frame, 221 predicted present.
FRAME = [[i, 0.9 if i < 221 else 0.1] for i in range(4000)]
TAGGED = set(range(200, 216))


def test_estimate_is_tagged_over_predicted():
    found = pe.estimate(FRAME, 0.65, TAGGED)
    assert (found["predicted_positive"], found["tagged_in_frame"]) == (221, 16)
    assert round(found["estimate"], 3) == 0.072


def test_tagged_posts_outside_the_frame_do_not_count():
    assert pe.estimate(FRAME, 0.65, {9000, 9001})["tagged_in_frame"] == 0


def test_nothing_predicted_has_no_estimate():
    assert pe.estimate([[1, 0.1]], 0.65, {1}) is None


def test_the_floor_is_the_registration_precision_floor():
    """owner 2026-12-02 「0.85でいい」: the same min_precision the owner's sample must reach, no new constant."""
    assert pe.KEY == "min_precision"
    assert pe.below_floor({"estimate": 0.59}, {"min_precision": 0.85})  # horse_penis 2026-12-02
    assert not pe.below_floor({"estimate": 0.99}, {"min_precision": 0.85})  # greyscale/monochrome, all validated
    assert not pe.below_floor(None, {"min_precision": 0.85})
    assert not pe.below_floor({"estimate": 0.07}, {})


class _DB:
    async def execute(self, *_args, **_kwargs):
        class R:
            def scalar_one(self):
                return 7
        return R()


def _run(monkeypatch, *, answered, floor):
    monkeypatch.setattr(rr, "decide", lambda *a, **k: Decision(
        False, "awaiting_production_precision_and_fleet_qualification", "owner_decision"))

    async def is_answered(db, registration_id):
        return answered

    async def frame_estimate(db, tag_id, metrics):
        assert tag_id == 7
        return pe.estimate(FRAME, 0.65, TAGGED)

    async def evidence(db, row, config):
        return "awaiting_owner_answers"
    monkeypatch.setattr(rr, "_evaluation_answered", is_answered)
    monkeypatch.setattr(pe, "estimate_for", frame_estimate)
    import api.tagger_core.canonical_evaluation as ce
    monkeypatch.setattr(ce, "review_evidence_state", evidence)
    row = {"id": 1991, "tag": "dildo_riding", "gt": None, "artifact_sha256": "b" * 64,
           "metrics": {"production_review": {"frame": {"scores": FRAME, "threshold": 0.65}}}}
    return asyncio.run(rr.review_current_registration(_DB(), row, {pe.KEY: floor}))


def test_below_the_floor_is_rejected_before_the_owner_answers(monkeypatch):
    decision = _run(monkeypatch, answered=False, floor=0.85)
    assert (decision.reason, decision.bucket) == (pe.REASON, "rejected")


def test_a_candidate_near_the_tags_count_still_goes_to_the_owner(monkeypatch):
    assert _run(monkeypatch, answered=False, floor=0.05).reason == "awaiting_owner_answers"


def test_once_the_owner_answered_the_answers_decide(monkeypatch):
    assert _run(monkeypatch, answered=True, floor=0.85).reason == "awaiting_owner_answers"
