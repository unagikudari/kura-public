"""The owner 12-06 (ruling tagger_promotion_precision=direct): the extrapolated deploy precision no longer rejects a
candidate at qualification; the held-out floor still does, and the owner's judgement of the images the candidate fires
on in a random catalog frame (the production review) decides promotion."""
from __future__ import annotations

import pytest


def _floor_snapshot():
    return {"min_precision": 0.85, "min_recall": 0.7, "min_val_pos_support": 20, "min_pred_pos_support": 20}


def test_a_candidate_that_passes_the_held_out_floor_goes_on_to_the_direct_measurement():
    q = pytest.importorskip("tagger.dedicated_qualification")
    # face_in_ass 12-06: held-out P .962 R .776, operating point P_deploy .014 (met False)
    metrics = {"tp": 76, "fp": 3, "fn": 22, "tn": 19, "precision": 76 / 79, "recall": 76 / 98}
    floor = q.qualification_floor(metrics, _floor_snapshot(), {"met": False, "p_deploy": 0.014})
    assert floor["passed"] is True and "deploy_precision" not in floor["reasons"]


def test_the_held_out_floor_still_rejects():
    q = pytest.importorskip("tagger.dedicated_qualification")
    # vaginal_object_insertion 12-06: recall .696 and 17 predicted positives
    metrics = {"tp": 16, "fp": 1, "fn": 7, "tn": 42, "precision": 16 / 17, "recall": 16 / 23}
    floor = q.qualification_floor(metrics, _floor_snapshot(), {"met": False})
    assert floor["passed"] is False and "deploy_precision" not in floor["reasons"]
