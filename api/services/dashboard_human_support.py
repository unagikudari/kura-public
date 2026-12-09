"""Current positive support for registrations stopped before their human split.

The labels counted are the ones that may teach (post_exclusion.training_label). Its crossdressing exception reads
post_tag per label (count_policy.crossdressed); written as that EXISTS, the planner scanned all of post_tag (69 M
rows, 30 s+ on primary, 2026-12-05 #239) and held a lock 0240's ALTER waited behind, with the tagger's writes queued
behind that. Here the crossdressing posts are read once from the tags' own index (ix_post_tag_tag_post), the same
rule as training_label: a people-count label of such a post does not teach.
"""
from urllib.parse import urlencode

from sqlalchemy import text

from api.tagger_core.count_policy import COUNT_TAGS, CROSSDRESS_TAGS
from api.tagger_core.post_exclusion import not_evaluation_answer_in, not_excluded

_LIST = lambda tags: ", ".join(f"'{t}'" for t in tags)  # noqa: E731 - fixed literals from count_policy

def teaches(g):
    """SQL: training_label(g) with its crossdressing exception read from the CTE ``crossed`` (CROSSED below), and the
    evaluation answers' audit ids as the parameter :evaluation_audits (label_identity.evaluation_audit_ids, read once
    a minute) — recomputing them per label row read every review event each time (#239, still 10 s+ after 1.499.2)."""
    return (f"{not_excluded(g + '.post_id')} AND {not_evaluation_answer_in(g)} "
            f"AND ({g}.tag NOT IN ({_LIST(COUNT_TAGS)}) OR {g}.post_id NOT IN (SELECT post_id FROM crossed))")


# the tag ids first (an init plan), so post_tag is reached by tag_id whatever the planner thinks of the join
CROSSED = f"""crossed AS MATERIALIZED (
    SELECT DISTINCT cp.post_id FROM post_tag cp
    WHERE cp.tag_id = ANY(ARRAY(SELECT cn.tag_id FROM tag_name cn WHERE cn.name IN ({_LIST(CROSSDRESS_TAGS)})))
)"""

SQL = f"""
WITH {CROSSED}, latest AS (
    SELECT DISTINCT ON (tag) tag, status, rejected_reason, metrics
    FROM tagger_registration_request ORDER BY tag, id DESC
), floors AS (
    SELECT sum(ceil(value::numeric))::int AS required
    FROM tagger_config
    WHERE key IN ('min_val_pos_support','min_gt_positive')
    HAVING count(*)=2 AND min(value::numeric)>0
)
SELECT l.tag, f.required, (
    SELECT count(*)::int FROM tagger_gt_label g
    WHERE g.tag=l.tag AND g.verdict='positive' AND g.derived_from='human_correction'
      AND {teaches('g')}
) AS observed
FROM latest l CROSS JOIN floors f
WHERE l.status='rejected' AND (
    l.metrics->>'reason'='insufficient_human_split_support'
    OR l.rejected_reason ~ '(^|[ =])insufficient_human_split_support($|[[:space:]])'
)
ORDER BY l.tag
"""


async def read_human_support(db):
    from api.tagger_core.label_identity import evaluation_audit_ids
    rows = (await db.execute(text(SQL), {"evaluation_audits": await evaluation_audit_ids(db)})).mappings()
    return [
        dict(tag=row["tag"], observed=row["observed"], required=row["required"],
             needed=max(0, row["required"] - row["observed"]),
             edit_url="/?" + urlencode(dict(
                 q=f"{row['tag']} -locked:{row['tag']}", bulk=1, bulkTag=row["tag"])))
        for row in rows
    ]
