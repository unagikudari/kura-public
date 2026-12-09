"""Dashboard read model over immutable sets and their indexed members."""
import json
from collections import Counter

from sqlalchemy import text

from api.services.pool_visibility import post_visible_sql
from api.tagger_core.review_censor_variants import review_candidate
from api.tagger_core.plausibility import member_ok


POPULATION = f"""
WITH active AS MATERIALIZED (
    SELECT q.*, n.name AS tag, c.kind AS cohort_kind, s.provenance_kind
    FROM tagger_review_current_set q
    JOIN tagger_review_set s ON s.queue_sha256=q.queue_sha256   -- what answering moves (review_refill's provenance kind)
    JOIN tag_name n ON n.tag_id=q.tag_id AND n.ord=0
    LEFT JOIN tagger_review_cohort c ON c.snapshot_sha256=q.snapshot_sha256
), settled AS MATERIALIZED (
    -- a set's answered count is kept when its answers are written (tagger_review_set_progress, 0287, #488): the
    -- finished sets are read, not rebuilt from every set's members and answers on every call
    SELECT a.queue_sha256, p.members AS total
    FROM active a JOIN tagger_review_set_progress p USING (queue_sha256)
    WHERE a.schema_version<>1 AND NOT a.adjudication AND NOT p.open
), open_members AS MATERIALIZED (
    SELECT m.queue_sha256, m.post_id, m.ordinal
    FROM active a JOIN tagger_review_set_member m USING (queue_sha256)
    WHERE NOT EXISTS (SELECT 1 FROM settled s WHERE s.queue_sha256=a.queue_sha256)
), population_ids AS MATERIALIZED (
    SELECT DISTINCT post_id FROM open_members
), post_facts AS MATERIALIZED (
    -- visibility from the listing row (0218) and the learning exclusion set (0219), not re-derived here
    SELECT p.id, p.status,
           CASE WHEN l.post_id IS NOT NULL THEN l.hidden_only
                ELSE NOT ({post_visible_sql('p.id')}) END AS hidden,
           EXISTS (SELECT 1 FROM post_learning_exclusion x WHERE x.post_id=p.id) AS learning_excluded
    FROM population_ids ids JOIN post p ON p.id=ids.post_id
    LEFT JOIN post_listing l ON l.post_id=p.id
), members AS (
    SELECT a.*, m.post_id, m.ordinal, answer.decision, pin.state AS pin
    FROM active a JOIN open_members m USING (queue_sha256)
    JOIN post_facts p ON p.id=m.post_id
    LEFT JOIN tagger_review_member_answer answer ON answer.queue_sha256=m.queue_sha256 AND answer.post_id=m.post_id
    LEFT JOIN LATERAL (
        SELECT ppin.state FROM post_tag_pin ppin
        WHERE a.schema_version=1 AND ppin.post_id=m.post_id AND ppin.tag_id=a.tag_id LIMIT 1
    ) pin ON true
    WHERE NOT p.hidden
      AND (a.purpose NOT IN ('historical_label_recheck','training_support')
           OR a.adjudication
           OR (p.status='ok' AND NOT p.learning_excluded
               AND (answer.decision IS NOT NULL OR ({review_candidate("p.id", "a.tag")}
                    AND {member_ok("p.id", "a.tag", "a.purpose", "a.provenance_kind")}))))
)
SELECT queue_sha256, tag, purpose, schema_version, lane, review_kind, cohort_kind, provenance_kind, created_at, count(*) AS total,
       count(*) FILTER (WHERE CASE WHEN schema_version=1 THEN pin IN ('present','absent')
          WHEN adjudication THEN decision IN ('present','absent')
          ELSE decision IS NOT NULL END) AS answered
FROM members GROUP BY queue_sha256, tag, purpose, schema_version, lane, review_kind, cohort_kind, provenance_kind, created_at
UNION ALL
SELECT a.queue_sha256,a.tag,a.purpose,a.schema_version,a.lane,a.review_kind,a.cohort_kind,a.provenance_kind,
       a.created_at,s.total,s.total AS answered
FROM active a JOIN settled s USING(queue_sha256)
"""

