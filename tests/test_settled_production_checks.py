"""2026-11-29: a production check measured below the floor settles its registration, and the answers of a settled
check become human labels for the next candidate (never while the model they measure is undecided)."""
import asyncio

from api.tagger_core import registration_review as rr
from api.tagger_core import settled_evaluation_labels as sel


def test_a_check_below_the_floor_rejects_the_registration(monkeypatch):
    async def evidence(db, row, config):
        return "production_evaluation_floor_not_met"
    monkeypatch.setattr(rr, "decide", lambda *a, **k: rr.Decision(False, "awaiting_production_precision_and_fleet_qualification", "owner_decision"))
    import api.tagger_core.canonical_evaluation as ce
    monkeypatch.setattr(ce, "review_evidence_state", evidence)
    row = {"gt": {}, "metrics": {"production_review": {"frame": {}}}, "tag": "goblin", "artifact_sha256": "b" * 64}
    d = asyncio.run(rr.review_current_registration(None, row, {}))
    assert (d.ok, d.reason, d.bucket) == (False, "production_evaluation_floor_not_met", "rejected")
    assert rr.BUCKET_TO_REVIEW_CLASS[d.bucket] == "floor_rejected"


def test_only_settled_checks_are_adopted_and_newer_pins_win():
    sql = sel.ADOPTABLE
    assert "r.status <> 'pending'" in sql                       # never while the measured model is undecided
    assert "q.purpose = 'candidate_evaluation'" in sql
    assert "pin.state = a.decision OR pin.pinned_at > a.received_at" in sql
    assert "a.decision IN ('present', 'absent')" in sql          # uncertain is never a label
