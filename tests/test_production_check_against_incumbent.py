"""The production check compares a candidate with the current tagger on the same frame (owner 2026-11-28/29)."""
from api.tagger_core import incumbent_comparison as ic
from api.tagger_core.learning_artifacts import digest


def frame(scores, present):
    return {"schema": "tagger-scored-review-frame/1", "model_sha256": "a" * 64, "threshold": 0.5,
            "scores": [[i, v] for i, v in sorted(scores.items())],
            "sample": {"predicted_present": sorted(present), "predicted_absent": []}}


# 1000 posts; candidate tags 1..10; the current tagger tags 5..104 (A = 5..10, B = 1..4, C = 11..104).
SCORES = {i: (0.9 if i <= 10 else 0.1) for i in range(1, 1001)}
FRAME = frame(SCORES, range(1, 11))
INCUMBENT = list(range(5, 105))


def test_the_frame_split_and_the_sample_of_the_current_taggers_part():
    c = ic.freeze_comparison(FRAME, INCUMBENT, seed=7)
    assert c["frame_sha256"] == digest(FRAME) and c["incumbent"] == INCUMBENT
    assert len(c["incumbent_only_sample"]) == 30
    assert set(c["incumbent_only_sample"]) <= set(range(11, 105))
    assert c == ic.freeze_comparison(FRAME, INCUMBENT, seed=7)


def test_a_rare_tag_candidate_far_better_than_now_passes():
    # no_humans-like: candidate right on 5 of 10; the current tagger wrong on almost all of its 100.
    c = ic.freeze_comparison(FRAME, INCUMBENT, seed=7)
    judgments = {i: ("present" if i in (1, 2, 5, 6, 7) else "absent") for i in range(1, 11)}
    judgments.update({i: "absent" for i in c["incumbent_only_sample"]})
    r = ic.compare(FRAME, c, judgments)
    assert r["candidate"]["tp"] == 5 and r["candidate"]["fp"] == 5
    assert r["incumbent"]["tp"] == 3 and r["incumbent"]["fp"] > 90
    assert ic.beats(r)


def test_losing_right_tags_is_not_better():
    c = ic.freeze_comparison(FRAME, INCUMBENT, seed=7)
    judgments = {i: ("present" if i in (1, 5) else "absent") for i in range(1, 11)}
    judgments.update({i: "present" for i in c["incumbent_only_sample"]})
    r = ic.compare(FRAME, c, judgments)
    assert r["incumbent"]["tp"] > r["candidate"]["tp"]
    assert not ic.beats(r)


def test_waits_for_answers_and_never_compares_with_a_silent_tagger():
    c = ic.freeze_comparison(FRAME, INCUMBENT, seed=7)
    judgments = {i: "absent" for i in range(1, 11)}
    assert ic.compare(FRAME, c, judgments) is None
    silent = ic.freeze_comparison(FRAME, [], seed=7)
    r = ic.compare(FRAME, silent, judgments)
    assert r["incumbent"]["tagged"] == 0 and not ic.beats(r)
