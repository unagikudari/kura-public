"""Owner 2026-12-02 「タグは空振りより誤検知のほうが罪が大きい」: the head's threshold is the highest recall whose
precision at catalog prevalence reaches min_precision; with none, the candidate does not stand."""
from tagger.dedicated_protocol import catalog_prevalence, deploy_threshold
from api.tagger_core.registration_review import decide


def _oof():
    # 100 positives scoring 0.5–0.99, 100 negatives scoring 0.0–0.6: max-F1 would pick near 0.5.
    sc, y = {}, {}
    for i in range(100):
        sc[i], y[i] = 0.5 + 0.49 * i / 99, 1
        sc[1000 + i], y[1000 + i] = 0.6 * i / 99, 0
    return sc, y


def test_at_catalog_prevalence_the_threshold_rises_until_precision_holds():
    sc, y = _oof()
    t, point = deploy_threshold(sc, y, pi=0.004, floor=0.85, at_prevalence=True)  # dildo_riding: 5552 of ~1.5M posts
    assert point["met"] and point["p_deploy"] >= 0.85
    assert t > 0.6  # above every negative: no false positive is affordable at 0.4% prevalence
    loose, _ = deploy_threshold(sc, y, pi=0.4, floor=0.85, at_prevalence=True)
    assert loose < t  # at the held-out's own 40% the same scores allowed a lower threshold


def test_without_a_threshold_reaching_the_floor_the_candidate_does_not_stand():
    sc = {i: 0.5 for i in range(10)} | {100 + i: 0.5 for i in range(10)}
    y = {i: 1 for i in range(10)} | {100 + i: 0 for i in range(10)}
    _, point = deploy_threshold(sc, y, pi=0.01, floor=0.85, at_prevalence=True)
    assert point["met"] is False


def test_no_tag_in_the_catalog_never_reaches_the_floor():
    sc, y = _oof()
    assert deploy_threshold(sc, y, pi=0.0, floor=0.85, at_prevalence=True)[1]["met"] is False


def test_prevalence_is_tagged_posts_over_all_posts():
    assert catalog_prevalence({"production_frame": [1, 2], "graph_nodes": list(range(400))}) == 0.005


def test_registration_review_rejects_a_candidate_with_no_operating_point():
    from api.tagger_core.learning_artifacts import digest
    report = {"schema": "dedicated-serving-qualification/1", "tag": "t", "bundle_sha256": "b",
              "snapshot_sha256": "s", "threshold": 0.9, "parity": {"passed": True},
              "heldout": {"tp": 30, "fp": 0, "fn": 0, "tn": 30, "precision": 1.0, "recall": 1.0},
              "quality_floor": {"passed": False, "reasons": ["deploy_precision"]}}
    report["sha256"] = digest(report)
    metrics = {"serving_qualification": report, "snapshot_sha256": "s", "threshold": 0.9}
    d = decide(metrics, None, {"min_precision": 0.85, "min_recall": 0.7, "min_val_pos_support": 20,
                               "min_pred_pos_support": 20}, artifact_sha256="b", tag="t")
    assert d.reason == "serving_quality_failed:deploy_precision"


def test_by_default_the_threshold_is_the_highest_recall_at_the_oof_s_own_precision():
    """The lead 12-07 (#62): precision measured directly on the OOF, not extrapolated to catalog prevalence —
    mosaic_censoring held precision 0.99 at recall 0.64 under the old rule (AUC 0.97)."""
    # 10 positives scoring 0.95..0.50, 10 negatives at 0.40 except one at 0.55
    sc = {i: 0.95 - 0.05 * i for i in range(10)}
    sc.update({10 + i: 0.40 for i in range(9)})
    sc[19] = 0.55
    y = {i: 1 for i in range(10)}
    y.update({10 + i: 0 for i in range(10)})
    t, point = deploy_threshold(sc, y, pi=0.004, floor=0.85)
    assert point["rule"] == "max-recall-at-oof-precision>=min_precision" and point["met"]
    assert point["recall"] >= 0.9                      # the old rule at pi=0.004 would stop far higher
    old_t, old = deploy_threshold(sc, y, pi=0.004, floor=0.85, at_prevalence=True)
    assert old["recall"] < point["recall"]
