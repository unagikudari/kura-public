"""owner 2026-11-28 「それでいい」: the production check samples 50 tagged + 10 untagged images, not 250 + 250."""
from api.tagger_core.canonical_evaluation import PRODUCTION_SAMPLE, freeze_scored_frame


def test_the_production_sample_is_mostly_tagged_images():
    scores = {i: (0.9 if i % 2 else 0.1) for i in range(1, 1001)}
    frame = freeze_scored_frame("a" * 64, scores, threshold=0.5, per_stratum=PRODUCTION_SAMPLE, seed=1)
    assert {k: len(v) for k, v in frame["sample"].items()} == {"predicted_present": 50, "predicted_absent": 10}
    assert all(scores[i] >= 0.5 for i in frame["sample"]["predicted_present"])


def test_one_size_still_means_both_strata():
    scores = {i: (0.9 if i % 2 else 0.1) for i in range(1, 101)}
    frame = freeze_scored_frame("a" * 64, scores, threshold=0.5, per_stratum=20, seed=1)
    assert {k: len(v) for k, v in frame["sample"].items()} == {"predicted_present": 20, "predicted_absent": 20}


def test_an_old_large_check_is_decided_on_its_answered_images():
    """owner 2026-11-28: a 250 + 250 check frozen earlier is decided once each stratum has 50 / 10 decisive answers."""
    from api.tagger_core.canonical_evaluation import decided_subsample
    sample = {"predicted_present": list(range(1, 251)), "predicted_absent": list(range(251, 501))}
    few = {i: "present" for i in range(1, 40)} | {i: "absent" for i in range(251, 300)}
    assert decided_subsample(sample, few) is None
    enough = {i: "present" for i in range(1, 60)} | {i: "absent" for i in range(251, 262)} | {300: "uncertain"}
    reduced = decided_subsample(sample, enough)
    assert reduced == {"predicted_present": list(range(1, 60)), "predicted_absent": list(range(251, 262))}


def test_a_small_stratum_must_be_fully_answered():
    from api.tagger_core.canonical_evaluation import decided_subsample
    sample = {"predicted_present": [1, 2, 3], "predicted_absent": list(range(10, 30))}
    answers = {1: "present", 2: "absent"} | {i: "absent" for i in range(10, 20)}
    assert decided_subsample(sample, answers) is None
    assert decided_subsample(sample, answers | {3: "present"})["predicted_present"] == [1, 2, 3]
