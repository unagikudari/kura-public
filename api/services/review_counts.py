"""Every review set's counts in one statement (incident #151, owner 2026-11-29 「二度と特殊化させるな」).

The dashboard list evaluated each set on its own (a savepoint, the reviewable members, the answers: 4,391 queries,
4.7 s for ~700 sets). The same rules over all members of the given /2 and /3 sets at once, members and answers taken
exactly as before (the set documents and tagger_human_review_event):

- a check or training-support set (not an adjudication) counts a member that is listed, visible, not excluded from
  learning and either its preferred (uncensored) variant or already answered in the set;
- any other set counts a visible member.
"""
from sqlalchemy import text

from api.services.pool_visibility import post_visible_sql
from api.tagger_core.post_exclusion import not_excluded
from api.tagger_core.review_censor_variants import review_candidate

COUNTS = f"""
WITH cur AS MATERIALIZED (
    SELECT * FROM unnest(CAST(:refs AS text[]), CAST(:tags AS text[]), CAST(:purposes AS text[]),
                         CAST(:adjudications AS boolean[]))
         AS c(queue_sha256, tag, purpose, adjudication)
), mem AS MATERIALIZED (
    SELECT * FROM unnest(CAST(:member_refs AS text[]), CAST(:member_posts AS integer[])) AS m(queue_sha256, post_id)
), answers AS MATERIALIZED (
    SELECT DISTINCT ON (e.queue_sha256, e.post_id) e.queue_sha256, e.post_id, e.decision
    FROM tagger_human_review_event e WHERE e.queue_sha256 = ANY(CAST(:refs AS text[]))
    ORDER BY e.queue_sha256, e.post_id, e.id DESC
), counted AS MATERIALIZED (
    -- A listed post (post_listing: status ok) carries its visibility (0218); only a member outside the listing is read
    -- from post (it must exist, and is checked directly).
    SELECT m.queue_sha256, a.decision,
           CASE WHEN c.purpose IN ('historical_label_recheck', 'training_support') AND NOT c.adjudication THEN
                    l.post_id IS NOT NULL AND NOT l.hidden_only AND {not_excluded('m.post_id')}
                    AND ({review_candidate('m.post_id', 'c.tag')} OR a.decision IS NOT NULL)
                WHEN l.post_id IS NOT NULL THEN NOT l.hidden_only
                ELSE EXISTS (SELECT 1 FROM post p WHERE p.id = m.post_id) AND {post_visible_sql('m.post_id')} END AS counted
    FROM mem m JOIN cur c USING (queue_sha256)
    LEFT JOIN post_listing l ON l.post_id = m.post_id
    LEFT JOIN answers a ON a.queue_sha256 = m.queue_sha256 AND a.post_id = m.post_id
)
SELECT queue_sha256,
       count(*) FILTER (WHERE counted) AS total,
       count(*) FILTER (WHERE counted AND decision = 'present') AS present,
       count(*) FILTER (WHERE counted AND decision = 'absent') AS absent,
       count(*) FILTER (WHERE counted AND decision = 'uncertain') AS uncertain,
       count(*) FILTER (WHERE counted AND decision IS NOT NULL) AS responses
FROM counted GROUP BY queue_sha256
"""


async def review_set_counts(db, queues, adjudication):
    """queues: /2 and /3 set documents; adjudication(queue) says whether one is a third-review set."""
    queues = list(queues)
    params = {
        "refs": [q["queue_sha256"] for q in queues], "tags": [q["tag"] for q in queues],
        "purposes": [q["purpose"] for q in queues], "adjudications": [bool(adjudication(q)) for q in queues],
        "member_refs": [q["queue_sha256"] for q in queues for _ in q["post_ids"]],
        "member_posts": [int(i) for q in queues for i in q["post_ids"]],
    }
    rows = (await db.execute(text(COUNTS), params)).mappings().all()
    return {row["queue_sha256"]: dict(row) for row in rows}


UNANSWERED = """
SELECT DISTINCT m.queue_sha256
FROM unnest(CAST(:member_refs AS text[]), CAST(:member_posts AS integer[])) AS m(queue_sha256, post_id)
WHERE NOT EXISTS (SELECT 1 FROM tagger_human_review_event e WHERE e.queue_sha256 = m.queue_sha256 AND e.post_id = m.post_id)
"""


async def sets_with_unanswered(db, queues):
    """The given sets that still have a member without any answer (the only ones that can have work left)."""
    queues = list(queues)
    rows = await db.execute(text(UNANSWERED), {
        "member_refs": [q["queue_sha256"] for q in queues for _ in q["post_ids"]],
        "member_posts": [int(i) for q in queues for i in q["post_ids"]],
    })
    return set(rows.scalars().all())
