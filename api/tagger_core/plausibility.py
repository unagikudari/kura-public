"""Owner principle 2026-12-02 (via kuralead): 「画像判定は、そのタグが付いている蓋然性があるものだけを判定したい。
そうでなければ 1 枚の画像にこの世のすべての概念の not を入れることになる」.

A recheck or support set asks tag T only of a post where T plausibly applies:
  - the post carries T now (machine or human), or the tagger added T to it once (post_tag_audit, actor release), or
    T was already a question for it (a pin either way, a GT label) — a negative is made only of what the tagger puts
    or would put;
  - or the post carries a cue tag of T: tag_relation 'related', tag_implication either way, tagger/review_cues.json,
    or — for a censor tag — a post in a
    confirmed censored/uncensored twin pair.
A character's series is NOT a cue (kuralead 2026-12-04): any copyright seen once with a character made every post of
that copyright plausible (lucoa_(maidragon) asked about One Piece's Nami); similar characters come through tag_relation.
A grouped (linked-example) judgment asks the owner's curated exclusive tags together and is not filtered.
Sets built from the tagger's own scores near the threshold (priority_boundary) are plausible by construction; the
scores live in each job's production-scores.json, not in the database. Age checks (child) are not concept
questions and are not filtered here.

Used by the refill's candidate pool, the registry (refuses a set with an implausible member), the review screen
(an unanswered implausible member is not shown; answers given stay) and the catalog's counts."""
import json
from pathlib import Path

CUES_PATH = Path(__file__).resolve().parents[2] / "tagger" / "review_cues.json"
SCORE_BASED = ("priority_boundary",)
FILTERED_PURPOSES = ("historical_label_recheck", "training_support")


def cues(path=CUES_PATH):
    doc = json.loads(Path(path).read_text())
    return {tag: list(v) for tag, v in doc.items() if not tag.startswith("_")}


def _literal(s):
    if not isinstance(s, str) or not s or "'" in s or "%" in s or ":" in s or len(s) > 200:
        raise ValueError(f"cue tag name not usable in SQL: {s!r}")
    return "'" + s + "'"


def cue_values():
    pairs = [(t, c) for t, cs in cues().items() for c in cs]
    if not pairs:
        return "SELECT NULL::text AS tag, NULL::text AS cue WHERE false"
    return "VALUES " + ", ".join(f"({_literal(t)}, {_literal(c)})" for t, c in pairs)


def _censor_tags():
    from api.tagger_core.review_censor_variants import CENSOR_REVIEW_TAGS
    return ", ".join(_literal(t) for t in CENSOR_REVIEW_TAGS)


def plausible(post_id, tag_expression):
    """SQL: tag ``tag_expression`` (a name) plausibly applies to post ``post_id``."""
    return plausible_id(post_id, f"(SELECT tag_id FROM tag_name WHERE name = {tag_expression} LIMIT 1)")


def plausible_id(post_id, tag_id_expression):
    """SQL: the tag with id ``tag_id_expression`` plausibly applies to post ``post_id``."""
    return f"""EXISTS (SELECT 1 FROM (SELECT {tag_id_expression} AS tag_id) pl_t WHERE (
      EXISTS (SELECT 1 FROM post_tag pl_pt WHERE pl_pt.post_id={post_id} AND pl_pt.tag_id=pl_t.tag_id)
      OR EXISTS (SELECT 1 FROM post_tag_pin pl_pin WHERE pl_pin.post_id={post_id} AND pl_pin.tag_id=pl_t.tag_id)
      OR EXISTS (SELECT 1 FROM tagger_gt_label pl_g WHERE pl_g.post_id={post_id} AND pl_g.tag_id=pl_t.tag_id)
      OR EXISTS (SELECT 1 FROM post_tag_audit pl_a WHERE pl_a.post_id={post_id} AND pl_a.actor_type='release'
                 AND EXISTS (SELECT 1 FROM tag_name pl_an WHERE pl_an.tag_id=pl_t.tag_id AND pl_an.name = ANY(pl_a.added_tags)))
      OR EXISTS (SELECT 1 FROM tag_relation pl_r JOIN post_tag pl_c ON pl_c.post_id={post_id}
                 AND pl_c.tag_id = CASE WHEN pl_r.a_tag_id=pl_t.tag_id THEN pl_r.b_tag_id ELSE pl_r.a_tag_id END
                 WHERE pl_r.kind='related' AND pl_t.tag_id IN (pl_r.a_tag_id, pl_r.b_tag_id))
      OR EXISTS (SELECT 1 FROM tag_implication pl_i JOIN post_tag pl_c ON pl_c.post_id={post_id}
                 AND pl_c.tag_id IN (pl_i.parent_id, pl_i.child_id) AND pl_c.tag_id<>pl_t.tag_id
                 WHERE pl_t.tag_id IN (pl_i.parent_id, pl_i.child_id))
      OR (EXISTS (SELECT 1 FROM tag_name pl_cz WHERE pl_cz.tag_id=pl_t.tag_id AND pl_cz.name IN ({_censor_tags()}))
          AND EXISTS (SELECT 1 FROM censor_pair pl_p WHERE pl_p.confirmed
                      AND {post_id} IN (pl_p.censored_post_id, pl_p.uncensored_post_id)))
      OR EXISTS (SELECT 1 FROM ({cue_values()}) AS pl_v(tag, cue) JOIN tag_name pl_cn ON pl_cn.name=pl_v.cue
                 JOIN post_tag pl_c ON pl_c.post_id={post_id} AND pl_c.tag_id=pl_cn.tag_id
                 WHERE pl_v.tag IN (SELECT n.name FROM tag_name n WHERE n.tag_id=pl_t.tag_id))))"""


def applies(purpose, provenance_kind, tag):
    """Whether a set of this purpose/provenance/tag is held to plausibility."""
    return purpose in FILTERED_PURPOSES and provenance_kind not in SCORE_BASED and tag != "child"


def member_ok(post_id, tag_expression, purpose_expression, provenance_expression):
    """SQL form of ``applies`` for a member row: not held to plausibility, or plausible."""
    sb = ", ".join(f"'{k}'" for k in SCORE_BASED)
    fp = ", ".join(f"'{k}'" for k in FILTERED_PURPOSES)
    return (f"({purpose_expression} NOT IN ({fp}) OR coalesce({provenance_expression},'') IN ({sb}) "
            f"OR {tag_expression}='child' OR {plausible(post_id, tag_expression)})")