# Before 0287 (a database not yet upgraded, or a test schema without the table): the old recount.
POPULATION_RECOUNT = f"""
WITH active AS MATERIALIZED (
    SELECT q.*, n.name AS tag, c.kind AS cohort_kind, s.provenance_kind
    FROM tagger_review_current_set q
    JOIN tagger_review_set s ON s.queue_sha256=q.queue_sha256   -- what answering moves (review_refill's provenance kind)
    JOIN tag_name n ON n.tag_id=q.tag_id AND n.ord=0
    LEFT JOIN tagger_review_cohort c ON c.snapshot_sha256=q.snapshot_sha256
), catalog_members AS MATERIALIZED (
    SELECT m.queue_sha256, m.post_id, m.ordinal
    FROM active a JOIN tagger_review_set_member m USING (queue_sha256)
), settled AS MATERIALIZED (
    SELECT a.queue_sha256, count(*) AS total
    FROM active a JOIN catalog_members m USING (queue_sha256)
    LEFT JOIN tagger_review_member_answer answer
      ON answer.queue_sha256=m.queue_sha256 AND answer.post_id=m.post_id
    WHERE a.schema_version<>1 AND NOT a.adjudication
    GROUP BY a.queue_sha256 HAVING count(*)=count(answer.event_id)
), open_members AS MATERIALIZED (
    SELECT m.* FROM catalog_members m
    WHERE NOT EXISTS (SELECT 1 FROM settled s WHERE s.queue_sha256=m.queue_sha256)
), population_ids AS MATERIALIZED (
    SELECT DISTINCT post_id FROM open_members
), post_facts AS MATERIALIZED (
    -- visibility from the listing row (0218) and the learning exclusion set (0219), not re-derived here
    SELECT p.id, p.status,
           CASE WHEN l.post_id IS NOT NULL THEN l.hidden_only
                ELSE NOT ({post_visible_sql('p.id')}) END AS hidden,
           EXISTS (SELECT 1 FROM post_learning_exclusion x WHERE x.post_id=p.id) AS learning_excluded
    FROM population_ids ids JOIN post p ON p.id=ids.post_id
    LEFT JOIN post_listing l ON l.post_id=p.id
), members AS (
    SELECT a.*, m.post_id, m.ordinal, answer.decision, pin.state AS pin
    FROM active a JOIN open_members m USING (queue_sha256)
    JOIN post_facts p ON p.id=m.post_id
    LEFT JOIN tagger_review_member_answer answer ON answer.queue_sha256=m.queue_sha256 AND answer.post_id=m.post_id
    LEFT JOIN LATERAL (
        SELECT ppin.state FROM post_tag_pin ppin
        WHERE a.schema_version=1 AND ppin.post_id=m.post_id AND ppin.tag_id=a.tag_id LIMIT 1
    ) pin ON true
    WHERE NOT p.hidden
      AND (a.purpose NOT IN ('historical_label_recheck','training_support')
           OR a.adjudication
           OR (p.status='ok' AND NOT p.learning_excluded
               AND (answer.decision IS NOT NULL OR ({review_candidate("p.id", "a.tag")}
                    AND {member_ok("p.id", "a.tag", "a.purpose", "a.provenance_kind")}))))
)
SELECT queue_sha256, tag, purpose, schema_version, lane, review_kind, cohort_kind, provenance_kind, created_at, count(*) AS total,
       count(*) FILTER (WHERE CASE WHEN schema_version=1 THEN pin IN ('present','absent')
          WHEN adjudication THEN decision IN ('present','absent')
          ELSE decision IS NOT NULL END) AS answered
FROM members GROUP BY queue_sha256, tag, purpose, schema_version, lane, review_kind, cohort_kind, provenance_kind, created_at
UNION ALL
SELECT a.queue_sha256,a.tag,a.purpose,a.schema_version,a.lane,a.review_kind,a.cohort_kind,a.provenance_kind,
       a.created_at,s.total,s.total AS answered
FROM active a JOIN settled s USING(queue_sha256)
"""


async def population_sql(db) -> str:
    """POPULATION where the kept counts exist (0287), POPULATION_RECOUNT where they do not."""
    from sqlalchemy import text as _text
    kept = (await db.execute(_text("SELECT to_regclass('public.tagger_review_set_progress') IS NOT NULL"))).scalar()
    return POPULATION if kept else POPULATION_RECOUNT



UNBLOCKING = ("training_support", "historical_label_recheck")


def classify(row, blocked=()):
    purpose = row["purpose"]
    if row["tag"] in blocked and purpose in UNBLOCKING:
        # Answers here unblock a tag whose latest judgement stopped for missing labels.
        return -1, row["lane"] or "lifecycle", "学習を止めている"
    if row["cohort_kind"] == "base_switch":
        return 0, "lifecycle", "乗り換え比較"
    if row.get("provenance_kind") == "priority_boundary":
        # The owner's priority tags: the latest candidate's borderline images move its threshold.
        return 1, "lifecycle", "優先タグの境界"
    if row.get("provenance_kind") == "overassigned_recheck":
        # People removed this tag about as often as they kept it: answers correct what the tagger adds.
        return 2, "lifecycle", "付けすぎの確認"
    if purpose in ("candidate_evaluation", "production_precision", "fixed_evaluation"):
        return 1, "lifecycle", "公開前確認"
    if row["review_kind"] == "age_check":
        return 2, "age_check", "年齢確認"
    if purpose == "training_support":
        return 3, "lifecycle", "正例集め"
    if row["schema_version"] == 3:
        return 4, "lifecycle", "盲検"
    if row["lane"] == "lora_findings":
        return 6, "lora_findings", "誤り候補"
    return 5, "lifecycle", "再確認"


