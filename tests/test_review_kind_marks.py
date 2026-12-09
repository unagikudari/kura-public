"""Until the registry's DB function admits the refill's recheck kinds, the kind is kept beside it and the review
screen's needed count still sees it (kuralead 2026-12-01: 「必要な残り N 枚」 must stay right)."""
from datetime import datetime, timezone

from api.services.dashboard_review_catalog import NEEDED_LABELS, goal, project
from api.tagger_core import review_kind_marks as marks


def _row(ref, kind="historical_human_training"):
    return {"queue_sha256": ref, "tag": "bestiality", "purpose": "historical_label_recheck", "total": 12,
            "answered": 2, "schema_version": 2, "lane": "lifecycle", "review_kind": "recheck",
            "cohort_kind": None, "provenance_kind": kind, "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}


def test_recorded_kind_makes_the_set_needed(tmp_path):
    path = tmp_path / "marks.json"
    over, boundary, plain = "a" * 64, "b" * 64, "c" * 64
    marks.record({over: "overassigned_recheck", boundary: "priority_boundary"}, path)
    rows = marks.apply([_row(over), _row(boundary), _row(plain)], marks.load(path))
    queues, _ = project(rows)
    labels = {q["href"][-64:]: q["label"] for q in queues}
    assert labels[over] == "付けすぎの確認" and labels[boundary] == "優先タグの境界"
    assert labels[over] in NEEDED_LABELS and labels[plain] not in NEEDED_LABELS
    assert goal(queues)["needed_images"] == 20


def test_unknown_kinds_and_bad_refs_are_ignored(tmp_path):
    path = tmp_path / "marks.json"
    marks.record({"d" * 64: "frozen_review_set", "not-a-ref": "priority_boundary"}, path)
    assert marks.load(path) == {}
    assert marks.load(tmp_path / "missing.json") == {}


def test_a_candidate_short_of_the_floor_counts_as_blocked():
    """kuralead 2026-12-01: seed / negative sets for a tag whose human labels are below what learning needs to start
    are needed (学習を止めている), not optional — the owner would otherwise leave them for later."""
    from api.services import dashboard_learning as dl
    sql = str(dl._short_of_floor_sql())
    assert "tagger_head_candidate" in sql and "insufficient_gt" in sql and "min_val_pos_support" in sql
    row = _row("e" * 64)
    row["tag"] = "bar_censor"
    queues, _ = project([row], blocked={"bar_censor"})
    assert queues[0]["label"] == "学習を止めている" and queues[0]["label"] in NEEDED_LABELS


def test_needed_is_the_shortfall_at_the_present_rate_and_nearest_first():
    """kuralead 2026-12-01: count as needed only what a blocked tag still lacks (at its present positive rate, since
    an answer does not choose its side); the rest of its sets is optional; tags nearest the floor first."""
    from api.services.dashboard_learning import expected_images
    assert expected_images(0, 0, 50, 80) == 0
    assert expected_images(29, 0, 11, 2240) > 29 * 100           # condom_on_penis: positives are rare
    assert expected_images(0, 10, 50, 50) == 20
    near, far = _row("a" * 64), _row("b" * 64)
    near["tag"], far["tag"] = "near", "far"
    queues, _ = project([far, near], blocked={"near", "far"}, shortfall={"near": 3, "far": 400})
    assert [q["tag"] for q in queues] == ["near", "far"]
    assert [q["needed"] for q in queues] == [3, 10]
    assert goal(queues) == {"needed_images": 13, "optional_images": 7}
