"""Tags the owner asks for are measured first (2026-11-29)."""
import json

from tagger.learn import prioritized, read_priority


def rows(*tags):
    return [{"tag": t, "event_id": i} for i, t in enumerate(tags)]


def test_priority_tags_go_first_in_the_owners_order_and_the_rest_keep_theirs():
    out = prioritized(rows("monochrome", "no_humans", "greyscale", "child", "food"), ["no_humans", "food"])
    assert [r["tag"] for r in out] == ["no_humans", "food", "monochrome", "greyscale", "child"]


def test_no_priority_keeps_the_order():
    assert [r["tag"] for r in prioritized(rows("a", "b"), [])] == ["a", "b"]


def test_priority_file(tmp_path):
    path = tmp_path / "p.json"
    assert read_priority(path) == []
    path.write_text(json.dumps(["food", 3, "no_humans"]))
    assert read_priority(path) == ["food", "no_humans"]
    path.write_text("not json")
    assert read_priority(path) == []
