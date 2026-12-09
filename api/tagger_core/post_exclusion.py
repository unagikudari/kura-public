"""Posts that must not be used for future learning (training, GT, review and
evaluation sets): posts in a learning-excluded pool, the image-level opt-out tag, and -- owner age-check ruling,
rule 5 (~/.local/state/review/owner-rulings/age-check.md) -- every post carrying
a youth tag. Exclusion means "never chosen as a teacher or evaluation image";
kura's posts and tags are not changed (rule 4)."""

OPT_OUT_TAG = "tagger-training-exclude"
# Rule 5's list, plus kura tags whose names state the same (stricter, never looser).
# The age tags (owner 12-06: a body's age or age itself; clothing, belongings and places are not — 「服装などもだ」).
# The table age_tag (0268) holds them; this mirror is what the SQL fragments are built from (a test keeps them equal).
YOUTH_TAGS = ("loli", "shota", "child", "female_child", "male_child", "aged_down", "toddler",
              "oppai_loli", "baby")
YOUTH_NAMED_TAGS = ("onee-shota", "onii-shota", "lolidom", "toddlercon", "onee-loli", "child_on_child")
EXCLUDING_TAGS = (OPT_OUT_TAG,) + YOUTH_TAGS + YOUTH_NAMED_TAGS

# Any name of the tag (aliases included); names are fixed literals above, never input.
# A post in a learning-excluded pool (tagger_auto_exclude_pool, the pool page's
# 学習除外 switch: the owner's own generations, photos...) is excluded the same
# way -- that switch used to stop only auto-tagging, so such posts still reached
# review, GT and training (owner 2026-11-26).
# The excluded posts are a set kept by triggers (post_learning_exclusion, 0219): the tags above are its policy rows
# (tag_policy.exclude_from_learning, seeded from EXCLUDING_TAGS), plus membership in a learning-excluded pool.
POST_NOT_EXCLUDED = """
NOT EXISTS (SELECT 1 FROM post_learning_exclusion ex WHERE ex.post_id={post_id})
"""


def not_excluded(post_id):
    return POST_NOT_EXCLUDED.format(post_id=post_id)


# Answers given on these review purposes measure a model; they must never
# become its teachers (evaluation independence). An answer on a schema-/2 set
# still sets a human pin, and the pin->GT sync turns it into human_correction
# GT, so GT read for training drops labels whose current pin came from one.
# boundary_recheck doubles as a fixed evaluation set (kura#64 review).
# (dedicated_candidate is a provenance kind of blind /3 sets, which never pin.)
EVALUATION_PURPOSES = ("candidate_evaluation", "production_precision", "fixed_evaluation",
                       "base_comparison", "boundary_recheck")

EVALUATION_AUDITS = """
SELECT e.audit_id FROM tagger_human_review_event e
WHERE e.audit_id IS NOT NULL AND e.source_context #>> '{queue,purpose}' IN (%s)
""" % ", ".join("'%s'" % purpose for purpose in EVALUATION_PURPOSES)


def not_evaluation_answer(gt):
    """SQL: the GT row aliased ``gt`` did not come from an evaluation answer."""
    return (f"NOT EXISTS (SELECT 1 FROM post_tag_pin ev_pin WHERE ev_pin.post_id={gt}.post_id "
            f"AND ev_pin.tag_id={gt}.tag_id AND ev_pin.audit_id IN ({EVALUATION_AUDITS}))")


def not_evaluation_answer_in(gt, param=":evaluation_audits"):
    """SQL: as not_evaluation_answer, with the evaluation audit ids passed in as a bigint[] parameter (read once by the
    caller). Recomputing EVALUATION_AUDITS per statement parses the JSON source_context of every review event —
    ~330 ms of a 745 ms GT read, done for every tag on every reconcile tick (kura-cc-web, pg_stat_statements
    2026-12-04: 170 reads a minute, 60 % of a core)."""
    return (f"NOT EXISTS (SELECT 1 FROM post_tag_pin ev_pin WHERE ev_pin.post_id={gt}.post_id "
            f"AND ev_pin.tag_id={gt}.tag_id AND ev_pin.audit_id = ANY(CAST({param} AS bigint[])))")


def training_label_in(gt, param=":evaluation_audits"):
    """training_label with the evaluation audit ids as a parameter (see not_evaluation_answer_in)."""
    from api.tagger_core.count_policy import count_label_teaches
    return not_excluded(f"{gt}.post_id") + " AND " + not_evaluation_answer_in(gt, param) + " AND " + count_label_teaches(gt)


def training_label(gt):
    """SQL: the GT row aliased ``gt`` may teach: its post is not excluded and
    the label is not an evaluation answer, nor a people-count label of a crossdressing boy's post (owner
    2026-12-02, count_policy: the count follows the rule, not the image)."""
    from api.tagger_core.count_policy import count_label_teaches
    return not_excluded(f"{gt}.post_id") + " AND " + not_evaluation_answer(gt) + " AND " + count_label_teaches(gt)
