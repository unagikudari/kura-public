"""Newer labels do not void a candidate the owner's production check measured (2026-11-29, greyscale 1810)."""
from tagger.candidate_publication import training_labels_admissible


def test_unchanged_labels_publish():
    assert training_labels_admissible("a", "a", {})


def test_changed_labels_block_an_unchecked_candidate():
    assert not training_labels_admissible("a", "b", {})
    assert not training_labels_admissible("a", "b", None)


def test_changed_labels_do_not_void_an_owner_checked_candidate():
    assert training_labels_admissible("a", "b", {"production_review": {"request": {}}})


def test_a_candidate_without_label_identity_never_publishes():
    assert not training_labels_admissible(None, "b", {"production_review": {"request": {}}})
