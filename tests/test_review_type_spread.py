"""The lead 12-06 (owner 「いま bestiality の判定にきているのは pokemon のモンジャラか tentacles ばかりだ」): a set takes at most
two images of one co-occurring type; a type answered "absent" five times running goes to the back, never out."""
from __future__ import annotations

from api.tagger_core import review_refill as rr

TENTACLES, TANGELA, BLUSH = 10, 11, 12


def test_types_are_tags_the_candidates_carry_far_more_than_the_catalog():
    rows = ([(p, TENTACLES, 20_000) for p in range(1, 9)]          # 8/10 candidates, 1.25% of the catalog: lift 64
            + [(p, TANGELA, 300) for p in range(1, 4)]             # 3/10 vs 0.02%: lift 1600
            + [(p, BLUSH, 600_000) for p in range(1, 10)])         # everywhere: lift 2.4, not a type
    types = rr.find_types(rows, 10, 1_600_000)
    assert set(types) == {TENTACLES, TANGELA} and list(types)[0] == TANGELA


def test_a_set_takes_two_of_a_type_and_the_rest_from_elsewhere():
    images = [{"post_id": p} for p in range(1, 9)]
    post_types = {1: {TENTACLES}, 2: {TENTACLES}, 3: {TENTACLES}, 4: {TENTACLES, TANGELA}, 5: {TANGELA},
                  6: {TANGELA}, 7: set(), 8: set()}
    out = [i["post_id"] for i in rr.spread_by_type(images, post_types, {TENTACLES: 64, TANGELA: 1600}, set())]
    assert out == [1, 2, 5, 6, 7, 8]


def test_five_absents_in_a_row_send_a_type_to_the_back():
    post_types = {p: {TENTACLES} for p in range(100, 106)} | {200: {TANGELA}}
    answers = [(105, "absent"), (200, "present"), (104, "absent"), (103, "absent"), (102, "absent"), (101, "absent"),
               (100, "present")]
    assert rr.enough_negatives(answers, post_types, {TENTACLES: 64, TANGELA: 1600}) == {TENTACLES}
    answers_broken = [(105, "absent"), (104, "present")] + answers[2:]
    assert rr.enough_negatives(answers_broken, post_types, {TENTACLES: 64}) == set()
    images = [{"post_id": 1}, {"post_id": 2}, {"post_id": 3}]
    out = [i["post_id"] for i in rr.spread_by_type(images, {1: {TENTACLES}, 2: set(), 3: set()},
                                                   {TENTACLES: 64}, {TENTACLES})]
    assert out == [2, 3, 1]                                         # behind the rest, still there


def test_a_day_s_sets_per_tag_are_capped_and_the_cap_lives_in_the_config():
    """#465 (12-06): face_in_ass got 16 sets in a day; a tag short of labels gets 3, any other 1."""
    from api.tagger_core import review_refill as R
    assert R.DAILY_KEYS == {"review_sets_per_day_short": 3, "review_sets_per_day": 1}
    today = {"face_in_ass": 3, "blush": 1, "anal": 2}
    assert R.capped(today, 3) == {"face_in_ass"} and R.capped(today, 1) == {"face_in_ass", "blush", "anal"}
