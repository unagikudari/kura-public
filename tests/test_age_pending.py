"""kuralead 2026-11-30: one age gate. A LoRA gate that picked flag lists by file name (`*age*.json`) missed
pov-child-flags; GET /api/age/pending reads every list the tag-findings declaration marks "age", by content."""
import json

import pytest

from api.services import age_pending as s


def test_each_list_shape_is_read_by_its_content():
    assert s.ids_in({"needs_owner_review": [3, "4"]}) == ({3, 4}, "'needs_owner_review'")
    assert s.ids_in({"note": "x", "post_ids": [5]})[0] == {5}
    assert s.ids_in({"by_version": {"a": [9]}, "all": [6, 7]})[0] == {6, 7}
    assert s.ids_in({"source": "x", "posts": {"8": {"apparent_age": "child"}}})[0] == {8}
    assert s.ids_in("10\n11\n")[0] == {10, 11}
    assert s.ids_in([12])[0] == {12}
    # post -> VLM child_depicted verdicts: only a verdict other than "no" flags the post
    assert s.ids_in({"1": {"a": "no"}, "2": {"a": "no", "b": "yes"}, "3": {"a": "unclear"}})[0] == {2, 3}
    # post -> anything else (character names of a minor block): every post
    assert s.ids_in({"1": {"names": ["x"]}, "2": {"names": []}})[0] == {1, 2}
    # the list key wins over the rest of a report (age-crosscheck: needs_owner_review empty, counts beside it)
    assert s.ids_in({"needs_owner_review": [], "already_youth_tagged": [1]})[0] == set()
    for bad in ({"count": 3}, {"needs_owner_review": ["x"]}, 7, {"needs_owner_review": [True]}):
        with pytest.raises(ValueError):
            s.ids_in(bad)


def test_the_declaration_chooses_the_lists_and_nothing_is_dropped_silently(tmp_path):
    (tmp_path / "flags.json").write_text(json.dumps({"needs_owner_review": [1, 2]}))
    (tmp_path / "pov-child.json").write_text(json.dumps({"needs_owner_review": [3]}))   # no "age" in its name
    (tmp_path / "scat.json").write_text(json.dumps({"needs_owner_review": [99]}))
    (tmp_path / "broken.json").write_text("{")
    (tmp_path / "new.json").write_text("[]")
    (tmp_path / s.DECLARATION).write_text(json.dumps({
        "flags.json": "age", "pov-child.json": "age", "scat.json": "not_age", "broken.json": "age", "gone.json": "age"}))
    got = s.read_lists(tmp_path)
    assert got["post_ids"] == {1, 2, 3}
    assert set(got["sources"]) == {"flags.json", "pov-child.json"}
    assert list(got["unreadable"]) == ["broken.json"]
    assert got["unclassified"] == ["new.json"] and got["missing"] == ["gone.json"]


def test_a_declaration_with_another_kind_is_refused(tmp_path):
    (tmp_path / s.DECLARATION).write_text(json.dumps({"a.json": "maybe"}))
    with pytest.raises(ValueError):
        s.read_lists(tmp_path)


def test_the_owners_answer_covers_exact_duplicates_and_names_where_it_came_from():
    """owner 「当てはめていい」 2026-12-03: 480631 (exact_dup of 914138, answered absent) stayed pending."""
    flagged = {480631, 2, 3, 4, 5}
    own = {2: {"absent"}, 4: {"tagged"}, 5: {"present"}}
    partners = [(480631, 914138, "absent"),
                (2, 20, "present"),                     # its own answer decides it
                (3, 30, "absent"), (3, 31, "present"),  # present before absent: the safe side
                (4, 40, "absent"),                      # a machine child tag is not cleared by a duplicate
                (5, 50, "absent")]
    cleared, child, carried = s.decide(flagged, own, partners)
    assert cleared == {480631, 2}
    assert child == {3, 4, 5}
    assert carried == [{"post_id": 3, "state": "present", "answered_via": [31]},
                       {"post_id": 480631, "state": "absent", "answered_via": [914138]}]


def test_only_exact_duplicates_are_partners():
    sql = s.EXACT_DUP_PINS
    assert sql.count("'exact_dup'") == 2 and "duplicate_of" in sql
    for wider in ("similar", "censor", "pool", "phash"):
        assert wider not in sql


def test_a_withdrawn_child_set_needs_a_reason_and_a_decider(tmp_path):
    """kuralead 2026-12-05: a child set made without per-image evidence is withdrawn by name, with who and why;
    an entry missing either fails the gate closed (the router answers 503)."""
    ref = "6" * 64
    assert s.read_withdrawn(tmp_path) == {}
    (tmp_path / s.WITHDRAWN).write_text(json.dumps({"schema": "kura-child-sets-withdrawn/1", "sets": [
        {"queue_sha256": ref, "reason": "no per-image evidence", "decided_by": "kuralead"}]}))
    assert set(s.read_withdrawn(tmp_path)) == {ref}
    for bad in ({"queue_sha256": ref, "decided_by": "kuralead"}, {"queue_sha256": ref, "reason": "x"},
                {"queue_sha256": "abc", "reason": "x", "decided_by": "y"}):
        (tmp_path / s.WITHDRAWN).write_text(json.dumps({"schema": "kura-child-sets-withdrawn/1", "sets": [bad]}))
        with pytest.raises(ValueError):
            s.read_withdrawn(tmp_path)


def test_the_withdrawal_file_is_not_an_unclassified_flag_list(tmp_path):
    (tmp_path / s.DECLARATION).write_text(json.dumps({}))
    (tmp_path / s.WITHDRAWN).write_text(json.dumps({"schema": "kura-child-sets-withdrawn/1", "sets": []}))
    assert s.read_lists(tmp_path)["unclassified"] == []


def test_only_the_named_sets_leave_the_unanswered_query():
    """Retired sets are not withdrawn: the query excludes exactly the sets named, nothing about retirement."""
    q = s.CHILD_SET_UNANSWERED
    assert ":withdrawn" in q and "retirement" not in q


def test_rows_with_their_grounds_are_read():
    """primary-cc-2's lists (12-05) carry each post's grounds — the gate failed closed on them."""
    from api.services.age_pending import ids_in
    ids, how = ids_in({"posts": [{"id": 1587438, "grounds": "face"}, {"post_id": "1587435", "grounds": "body"}]})
    assert ids == {1587438, 1587435}
    with pytest.raises(ValueError):
        ids_in({"posts": [{"grounds": "no id"}]})
