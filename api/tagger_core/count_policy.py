"""Owner ruling 2026-12-02 (via kuralead): 男の娘 (otoko_no_ko) counts as a man, as on Danbooru — otoko_no_ko with a
man is 2boys, alone 1boy, with a woman 1boy+1girl. The look is told by its own tags (otoko_no_ko, crossdressing, ...).

So a post that carries such a tag is not a question for the people-count tags:
  - it is never put in a 1boy/2boys/1girl/... review set (refill and hand registration), and a member of an open
    set that has not been answered is no longer shown (answers already given stay) — review_candidate;
  - its people-count labels do not teach a count head (training_label): the count follows the rule, not the image,
    and an image that looks like a girl labelled "1boy" would teach the head that a girl's body is a boy's;
  - whether a post is otoko_no_ko at all is asked in an otoko_no_ko set of its own.
The rule's value for the count tags is written by scripts/count_policy_apply.py as actor 'policy', not as a human answer.
"""

COUNT_TAGS = ("1boy", "2boys", "3boys", "4boys", "5boys", "6+boys", "multiple_boys",
              "1girl", "2girls", "3girls", "4girls", "5girls", "6+girls", "multiple_girls")
# crossdressing also names a woman dressed as a man; for keeping a post out of count questions and count GT that
# is the safe side (it only drops a question), so it is listed here. The rule itself (count_policy_apply) uses
# RULE_TAGS only.
CROSSDRESS_TAGS = ("otoko_no_ko", "trap", "femboy", "josou_seme", "crossdressing", "crossdressing_(mtf)")
RULE_TAGS = ("otoko_no_ko", "trap", "femboy", "josou_seme")

_COUNT = ", ".join(f"'{t}'" for t in COUNT_TAGS)
_CROSS = ", ".join(f"'{t}'" for t in CROSSDRESS_TAGS)


def crossdressed(post_id):
    """SQL: the post carries a crossdressing-boy tag (any of the tag's names)."""
    return (f"EXISTS (SELECT 1 FROM post_tag cp JOIN tag_name cn ON cn.tag_id=cp.tag_id "
            f"WHERE cp.post_id={post_id} AND cn.name IN ({_CROSS}))")


def count_question_ok(post_id, tag_expression):
    """SQL: asking this post about this tag is not a people-count question about a crossdressing boy."""
    return f"({tag_expression} NOT IN ({_COUNT}) OR NOT {crossdressed(post_id)})"


def count_label_teaches(gt):
    """SQL: the GT row aliased ``gt`` is not a people-count label of a crossdressing boy's post."""
    return f"({gt}.tag NOT IN ({_COUNT}) OR NOT {crossdressed(gt + '.post_id')})"


# Owner 2026-12-03 「まとめて許可する」 (via kuralead): the rule's value is written for the unambiguous case — a solo
# otoko_no_ko post is 1boy, not 1girl (scripts/count_policy_apply.py, actor script policy:count-policy-*). So the
# tagger's completion does not assert 1girl on such a post again (an abstention, not a negative; no pin is written).
SOLO_RULE_TAGS = ("otoko_no_ko",)
SOLO_RULE_DROPS = frozenset({"1girl"})


async def machine_drops(db, post_id, incoming):
    """Count tags a machine completion does not assert on this post (empty when the rule does not apply).

    The post is judged on its tags after the completion: what it carries now plus what the tagger proposes,
    any alias resolving to the same tag."""
    from sqlalchemy import text

    row = (await db.execute(text("""
        WITH tags AS (
            SELECT tag_id FROM post_tag WHERE post_id = :pid
            UNION SELECT tag_id FROM tag_name WHERE name = ANY(:incoming))
        SELECT EXISTS (SELECT 1 FROM tags JOIN tag_name n USING (tag_id) WHERE n.name = ANY(:rule)),
               EXISTS (SELECT 1 FROM tags JOIN tag_name n USING (tag_id) WHERE n.name = 'solo')
    """), {"pid": post_id, "incoming": list(incoming), "rule": list(SOLO_RULE_TAGS)})).one()
    return SOLO_RULE_DROPS if row[0] and row[1] else frozenset()
