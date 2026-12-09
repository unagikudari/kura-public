"""Priority tags take the first free dispatch slot (owner 2026-11-29: smegma 「タガーで直せ」)."""
from tagger.reconciler import priority_first


def test_priority_tags_come_first_in_their_order_and_the_rest_keep_theirs():
    by_tag = {"anal": [1], "gaping": [2], "no_humans": [3], "smegma": [4], "zebra": [5]}
    assert list(priority_first(by_tag, ["smegma", "food", "no_humans"])) == [
        "smegma", "no_humans", "anal", "gaping", "zebra"]
    assert priority_first(by_tag, ["smegma"])["smegma"] == [4]


def test_no_priority_changes_nothing():
    by_tag = {"b": [], "a": []}
    assert list(priority_first(by_tag, [])) == ["b", "a"]