# Owner 2026-11-29: 「あと何枚判定することが目安なのか見える状態で作業したらストレス溜まりにくいかも」.
# "Needed" sets hold something back until answered (a stopped tag, a publication check, an age
# judgement, a base switch); the rest are routine refills that help but block nothing.
NEEDED_LABELS = frozenset({"学習を止めている", "乗り換え比較", "公開前確認", "年齢確認", "付けすぎの確認", "優先タグの境界"})


def goal(queues):
    """Images left in sets that block something, and in routine sets. A blocked tag's sets count as needed only up
    to what its labels still lack (q["needed"], see project); the rest of them is optional."""
    needed = sum(q.get("needed", q["remaining"]) for q in queues if q["label"] in NEEDED_LABELS)
    return {"needed_images": needed, "optional_images": sum(q["remaining"] for q in queues) - needed}


def project(rows, blocked=(), shortfall=None):
    """shortfall: {tag: images still needed before learning can start} for blocked tags (kuralead 2026-12-01: the
    owner's "needed" is what is missing, not every image of the set). Blocked tags closest to the floor first."""
    pending = []
    completed = Counter()
    for row in rows:
        total = row["total"]
        remaining = total - row["answered"]
        if remaining <= 0:
            completed[row["tag"], row["purpose"]] += 1
            continue
        priority, lane, label = classify(row, blocked)
        href = "/tagger-review/" + row["queue_sha256"]
        if row["schema_version"] == 1:
            href = "/api/tagger-dashboard/review-queues/" + row["queue_sha256"] + "/open"
        pending.append((priority, row["created_at"], dict(
            tag=row["tag"], purpose=row["purpose"], label=label, lane=lane,
            total=total, remaining=remaining, href=href,
        )))
    shortfall = shortfall or {}
    if shortfall:
        left = dict(shortfall)
        for _, _, q in sorted(pending, key=lambda item: (item[0], item[1], item[2]["tag"])):
            if q["label"] == "学習を止めている" and q["tag"] in left:
                q["needed"] = min(q["remaining"], left[q["tag"]])
                left[q["tag"]] -= q["needed"]
    pending.sort(key=lambda item: (item[0], shortfall.get(item[2]["tag"], 0) if item[0] == -1 else 0,
                                   item[1], item[2]["tag"]))
    return [item[2] for item in pending], [
        {"tag": tag, "purpose": purpose, "sets": sets}
        for (tag, purpose), sets in sorted(completed.items())
    ]


PRIORITY = """
    CASE WHEN tag = ANY(CAST(:blocked AS text[])) AND purpose IN ('training_support','historical_label_recheck') THEN -1
         WHEN cohort_kind='base_switch' THEN 0
         WHEN coalesce(CAST(:marks AS jsonb)->>queue_sha256, provenance_kind)='priority_boundary' THEN 1
         WHEN coalesce(CAST(:marks AS jsonb)->>queue_sha256, provenance_kind)='overassigned_recheck' THEN 2
         WHEN review_kind='prepublication' THEN 1
         WHEN review_kind='age_check' THEN 2
         WHEN review_kind='training_support' THEN 3
         WHEN schema_version=3 THEN 4
         WHEN lane='lora_findings' THEN 6 ELSE 5 END
"""


async def population(db):
    from api.tagger_core import review_kind_marks
    return review_kind_marks.apply((await db.execute(text(
        "SELECT * FROM (" + await population_sql(db) + ") counts ORDER BY created_at DESC, queue_sha256"
    ))).mappings().all())


async def first_pending(db, blocked=()):
    from api.tagger_core import review_kind_marks
    marks = review_kind_marks.load()
    rows = (await db.execute(text(f"""
        SELECT *, count(*) OVER () AS pending_total FROM ({await population_sql(db)}) counts
        WHERE answered < total ORDER BY {PRIORITY}, created_at, tag, queue_sha256 LIMIT 10
    """), {"blocked": list(blocked), "marks": json.dumps(marks)})).mappings().all()
    return review_kind_marks.apply(rows, marks)


async def history(db, *, offset, limit):
    return (await db.execute(text(f"""
        WITH completed AS MATERIALIZED (
            SELECT queue_sha256, tag, purpose, total, created_at, schema_version
            FROM ({await population_sql(db)}) counts WHERE total=answered
        ), page AS (
            SELECT tag,purpose,total,created_at,queue_sha256,
                   CASE WHEN schema_version>1 THEN '/tagger-review/'||queue_sha256||'?at=0' END AS href
            FROM completed ORDER BY created_at DESC,queue_sha256 OFFSET :offset LIMIT :limit
        )
        SELECT (SELECT count(*) FROM completed) AS total,
               coalesce((SELECT jsonb_agg(to_jsonb(p)-'queue_sha256' ORDER BY created_at DESC,queue_sha256) FROM page p),
                        '[]'::jsonb) AS results
    """), {"offset": offset, "limit": limit})).mappings().one()
