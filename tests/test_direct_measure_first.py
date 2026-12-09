"""the lead 12-06 (#462): the owner's priority tags go to the front of the learning queue, recorded with who and why; a
rejection on a retired gate alone (deploy_precision) is no reason to wait for new labels."""
from __future__ import annotations

import json

from api.tagger_core.learning_priority import read_priority
from tagger import reconciler as r


def test_priority_entries_carry_who_and_why(tmp_path):
    p = tmp_path / "priority.json"
    p.write_text(json.dumps(["smegma", {"tag": "anal", "by": "the lead", "why": "direct measurement", "since": "2026-12-06"},
                             {"by": "nobody"}, 3]))
    assert read_priority(p) == ["smegma", "anal"]


def test_a_rejection_on_deploy_precision_alone_was_by_a_retired_gate():
    only = {"serving_qualification": {"quality_floor": {"passed": False, "reasons": ["deploy_precision"]}}}
    more = {"serving_qualification": {"quality_floor": {"passed": False, "reasons": ["precision", "deploy_precision"]}}}
    passed = {"serving_qualification": {"quality_floor": {"passed": True, "reasons": []}}}
    assert r.rejected_by_retired_gate(only)
    assert not r.rejected_by_retired_gate(more) and not r.rejected_by_retired_gate(passed)
    assert not r.rejected_by_retired_gate(None)


def test_a_recall_only_rejection_under_the_retired_operating_point_is_measured_again_once():
    """The lead 12-07 (#62): mosaic_censoring's recall 0.64 came from the threshold the retired rule chose; a
    registration recording its rule (from the next measurement on) is read against that rule — so this happens once."""
    old = {"serving_qualification": {"quality_floor": {"passed": False, "reasons": ["recall"]}}}
    new = {**old, "operating_rule": "max-recall-at-oof-precision>=min_precision"}
    both = {"serving_qualification": {"quality_floor": {"passed": False, "reasons": ["precision", "recall"]}}}
    assert r.rejected_by_retired_gate(old)
    assert not r.rejected_by_retired_gate(new) and not r.rejected_by_retired_gate(both)
    assert r._hold_class_from_registration("floor_rejected", old, {}) is None
    assert r._hold_class_from_registration("floor_rejected", new, {}) == "insufficient_gt"
