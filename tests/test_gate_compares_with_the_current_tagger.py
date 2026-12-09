"""owner 2026-11-28: 「そもそも間違った対象にタグがつくほうが問題」「しきい値に問題がある」.

The dedicated held-out is mostly images people corrected, i.e. the current tagger's mistakes, so absolute
precision there is far below the catalog's. A candidate that fails only the precision floor passes when, on the same
held-out, it removes most of the current tagger's wrong tags and keeps at least as many right ones."""
from api.tagger_core.learning_artifacts import digest
from api.tagger_core.registration_review import decide

CONFIG = {"min_precision": 0.85, "min_recall": 0.7, "min_val_pos_support": 20, "min_pred_pos_support": 20,
          "min_incumbent_fp_reduction": 0.0}
# no_humans registration 1771: P 0.78 R 0.94; current tagger on the same held-out: tp 59, fp 487
HELDOUT = {"tp": 83, "fp": 24, "tn": 468, "fn": 5, "precision": 83 / 107, "recall": 83 / 88, "auc": 0.97}


def metrics(heldout):
    body = {"schema": "dedicated-serving-qualification/1", "tag": "no_humans", "bundle_sha256": "b" * 64,
            "snapshot_sha256": "s" * 64, "threshold": 0.55, "heldout": heldout, "parity": {"passed": True}}
    return {"snapshot_sha256": "s" * 64, "threshold": 0.55,
            "serving_qualification": {**body, "sha256": digest(body)}}


def run(heldout, incumbent):
    return decide(metrics(heldout), {}, CONFIG, artifact_sha256="b" * 64, tag="no_humans", incumbent=incumbent)


def test_removing_most_wrong_tags_passes_the_precision_floor():
    d = run(HELDOUT, {"tp": 59, "fp": 487})
    assert not d.reason.startswith("serving_quality_failed"), d.reason


def test_without_the_comparison_the_floor_still_holds():
    assert run(HELDOUT, None).reason == "serving_quality_failed:precision"


def test_more_wrong_tags_than_now_is_still_rejected():
    assert run(HELDOUT, {"tp": 59, "fp": 20}).reason == "serving_quality_failed:precision"


def test_a_tag_the_current_tagger_mostly_misses_passes():
    # fellatio 1774: current wrong 11 / right 4, candidate wrong 7 / right 24
    h = {"tp": 24, "fp": 7, "tn": 129, "fn": 4, "precision": 24 / 31, "recall": 24 / 28, "auc": 0.96}
    cfg_ok = run(h, {"tp": 4, "fp": 11})
    assert not cfg_ok.reason.startswith("serving_quality_failed"), cfg_ok.reason


def test_no_better_on_either_is_rejected():
    assert run(HELDOUT, {"tp": 83, "fp": 24}).reason == "serving_quality_failed:precision"


def test_losing_right_tags_is_still_rejected():
    assert run(HELDOUT, {"tp": 84, "fp": 487}).reason == "serving_quality_failed:precision"


def test_recall_failures_are_not_excused():
    low = {**HELDOUT, "tp": 50, "fn": 38, "precision": 50 / 74, "recall": 50 / 88}
    assert "recall" in run(low, {"tp": 40, "fp": 487}).reason


def test_new_labels_do_not_void_a_model_under_the_owners_production_check(monkeypatch):
    """2026-11-28 goblin: 500 production answers were thrown away because 12 recheck answers landed meanwhile."""
    import asyncio
    from api.tagger_core import registration_review as rr

    async def labels(db, tag):
        return [(1, "positive", "human_correction")]
    monkeypatch.setattr(rr, "read_label_rows", labels)
    monkeypatch.setattr(rr, "label_identity", lambda rows: "now")

    async def go(metrics):
        row = {"gt": {"label_sha256": "then"}, "metrics": metrics, "tag": "goblin", "artifact_sha256": "b" * 64}
        return (await rr.review_current_registration(None, row, CONFIG)).reason

    assert asyncio.run(go({})) == "stale_training_labels"
    assert asyncio.run(go({"production_review": {"frame": {}}})) != "stale_training_labels"
