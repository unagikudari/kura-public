"""Refill the dashboard with small, media-bound rechecks of prior human labels."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from sqlalchemy import text

from api import site_rules
from api.errors import KuraError
from api.tagger_core.config import NON_TRAINABLE_TAGS
from api.tagger_core.label_identity import evaluation_audit_ids
from api.tagger_core.post_exclusion import not_excluded, training_label_in
from api.tagger_core.review_censor_variants import review_candidate
from api.tagger_core.plausibility import cue_values, plausible_id
from api.services.human_review import digest, rendition_hash, reviewable_post_ids
from api.services.review_adjudication import awaiting_resolution, disagreements, is_adjudication, media_is_current, request
from api.services.review_queues import parse_queues, read_legacy_lora_refs, review_lanes
from api.services.review_set_registry import available, import_sets, legacy_lora_refs, load
from api.tagger_core.paired_review import JOINT_REVIEW_PAIR, is_paired_review

# owner 2026-11-29: the review screen ran dry with 5 open tags at a time.
TARGET_TAGS = 10
# A tag just answered does not come straight back (owner 2026-11-29: the same eight tags were re-made
# every two minutes). A stopped tag that still lacks labels is exempt: its next set is the point.
COOLDOWN_S = 6 * 3600
NEEDED_SOURCES = ("registration", "overassigned", "need")
REVIEW_BATCH_SIZE = 12
# the lead 12-06 (docs/notes/review-need.md): a tag whose labels sit in one group is not skipped; each set takes at most
# this many images from one group (post_work.group_id — the grouping the held-out split uses), and a tag is skipped only
# when its candidate images span fewer than MIN_GROUPS groups (answers there could not split it).
PER_GROUP = 2
MIN_GROUPS = 3
GROUPS_OF = "SELECT post_id, group_id FROM post_work WHERE post_id = ANY(:ids)"
NO_NEED = ("(SELECT NULL::int AS tag_id, NULL::text AS tag, NULL::text AS need, NULL::int AS deficit, "
           "NULL::text AS source_reason, false AS described WHERE false)")


async def spread_types(db, tag_id, images):
    """The type spread for one tag's ordered candidate images (docs/notes/review-type-spread.md)."""
    if not images:
        return images
    cfg = dict((await db.execute(text(
        "SELECT key, value FROM tagger_config WHERE key LIKE 'review_type_%'"))).all())
    ids = [i["post_id"] for i in images]
    rows = (await db.execute(text(TYPE_COUNTS), {"ids": ids, "tag_id": tag_id})).all()
    catalog = (await db.execute(text("SELECT reltuples::bigint FROM pg_class WHERE oid = 'public.post'::regclass"))).scalar()
    types = find_types(rows, len(ids), catalog or 0, min_lift=float(cfg.get("review_type_min_lift", TYPE_MIN_LIFT)),
                       min_images=int(cfg.get("review_type_min_images", TYPE_MIN_IMAGES)),
                       most=int(cfg.get("review_type_max", TYPE_MAX)))
    if not types:
        return images
    answers = (await db.execute(text(TYPE_ANSWERS), {"tag_id": tag_id})).all()
    answered = [pid for pid, _ in answers]
    post_types = {}
    for pid, tid, _ in rows:
        if tid in types:
            post_types.setdefault(pid, set()).add(tid)
    for pid, tid in (await db.execute(text(
            "SELECT post_id, tag_id FROM post_tag WHERE post_id = ANY(:ids) AND tag_id = ANY(:types)"),
            {"ids": answered, "types": list(types)})).all():
        post_types.setdefault(pid, set()).add(tid)
    saturated = enough_negatives(answers, post_types, types, enough=int(cfg.get("review_type_enough_negatives",
                                                                             TYPE_ENOUGH)))
    return spread_by_type(images, post_types, types, saturated,
                          per_type=int(cfg.get("review_type_per_set", TYPE_PER_SET)))


async def candidates_sql(db):
    """CANDIDATES, or — on a schema before 0277 (a database not yet upgraded) — CANDIDATES with no recorded needs."""
    if (await db.execute(text("SELECT to_regclass('public.tagger_review_need') IS NOT NULL"))).scalar():
        return CANDIDATES
    import re
    return re.sub(r"\btagger_review_need\b(?= (need|need_order)\b)", NO_NEED, CANDIDATES)


# the lead 12-06 (docs/notes/review-type-spread.md; owner 「いま bestiality の判定にきているのは pokemon のモンジャラか tentacles
# ばかりだ」): a "type" is a co-occurring tag the candidate images carry far more often than the catalog does; a set takes at
# most TYPE_PER_SET images of one type, and a type the owner answered "absent" TYPE_ENOUGH times running for this tag goes to
# the back (enough negatives of it), never out. Defaults; tagger_config review_type_* overrides them.
TYPE_MIN_LIFT = 5.0
TYPE_MIN_IMAGES = 3
TYPE_MAX = 8
TYPE_PER_SET = 2
TYPE_ENOUGH = 5
TYPE_COUNTS = """
SELECT pt.post_id, pt.tag_id, t.post_count FROM post_tag pt JOIN tag t ON t.id = pt.tag_id
JOIN tag_category k ON k.id = t.category_id
WHERE pt.post_id = ANY(:ids) AND pt.tag_id <> :tag_id AND k.name NOT IN ('meta', 'artist') AND t.post_count > 0"""
TYPE_ANSWERS = """
SELECT e.post_id, e.decision FROM tagger_human_review_event e JOIN tagger_review_set s USING (queue_sha256)
WHERE s.tag_id = :tag_id AND e.decision IN ('present', 'absent') ORDER BY e.id DESC LIMIT 300"""


def find_types(post_tags, n_images, catalog_posts, *, min_lift=TYPE_MIN_LIFT, min_images=TYPE_MIN_IMAGES,
               most=TYPE_MAX):
    """{tag_id: lift} — tags on at least min_images of the n_images candidates, min_lift times more often than in the
    catalog. post_tags: [(post_id, tag_id, tag_post_count)]."""
    seen, size = {}, {}
    for _pid, tid, count in post_tags:
        seen[tid] = seen.get(tid, 0) + 1
        size[tid] = count
    out = {}
    for tid, k in seen.items():
        if k < min_images or not n_images or not catalog_posts:
            continue
        lift = (k / n_images) / (size[tid] / catalog_posts)
        if lift >= min_lift:
            out[tid] = lift
    return dict(sorted(out.items(), key=lambda x: -x[1])[:most])


def enough_negatives(answers, post_types, types, *, enough=TYPE_ENOUGH):
    """Types whose newest answers (newest first) on images carrying them are `enough` absents in a row."""
    out = set()
    for tid in types:
        streak = 0
        for pid, decision in answers:
            if tid not in post_types.get(pid, ()):
                continue
            if decision != "absent":
                break
            streak += 1
            if streak >= enough:
                out.add(tid)
                break
    return out


def spread_by_type(images, post_types, types, saturated, *, per_type=TYPE_PER_SET):
    """images in order, at most per_type per type; images of a saturated type move behind the rest."""
    fresh = [i for i in images if not (post_types.get(i["post_id"], set()) & saturated)]
    late = [i for i in images if post_types.get(i["post_id"], set()) & saturated]
    count = {}
    out = []
    for image in fresh + late:
        mine = post_types.get(image["post_id"], set()) & set(types)
        if any(count.get(t, 0) >= per_type for t in mine):
            continue
        for t in mine:
            count[t] = count.get(t, 0) + 1
        out.append(image)
    return out


def spread_by_group(images, groups, *, per_group=PER_GROUP):
    """images in order, at most per_group from one group (a post without a group is its own group)."""
    seen = {}
    out = []
    for image in images:
        g = groups.get(image["post_id"], ("post", image["post_id"]))
        if seen.get(g, 0) >= per_group:
            continue
        seen[g] = seen.get(g, 0) + 1
        out.append(image)
    return out


CANDIDATES = """
WITH latest AS (
    SELECT DISTINCT ON (tag_id) id, tag_id, tag, status, rejected_reason, lifecycle_event_id
    FROM tagger_registration_request
    ORDER BY tag_id, requested_at DESC, id DESC
), last_requested AS (
    SELECT tag_id, max(created_at) AS requested_at
    FROM tagger_review_set
    WHERE purpose IN ('historical_label_recheck','training_support')
    GROUP BY tag_id
)
SELECT candidates.*, last_requested.requested_at AS last_requested_at, c.name AS category FROM (
    -- owner 2026-11-29 「割り当てすぎている可能性のあるタグをチェックさせるだけでもいい」: tags whose machine
    -- assignments people removed at least as often as they kept come first (images the tagger still tags).
    -- The over-assigned tags themselves are OVERASSIGNED below, read at most every OVERASSIGNED_CACHE_S.
    SELECT 'overassigned' AS source, o.tag_id AS id, o.tag_id, n.name AS tag, 1 AS priority,
           NULL AS rejected_reason, NULL::bigint AS group_event
    FROM unnest(CAST(:overassigned AS int[])) AS o(tag_id) JOIN tag_name n ON n.tag_id=o.tag_id AND n.ord=0
    UNION ALL
    -- the lead 12-06 (docs/notes/review-need.md): the tags whose learning waits for human answers come first, read from
    -- where the reconciler recorded the shortage (tagger_review_need, 0277) — not from the wording of a refusal.
    -- A tag with a refused registration keeps that row (its group split and support deficits read from it) ...
    SELECT 'registration' AS source, l.id, l.tag_id, l.tag, 0 AS priority, l.rejected_reason,
           CASE WHEN need.need = 'split' THEN l.lifecycle_event_id END AS group_event
    FROM latest l JOIN tagger_review_need need ON need.tag_id = l.tag_id AND need.described
                                                  AND need.need <> 'recall'   -- a threshold, not images (#62)
    WHERE l.status = 'rejected'
    UNION ALL
    -- ... a tag never registered (short of positives before its first training) comes from the shortage alone
    SELECT 'need' AS source, need.tag_id, need.tag_id, need.tag, 0 AS priority, NULL, NULL::bigint
    FROM tagger_review_need need
    WHERE need.described AND need.need <> 'recall' AND NOT EXISTS (SELECT 1 FROM latest l WHERE l.tag_id = need.tag_id AND l.status = 'rejected')
      -- a found error (0284) is asked about on the posts that found it: found_error_rechecks
      AND left(need.source_reason, 12) <> 'found_error:'
    UNION ALL
    SELECT DISTINCT ON (n.tag_id) 'open_candidate', n.tag_id, n.tag_id, n.name, 2, NULL, NULL
    FROM tagger_head_candidate h
    JOIN tag_name n ON n.name=h.tag AND n.ord=0
    WHERE h.status='candidate'
      AND (SELECT count(DISTINCT g.verdict) FROM tagger_gt_label g
           WHERE g.tag_id=n.tag_id AND g.derived_from='human_correction'
             AND g.verdict IN ('positive','negative'))=2
    UNION ALL
    SELECT 'historical_labels', n.tag_id, n.tag_id, n.name, 3, NULL, NULL
    FROM tagger_gt_label g JOIN tag_name n ON n.tag_id=g.tag_id AND n.ord=0
    WHERE g.derived_from='human_correction' AND g.verdict IN ('positive','negative')
    GROUP BY n.tag_id,n.name
    HAVING count(DISTINCT g.verdict)=2
) AS candidates
LEFT JOIN last_requested USING (tag_id)
LEFT JOIN tagger_review_need need_order ON need_order.tag_id = candidates.tag_id
JOIN tag t ON t.id=candidates.tag_id
JOIN tag_category c ON c.id=t.category_id
-- owner 2026-11-29 「必要な分は完了・以降は任意 の状態になったら、以降は別のタグがサジェストされるべき」: what an
-- answer moves comes first — a tag whose learning is stopped, then over-assigned tags, then routine rechecks.
-- kuralead 2026-12-04 (owner 「重要なのはシチュエーションなどではないか」): acts and situations first, characters last.
-- the lead 12-06: among those waiting for answers, the fewest answers that unblock learning first.
ORDER BY candidates.priority, need_order.deficit NULLS LAST, CASE c.name WHEN 'sex_act' THEN 0 WHEN 'general' THEN 1 WHEN 'character' THEN 3 ELSE 2 END,
         last_requested.requested_at NULLS FIRST, candidates.id DESC
"""

# Tags whose machine assignments people removed at least as often as they kept (at least 10 removals), from the kept
# pin counts (tag_pin_count, 0258 — post_tag_pin's trigger keeps them; tagger_pin_count_drift checks them daily). The
# lead 12-07: counting every pin against the tag audit here took 2.7 s idle and 12.5 s under load, 20 times a day —
# the same 37 tags as this one-row-per-tag read (34 ms).
OVERASSIGNED = """
SELECT tag_id FROM tag_pin_count WHERE machine_absent >= 10 AND machine_absent >= machine_present
"""
OVERASSIGNED_CACHE_S = 3600


async def overassigned_tags(db, *, now=None):
    import os
    import time
    from pathlib import Path

    now = time.time() if now is None else now
    cache = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger" / "review-overassigned.json"
    try:
        doc = json.loads(cache.read_text())
        if now - doc["at"] < OVERASSIGNED_CACHE_S:
            return [int(x) for x in doc["tag_ids"]]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    ids = [int(r[0]) for r in (await db.execute(text(OVERASSIGNED))).all()]
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"at": now, "tag_ids": ids}))
        os.replace(tmp, cache)
    except OSError:
        pass
    return ids


SUPPORT_DEFICITS = f"""
WITH floors AS (
    SELECT sum(ceil(value::numeric)) FILTER (
              WHERE key IN ('min_gt_positive','min_val_pos_support'))::int AS positive,
           sum(ceil(value::numeric)) FILTER (
              WHERE key IN ('min_gt_negative','min_held_out_samples'))::int AS negative
    FROM tagger_config
    WHERE key IN ('min_gt_positive','min_val_pos_support','min_gt_negative','min_held_out_samples')
    HAVING count(*)=4 AND min(value::numeric)>0
), labels AS (
    SELECT count(*) FILTER (WHERE g.verdict='positive') AS positive,
           count(*) FILTER (WHERE g.verdict='negative') AS negative
    FROM tagger_gt_label g
    WHERE g.tag_id=:tag_id AND g.derived_from='human_correction' AND {training_label_in('g')}
)
SELECT greatest(0,floors.positive-labels.positive) AS positive,
       greatest(0,floors.negative-labels.negative) AS negative
FROM floors CROSS JOIN labels
"""


async def short_of_positives(db, row):
    """The tag's latest learning stopped short of human labels and the positive side is what is missing."""
    split_shortage, _ = support_trigger(row.get("rejected_reason"))
    if not split_shortage:
        return False
    support = (await db.execute(text(SUPPORT_DEFICITS), {"tag_id": row["tag_id"],
                                                       "evaluation_audits": await evaluation_audit_ids(db)})).mappings().one_or_none()
    return bool(support and support["positive"] > 0)


def support_trigger(reason):
    tokens = (reason or "").replace(":", " ").replace(",", " ").split()
    return ("insufficient_human_split_support" in tokens, "prediction_support" in tokens)


def support_order(samples, deficits):
    """Favor the requested hypothesis while preserving both classes if needed."""
    positive = [sample for sample in samples if sample["tagged"]]
    negative = [sample for sample in samples if not sample["tagged"]]
    if not deficits["positive"]:
        return negative
    if not deficits["negative"]:
        return positive
    first, second = (positive, negative) if deficits["positive"] >= deficits["negative"] else (negative, positive)
    ordered = []
    for i in range(max(len(first), len(second))):
        if i < len(first):
            ordered.append(first[i])
        if i < len(second):
            ordered.append(second[i])
    return ordered


def support_documents(tag, frame, observed, provenance):
    predecessor = {
        "schema": "human-review-set/1", "tag": tag, "purpose": "training_support",
        "frame_sha256": frame, "model_sha256": None,
        "post_ids": [post for post, _, _ in observed],
    }
    explicit = dict(
        predecessor, schema="human-review-set/2",
        media_sha256={str(post): sha for post, sha, _ in observed},
        source_provenance={
            "kind": "frozen_training_support", "artifact_sha256": provenance,
            "supersedes_queue_sha256": digest(predecessor),
        },
    )
    return predecessor, explicit


EXAMPLES = f"""
WITH neighbors AS (
    SELECT CASE WHEN a_tag_id=:tag_id THEN b_tag_id ELSE a_tag_id END AS tag_id
    FROM tag_relation WHERE (a_tag_id=:tag_id OR b_tag_id=:tag_id)
      AND kind IN ('related','exclusive')
    ORDER BY (kind='exclusive') DESC, tag_id LIMIT 8
), excluded AS MATERIALIZED (
    SELECT post_id FROM tagger_gt_label WHERE tag_id=:tag_id
    UNION
    SELECT post_id FROM post_tag_pin WHERE tag_id=:tag_id
    UNION
    SELECT m.post_id
    FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256)
    WHERE q.tag_id=:tag_id
), tagged_posts AS MATERIALIZED (
    SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id=pt.post_id
     WHERE pt.tag_id=:tag_id AND p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', '(SELECT name FROM tag_name WHERE tag_id=:tag_id AND ord=0)')}
       AND pt.post_id NOT IN (SELECT post_id FROM excluded)
       AND pt.post_id IN (SELECT d.post_id FROM post_tag d WHERE d.tag_id=:tag_id ORDER BY md5(d.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 4000)
     ORDER BY md5(pt.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 400
), neighbor_posts AS MATERIALIZED (
    SELECT DISTINCT sample.post_id FROM neighbors n
    CROSS JOIN LATERAL (
        SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id=pt.post_id
        WHERE pt.tag_id=n.tag_id AND p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', '(SELECT name FROM tag_name WHERE tag_id=:tag_id AND ord=0)')}
          AND pt.post_id NOT IN (SELECT post_id FROM excluded)
          AND pt.post_id IN (SELECT d.post_id FROM post_tag d WHERE d.tag_id=n.tag_id ORDER BY md5(d.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 2500)
        ORDER BY md5(pt.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 250
    ) sample
), context_posts AS MATERIALIZED (
    -- Images without the tag that carry one of its cue tags (tagger/review_cues.json): where a "no" is a real
    -- question. Until 2026-12-02 this took the newest images of the tags seen most with this one (1girl, breasts,
    -- blush …): unrelated negatives, and always one artist's newest block (Furutazz) — owner principle 2026-12-02.
    SELECT DISTINCT sample.post_id FROM (SELECT DISTINCT cn.tag_id FROM ({cue_values()}) AS cv(tag, cue)
                                          JOIN tag_name cn ON cn.name=cv.cue
                                          WHERE cv.tag IN (SELECT name FROM tag_name WHERE tag_id=:tag_id)) ct
    CROSS JOIN LATERAL (
        SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id=pt.post_id
        WHERE pt.tag_id=ct.tag_id AND p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', '(SELECT name FROM tag_name WHERE tag_id=:tag_id AND ord=0)')}
          AND pt.post_id NOT IN (SELECT post_id FROM excluded)
          AND NOT EXISTS (SELECT 1 FROM post_tag known WHERE known.post_id=pt.post_id AND known.tag_id=:tag_id)
          AND pt.post_id IN (SELECT d.post_id FROM post_tag d WHERE d.tag_id=ct.tag_id ORDER BY md5(d.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 1500)
        ORDER BY md5(pt.post_id::text || CAST(:tag_id AS text) || current_date::text) LIMIT 120
    ) sample
), pool AS MATERIALIZED (
    SELECT post_id FROM tagged_posts
    UNION
    SELECT post_id FROM neighbor_posts
    UNION
    SELECT post_id FROM context_posts
    -- kuralead 2026-12-04 (owner: 「髪色も何も合致しておらず、かつタガーが降っていないキャラが選ばれる」): no "same series"
    -- draw for a character. It took posts of any copyright seen once with the character (lucoa_(maidragon) drew One
    -- Piece's Nami: 4 posts carried both); 86 of 96 answers on the last 8 character sets were absent, all from it.
), eligible AS (
    SELECT post_id,
           EXISTS (SELECT 1 FROM post_tag pt WHERE pt.tag_id=:tag_id AND pt.post_id=pool.post_id) AS tagged
    FROM pool
    -- owner 2026-12-02: only posts where the tag plausibly applies (api/tagger_core/plausibility.py)
    WHERE {plausible_id('pool.post_id', ':tag_id')}
), authored AS (
    -- the author of a post: a gallery site's leading [artist] in its pool name (one artist, many galleries),
    -- else the pool (a creator's pool), else the post itself (kuralead 2026-12-02: no artist tag yet)
    SELECT e.post_id, e.tagged, md5(e.post_id::text || CAST(:tag_id AS text) || current_date::text) AS draw,
           coalesce((SELECT coalesce(min(lower(substring(pn.name from '^\\[([^]]+)\\]')))
                                         FILTER (WHERE u.url ~ :gallery_pat),
                                     'pool:' || min(pp.pool_id))
                     FROM pool_post pp JOIN pool_name pn ON pn.pool_id=pp.pool_id
                     LEFT JOIN pool_url u ON u.pool_id=pp.pool_id AND u.is_primary
                     WHERE pp.post_id=e.post_id AND coalesce(u.url, '') !~ '^manual:pool/'
                     HAVING count(*) > 0), 'post:' || e.post_id) AS author
    FROM eligible e
), capped AS (
    -- at most one image per author in each half (tagged / not tagged) of a set's pool: no single artist's
    -- unreviewed block fills the sets (Furutazz 7,219 posts, Chisato 79 galleries / 8,899)
    SELECT post_id, tagged, draw FROM (
        SELECT a.*, row_number() OVER (PARTITION BY tagged, author ORDER BY draw) AS per_author FROM authored a
    ) x WHERE per_author <= 1
), ranked AS (
    SELECT post_id, tagged, row_number() OVER (PARTITION BY tagged ORDER BY draw) AS sample_rank
    FROM capped
)
SELECT s.post_id,s.tagged,
       encode(CASE WHEN p.media_location='pg' AND octet_length(p.data)<=16777216
                   THEN sha256(p.data) END,'hex') AS inline_sha,
       o.sha256 AS rendition_sha,o.mime,o.byte_size
FROM ranked s JOIN post p ON p.id=s.post_id
LEFT JOIN post_rendition r ON r.post_id=s.post_id AND r.kind='view'
LEFT JOIN rendition_object o ON o.sha256=r.sha256
-- kuralead 2026-12-04 (owner 「notを積むだけの作業になっていた」): an untagged image reaches a set only through a
-- neighbour or cue tag, and those were absent in every answer since 12-02 — at most :untagged per set.
WHERE s.sample_rank <= CASE WHEN s.tagged THEN CAST(:limit AS int) ELSE least(CAST(:limit AS int), CAST(:untagged AS int)) END
ORDER BY s.sample_rank,s.tagged,s.post_id
"""


GROUP_EXAMPLES = f"""
WITH grouped AS MATERIALIZED (
    SELECT * FROM unnest(CAST(:posts AS bigint[]), CAST(:groups AS integer[])) AS g(post_id, number)
), reviewed AS MATERIALIZED (
    SELECT DISTINCT g.number FROM grouped g
    WHERE EXISTS (SELECT 1 FROM tagger_gt_label x WHERE x.tag_id=:tag_id AND x.post_id=g.post_id)
       OR EXISTS (SELECT 1 FROM post_tag_pin x WHERE x.tag_id=:tag_id AND x.post_id=g.post_id)
       OR EXISTS (
          SELECT 1 FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256)
          WHERE q.tag_id=:tag_id AND m.post_id=g.post_id
      )
), candidates AS (
    SELECT DISTINCT ON (g.number) p.id AS post_id, g.number
    FROM grouped g
    JOIN post p ON p.id=g.post_id
    JOIN post_tag pt ON pt.tag_id=:tag_id AND pt.post_id=p.id
    WHERE p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', '(SELECT name FROM tag_name WHERE tag_id=:tag_id AND ord=0)')}
      AND NOT EXISTS (SELECT 1 FROM reviewed r WHERE r.number=g.number)
    ORDER BY g.number,p.id DESC
    LIMIT :limit
)
SELECT s.post_id,true AS tagged,
       encode(CASE WHEN p.media_location='pg' AND octet_length(p.data)<=16777216
                   THEN sha256(p.data) END,'hex') AS inline_sha,
       o.sha256 AS rendition_sha,o.mime,o.byte_size
FROM candidates s JOIN post p ON p.id=s.post_id
LEFT JOIN post_rendition r ON r.post_id=s.post_id AND r.kind='view'
LEFT JOIN rendition_object o ON o.sha256=r.sha256
ORDER BY s.number
"""


DOMINANT_SHARE = 0.6
CLASS_FLOOR = {"positive": 20, "negative": 50}


def connected_groups(nodes, edges):
    """{node: its group's smallest node} — the connected groups of the snapshot's graph (union-find). The learning
    side has the same in tagger/dedicated_protocol.py; the core keeps its own because it never imports the tagger
    package (release gate G7). An edge to a node not in the graph means the snapshot is broken: ValueError."""
    parent = {i: i for i in nodes}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in edges:
        if a not in parent or b not in parent:
            raise ValueError(f"graph edge has absent endpoint: {a},{b}")
        a, b = root(a), root(b)
        if a != b:
            parent[max(a, b)] = min(a, b)
    return {i: root(i) for i in parent}


def one_group_dominates(tag, event):
    """kuralead 2026-12-02 (owner: 「dildo riding や object insertion の判定に疲れてきた」): a tag held as
    whole_group_split_unavailable whose labels of one class already pass the floor but sit mostly in one connected
    group (dildo_riding: 179 of 198 negatives, one creator's 16 works) cannot be split by answering more — the group
    goes to one side whole. Asking its sets spends the owner's time for nothing; None when it is not that case, else
    {class: (in the largest group, total)}."""
    from collections import Counter
    from api.tagger_core.learning_artifacts import job_root
    try:
        doc = json.loads((job_root(tag, event) / "snapshot.json").read_text())
    except (OSError, ValueError):
        return None
    if doc.get("status") == "prepared":
        return None
    try:
        groups = connected_groups(doc["graph_nodes"], doc["graph_edges"])
    except (KeyError, ValueError):
        return None
    found = {}
    for verdict, floor in CLASS_FLOOR.items():
        sizes = Counter(groups.get(r["id"], r["id"]) for r in doc["gt"]
                        if r["derived_from"] == "human_correction" and r["verdict"] == verdict)
        total = sum(sizes.values())
        top = max(sizes.values(), default=0)
        if total >= floor and top >= DOMINANT_SHARE * total:
            found[verdict] = (top, total)
    return found or None


async def group_examples(db, row):
    from api.tagger_core.learning_artifacts import ProtocolError, job_root, read_verified

    event = row["group_event"]
    path = job_root(row["tag"], event) / "review-groups.json"
    try:
        index = read_verified(path, "tagger-review-groups/1")
    except (OSError, ValueError, ProtocolError):
        return []
    if index["tag"] != row["tag"] or index["event"] != event:
        return []
    posts, groups = [], []
    for number, members in enumerate(index["groups"]):
        posts.extend(members)
        groups.extend([number] * len(members))
    result = await db.execute(text(GROUP_EXAMPLES), {
        "tag_id": row["tag_id"], "posts": posts, "groups": groups, "limit": REVIEW_BATCH_SIZE // 2,
    })
    return result.mappings().all()


BOUNDARY_ELIGIBLE = f"""
SELECT v.post_id FROM unnest(CAST(:ids AS bigint[])) AS v(post_id)
JOIN post p ON p.id=v.post_id
WHERE p.status='ok' AND p.type='image' AND {not_excluded('p.id')}
  AND {review_candidate('p.id', ':tag')}
  AND NOT EXISTS (SELECT 1 FROM tagger_gt_label g WHERE g.tag_id=:tag_id AND g.post_id=v.post_id)
  AND NOT EXISTS (SELECT 1 FROM post_tag_pin x WHERE x.tag_id=:tag_id AND x.post_id=v.post_id)
  AND NOT EXISTS (SELECT 1 FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256)
                  WHERE q.tag_id=:tag_id AND m.post_id=v.post_id)
"""

BOUNDARY_MEDIA = """
SELECT p.id AS post_id,
       encode(CASE WHEN p.media_location='pg' AND octet_length(p.data)<=16777216 THEN sha256(p.data) END,'hex') AS inline_sha,
       o.sha256 AS rendition_sha, o.mime, o.byte_size
FROM post p LEFT JOIN post_rendition r ON r.post_id=p.id AND r.kind='view'
LEFT JOIN rendition_object o ON o.sha256=r.sha256
WHERE p.id=ANY(:ids)
"""


def latest_scores(tag, events):
    """The newest production scores primary received for this tag's candidates (received/production-scores.json)."""
    from api.tagger_core.learning_artifacts import ProtocolError, job_root, read_verified

    for event in events:
        path = job_root(tag, event) / "received" / "production-scores.json"
        try:
            doc = read_verified(path, "dedicated-production-scores/1")
        except (OSError, ValueError, ProtocolError):
            continue
        if doc.get("tag") == tag:
            return event, doc
    return None, None


def boundary_order(scores, threshold, limit):
    """Closest to the threshold first, alternating the predicted-present side (likely false positives)
    and the predicted-absent side (likely misses)."""
    above = sorted((s - threshold, pid) for pid, s in scores if s >= threshold)
    below = sorted((threshold - s, pid) for pid, s in scores if s < threshold)
    out = []
    for i in range(max(len(above), len(below))):
        for side in (above, below):
            if i < len(side):
                out.append(side[i][1])
    return out[:limit]


async def observe(db, order):
    """[(post_id, displayed media sha256)] of the first REVIEW_BATCH_SIZE images in ``order`` whose media can be bound."""
    media = {r["post_id"]: r for r in (await db.execute(text(BOUNDARY_MEDIA), {"ids": order})).mappings().all()}
    observed = []
    for pid in order:
        image = media.get(pid)
        if image is None or (image["byte_size"] or 0) > 16 * 1024 * 1024:
            continue
        try:
            sha = (await asyncio.wait_for(asyncio.to_thread(rendition_hash, image["rendition_sha"], image["mime"]), 8)
                   if image["rendition_sha"] is not None else None)
        except (KuraError, TimeoutError):
            continue
        sha = sha or image["inline_sha"]
        if sha:
            observed.append((pid, sha))
            if len(observed) == REVIEW_BATCH_SIZE:
                break
    return observed


# The registry's database function (tagger_register_review_set, owned by kura_reconciler) admits only
# 'historical_human_training' for a historical recheck. The refill's own kinds below were written 11-29/30 but the
# function was never widened, so every refill import failed (review_provenance_invalid) from 11-30 20:28 and no
# new set reached the owner. Until the owner-run upgrade widens the function (bundled with the age-check
# capacity migration), the sets are registered under the admitted kind: answers are the same plain labels; the
# catalog only stops counting them as "needed". Flip to True in the migration that widens the function.
DB_ADMITS_RECHECK_KINDS = True   # widened by the age_check_review_capacity migration


def recheck_kind(kind):
    return kind if DB_ADMITS_RECHECK_KINDS else "historical_human_training"


async def priority_boundary(db, open_tags, held, limit):
    """kuralead 2026-11-29: the owner's priority tags (no_humans, smegma) get a set of their latest
    candidate's borderline images — the ones an answer moves the boundary with — once per new
    candidate, at most every COOLDOWN_S. Answers are ordinary labels (historical_label_recheck), not a
    fixed evaluation set."""
    try:
        from api.tagger_core.learning_priority import read_priority
        priority = read_priority()
    except Exception:
        return []
    made = []
    for tag in priority:
        if len(made) >= limit or tag in open_tags or tag in held:
            continue
        row = (await db.execute(text("SELECT tag_id FROM tag_name WHERE name=:t AND ord=0"), {"t": tag})).first()
        if row is None:
            continue
        tag_id = row[0]
        events = (await db.execute(text(
            "SELECT id FROM tagger_lifecycle_event WHERE tag=:t AND to_stage='training' ORDER BY occurred_at DESC LIMIT 12"),
            {"t": tag})).scalars().all()
        event, scores = latest_scores(tag, events)
        if scores is None:
            continue
        # Once per candidate (its scores), and not again within the cooldown.
        already = (await db.execute(text(
            "SELECT 1 FROM tagger_review_set WHERE tag_id=:id AND (artifact_sha256=:sha"
            " OR (provenance_kind='priority_boundary' AND created_at > now() - make_interval(secs => :cool))) LIMIT 1"),
            {"id": tag_id, "sha": scores["sha256"], "cool": COOLDOWN_S})).first()
        if already is not None:
            continue
        values = [(int(pid), float(s)) for pid, s in scores["scores"]]
        eligible = set((await db.execute(text(BOUNDARY_ELIGIBLE), {
            "ids": [pid for pid, _ in values], "tag": tag, "tag_id": tag_id})).scalars().all())
        order = boundary_order([(pid, s) for pid, s in values if pid in eligible], float(scores["threshold"]),
                               REVIEW_BATCH_SIZE * 3)
        tagged = set((await db.execute(text("SELECT post_id FROM post_tag WHERE tag_id=:id AND post_id=ANY(:ids)"),
                                       {"id": tag_id, "ids": order})).scalars().all())
        order = cap_untagged(order, tagged, (await route_caps(db))["untagged_boundary"])   # ③④
        observed = await observe(db, order)
        if not observed:
            continue
        document = {
            "schema": "human-review-set/2", "tag": tag, "purpose": "historical_label_recheck",
            "frame_sha256": digest({"kind": "priority_boundary", "tag": tag, "scores": scores["sha256"],
                                    "images": observed}),
            "model_sha256": None,
            "post_ids": [pid for pid, _ in observed],
            "media_sha256": {str(pid): sha for pid, sha in observed},
            "source_provenance": {"kind": recheck_kind("priority_boundary"), "artifact_sha256": scores["sha256"]},
        }
        made.append((tag, document, event))
    return made


def read_checks(path=None) -> dict:
    """{tag: check} from tagger/overassignment_checks.json; a missing or unreadable file declares nothing."""
    from pathlib import Path

    path = Path(path or Path(__file__).resolve().parents[2] / "tagger" / "overassignment_checks.json")
    try:
        checks = json.loads(path.read_text())["checks"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return checks if isinstance(checks, dict) else {}


STRATUM = f"""
WITH asked AS MATERIALIZED (
    SELECT post_id FROM tagger_gt_label WHERE tag_id=:tag_id
    UNION
    SELECT post_id FROM post_tag_pin WHERE tag_id=:tag_id
    UNION
    SELECT m.post_id FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256)
    WHERE q.tag_id=:tag_id
), slice AS MATERIALIZED (
    SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id=pt.post_id
    WHERE pt.tag_id=:tag_id AND p.status='ok' AND p.type='image' AND {not_excluded('p.id')}
      AND EXISTS (SELECT 1 FROM post_tag x JOIN tag_name n ON n.tag_id=x.tag_id
                  WHERE x.post_id=pt.post_id AND n.name=ANY(CAST(:any AS text[])))
      AND NOT EXISTS (SELECT 1 FROM post_tag x JOIN tag_name n ON n.tag_id=x.tag_id
                      WHERE x.post_id=pt.post_id AND n.name=ANY(CAST(:none AS text[])))
)
SELECT (SELECT count(*) FROM slice WHERE post_id IN (SELECT post_id FROM asked)) AS asked,
       ARRAY(SELECT s.post_id FROM slice s
             WHERE s.post_id NOT IN (SELECT post_id FROM asked) AND {review_candidate('s.post_id', ':tag')}
             ORDER BY s.post_id DESC LIMIT :limit) AS fresh
"""


EXAMPLES_UNASKED = """
SELECT v.post_id FROM unnest(CAST(:ids AS bigint[])) WITH ORDINALITY AS v(post_id, ord)
JOIN post p ON p.id=v.post_id AND p.status='ok' AND p.type='image'
WHERE NOT EXISTS (SELECT 1 FROM tagger_gt_label g WHERE g.tag_id=:tag_id AND g.post_id=v.post_id)
  AND NOT EXISTS (SELECT 1 FROM post_tag_pin x WHERE x.tag_id=:tag_id AND x.post_id=v.post_id)
  AND NOT EXISTS (SELECT 1 FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256)
                  WHERE q.tag_id=:tag_id AND m.post_id=v.post_id)
ORDER BY v.ord
"""


def interleave(pools):
    out = []
    for i in range(max((len(p) for p in pools), default=0)):
        out.extend(p[i] for p in pools if i < len(p))
    return out


SUSPECT_SAMPLE = f"""
WITH asked AS MATERIALIZED (
    SELECT post_id FROM tagger_gt_label WHERE tag_id=:tag_id
    UNION SELECT post_id FROM post_tag_pin WHERE tag_id=:tag_id
    UNION SELECT m.post_id FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256) WHERE q.tag_id=:tag_id
), drawn AS MATERIALIZED (
    SELECT d.post_id FROM post_tag d WHERE d.tag_id=:tag_id ORDER BY md5(d.post_id::text || :seed) LIMIT 3000
), ok AS MATERIALIZED (
    SELECT p.id AS post_id, md5(p.id::text || :seed) AS draw FROM drawn JOIN post p ON p.id=drawn.post_id
    WHERE p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', ':tag')}
      AND p.id NOT IN (SELECT post_id FROM asked)
), pooled AS (
    -- one pass over pool_name for every drawn post (it has no pool_id index: a per-post subquery scanned all 14k
    -- names once per post, ~1 s per suspect tag inside the registry lock — 2026-12-05)
    SELECT pp.post_id,
           coalesce(min(lower(substring(pn.name from '^\\[([^]]+)\\]')))
                        FILTER (WHERE u.url ~ :gallery_pat),
                    'pool:' || min(pp.pool_id)) AS author
    FROM ok o JOIN pool_post pp ON pp.post_id=o.post_id JOIN pool_name pn ON pn.pool_id=pp.pool_id
    LEFT JOIN pool_url u ON u.pool_id=pp.pool_id AND u.is_primary
    WHERE coalesce(u.url, '') !~ '^manual:pool/'
    GROUP BY pp.post_id
), authored AS (
    SELECT o.post_id, o.draw, coalesce(pl.author, 'post:' || o.post_id) AS author
    FROM ok o LEFT JOIN pooled pl ON pl.post_id=o.post_id
)
SELECT post_id FROM (SELECT a.*, row_number() OVER (PARTITION BY author ORDER BY draw) k FROM authored a) x
WHERE k=1 ORDER BY draw LIMIT :limit
"""


UNTAGGED_EXAMPLE_CAP = 2      # neighbour/cue-only images per set (①)
BOUNDARY_UNTAGGED_SHARE = 0.5  # a score-boundary set: at most half untagged (③)
ROUTE_FLOOR = 0.3              # a route whose answers are present less often than this gets half its room (④)
ROUTE_MIN_ANSWERS = 30
ROUTE_WINDOW_DAYS = 7
ROUTE_CACHE_S = 3600

ROUTE_RATES = """
WITH ans AS (
    SELECT a.post_id, a.decision, s.tag_id, s.frozen_tag_name AS tag, s.created_at,
           CASE WHEN s.provenance_kind='priority_boundary' THEN 'boundary' ELSE 'example' END AS route
    FROM tagger_review_member_answer a JOIN tagger_review_set s USING (queue_sha256)
    JOIN tagger_human_review_event e ON e.id=a.event_id
    WHERE e.received_at > now() - make_interval(days => :days) AND s.frozen_tag_name <> 'child'
      AND s.purpose IN ('historical_label_recheck','training_support') AND a.decision IN ('present','absent')
), untagged AS (
    SELECT ans.* FROM ans
    WHERE NOT EXISTS (SELECT 1 FROM post_tag p WHERE p.post_id=ans.post_id AND p.tag_id=ans.tag_id)
      AND NOT EXISTS (SELECT 1 FROM post_tag_audit au WHERE au.post_id=ans.post_id AND au.actor_type='human'
                      AND ans.tag = ANY(au.removed_tags) AND au.created_at >= ans.created_at)
)
SELECT route, count(*) AS n, count(*) FILTER (WHERE decision='present') AS present FROM untagged GROUP BY route
"""


def capped_by_rate(base, n, present):
    """④: half the room when the route's answers came back present less than ROUTE_FLOOR of the time."""
    if n >= ROUTE_MIN_ANSWERS and present / n < ROUTE_FLOOR:
        return base // 2
    return base


async def route_caps(db, *, now=None):
    """Room for untagged images per set, by route, from the owner's last ROUTE_WINDOW_DAYS of answers (cached an
    hour in the tagger state directory; the refill runs every two minutes)."""
    import os
    import time
    from pathlib import Path

    now = time.time() if now is None else now
    cache = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger" / "review-route-rates.json"
    try:
        doc = json.loads(cache.read_text())
        if now - doc["at"] < ROUTE_CACHE_S:
            return doc["caps"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    rates = {r["route"]: (int(r["n"]), int(r["present"])) for r in
             (await db.execute(text(ROUTE_RATES), {"days": ROUTE_WINDOW_DAYS})).mappings().all()}
    boundary_room = int(REVIEW_BATCH_SIZE * BOUNDARY_UNTAGGED_SHARE)
    caps = {"untagged_example": capped_by_rate(UNTAGGED_EXAMPLE_CAP, *rates.get("example", (0, 0))),
            "untagged_boundary": capped_by_rate(boundary_room, *rates.get("boundary", (0, 0))),
            "rates": {k: {"n": n, "present": p} for k, (n, p) in rates.items()}}
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"at": now, "caps": caps}))
        os.replace(tmp, cache)
    except OSError:
        pass
    return caps


def cap_untagged(order, tagged, room):
    """Keep the order, with at most ``room`` images not in ``tagged``."""
    out, used = [], 0
    for pid in order:
        if pid not in tagged:
            if used >= room:
                continue
            used += 1
        out.append(pid)
    return out


def read_suspects(path=None) -> dict:
    """{tag: entry} from tagger/review_suspects.json (kuralead 2026-12-04): tags a measurement or a report says may be
    over-assigned. A missing or unreadable file declares nothing."""
    from pathlib import Path

    path = Path(path or Path(__file__).resolve().parents[2] / "tagger" / "review_suspects.json")
    try:
        suspects = json.loads(path.read_text())["suspects"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return suspects if isinstance(suspects, dict) else {}


FOUND_PER_CONTEXT = 2   # the lead 12-06 (#448): sets stay spread by type — at most 2 images of one character

FOUND_TAGS = """
SELECT need.tag_id, need.tag, max(f.found_at) AS found_at, array_agg(f.id ORDER BY f.id) AS finding_ids
FROM tagger_review_need need
JOIN tagger_found_error f ON f.tag_id = need.tag_id
JOIN (SELECT DISTINCT ON (kind) kind, run_id FROM tagger_found_error ORDER BY kind, id DESC) r
  ON r.kind = f.kind AND r.run_id = f.run_id
WHERE need.described AND left(need.source_reason, 12) = 'found_error:'
GROUP BY need.tag_id, need.tag, need.deficit
ORDER BY need.deficit DESC, need.tag
"""

FOUND_SAMPLE = f"""
WITH asked AS MATERIALIZED (
    SELECT post_id FROM tagger_gt_label WHERE tag_id=:tag_id
    UNION SELECT post_id FROM post_tag_pin WHERE tag_id=:tag_id
    UNION SELECT m.post_id FROM tagger_review_set_member m JOIN tagger_review_set q USING (queue_sha256) WHERE q.tag_id=:tag_id
), suspects AS MATERIALIZED (
    -- the context's posts it was not the tagger's guess on, where the tagger wrote the tag
    SELECT DISTINCT ON (px.post_id) px.post_id, f.context_tag_id AS context
    FROM tagger_found_error f
    JOIN post_tag pc ON pc.tag_id = f.context_tag_id AND pc.origin IS DISTINCT FROM 'tagger'
    JOIN post_tag px ON px.post_id = pc.post_id AND px.tag_id = :tag_id AND px.origin = 'tagger'
    WHERE f.id = ANY(CAST(:finding_ids AS bigint[]))
    ORDER BY px.post_id, f.context_tag_id
), ok AS (
    SELECT s.post_id, s.context, md5(s.post_id::text || :seed) AS draw FROM suspects s JOIN post p ON p.id = s.post_id
    WHERE p.status='ok' AND p.type='image' AND {not_excluded('p.id')} AND {review_candidate('p.id', ':tag')}
      AND p.id NOT IN (SELECT post_id FROM asked)
)
SELECT post_id FROM (SELECT ok.*, row_number() OVER (PARTITION BY context ORDER BY draw) k FROM ok) x
WHERE k <= {FOUND_PER_CONTEXT} ORDER BY draw LIMIT :limit
"""


async def found_error_rechecks(db, open_tags, held, limit):
    """A tag a check found wrong (tagger_found_error, 0284) gets one set of the posts that found it — the tagger's rows
    on a character's posts whose other rows say otherwise, at most FOUND_PER_CONTEXT per character. The answers are the
    labels: a finding is only a candidate (the lead 12-06, #448). The tag leaves once a set for it exists after the run."""
    if not (await db.execute(text("SELECT to_regclass('public.tagger_found_error') IS NOT NULL"))).scalar():
        return []
    made = []
    for tag_id, tag, found_at, finding_ids in (await db.execute(text(FOUND_TAGS))).all():
        if len(made) >= limit or tag in open_tags or tag in held:
            continue
        done = (await db.execute(text("""
            SELECT EXISTS (SELECT 1 FROM tagger_review_set WHERE tag_id=:tag_id AND provenance_kind='overassigned_recheck'
                           AND created_at >= :since)"""), {"tag_id": tag_id, "since": found_at})).scalar()
        if done:
            continue
        seed = f"found-{min(finding_ids)}"
        order = list((await db.execute(text(FOUND_SAMPLE), {
            "tag_id": tag_id, "tag": tag, "seed": seed, "finding_ids": list(finding_ids),
            "limit": REVIEW_BATCH_SIZE * 2})).scalars().all())
        observed = await observe(db, order)
        if not observed:
            continue
        made.append((tag, {
            "schema": "human-review-set/2", "tag": tag, "purpose": "historical_label_recheck",
            "frame_sha256": digest({"kind": "found_error", "tag": tag, "images": observed}), "model_sha256": None,
            "post_ids": [pid for pid, _ in observed],
            "media_sha256": {str(pid): sha for pid, sha in observed},
            "source_provenance": {"kind": recheck_kind("overassigned_recheck"),
                                   "artifact_sha256": digest({"found_error": tag, "findings": list(finding_ids)})},
        }))
    return made


async def declared_suspects(db, open_tags, held, limit):
    """A suspect tag gets one uniform set of its current assignments (unjudged, one image per author) after it was
    listed — the precision of what is on the archive now, the same check as the owner's 30-image measurements. Its
    answers are the report; the tag leaves the list when a set for it exists after its `since` date."""
    made = []
    for tag, entry in read_suspects().items():
        if len(made) >= limit or tag in open_tags or tag in held:
            continue
        tag_id = (await db.execute(text("SELECT tag_id FROM tag_name WHERE name=:t AND ord=0"), {"t": tag})).scalar()
        if tag_id is None:
            continue
        import datetime as _dt
        since = str(entry.get("since") or "2026-12-04")
        try:
            since_date = _dt.date.fromisoformat(since)   # asyncpg binds a date, not its text
        except ValueError:
            continue
        done = (await db.execute(text("""
            SELECT EXISTS (SELECT 1 FROM tagger_review_set WHERE tag_id=:tag_id AND provenance_kind='overassigned_recheck'
                           AND created_at >= :since)"""), {"tag_id": tag_id, "since": since_date})).scalar()
        if done:
            continue
        order = list((await db.execute(text(SUSPECT_SAMPLE), {
            "tag_id": tag_id, "tag": tag, "seed": f"suspect-{since}", "limit": REVIEW_BATCH_SIZE * 2,
            "gallery_pat": site_rules.gallery_host_regex()})).scalars().all())
        observed = await observe(db, order)
        if not observed:
            continue
        made.append((tag, {
            "schema": "human-review-set/2", "tag": tag, "purpose": "historical_label_recheck",
            "frame_sha256": digest({"kind": "suspect_uniform", "tag": tag, "images": observed}), "model_sha256": None,
            "post_ids": [pid for pid, _ in observed],
            "media_sha256": {str(pid): sha for pid, sha in observed},
            "source_provenance": {"kind": recheck_kind("overassigned_recheck"),
                                   "artifact_sha256": digest({"suspect": tag, "entry": entry})},
        }))
    return made


# Sets per tag a day (the lead 12-06, #465): one tag filling the stock gives the owner the same shape over and over and
# its answers are worth less. face_in_ass got 16 sets in a day — a tag short of labels skipped the cooldown (11-29).
# The values are tagger_config's (scripts/sql/tagger_config_age_seed.sql); until the owner's seed runs, the same values.
DAILY_KEYS = {"review_sets_per_day_short": 3, "review_sets_per_day": 1}
SETS_TODAY = """
SELECT frozen_tag_name, count(*) FROM tagger_review_set
WHERE created_at > now() - interval '24 hours' AND schema_version >= 2
  AND purpose IN ('historical_label_recheck','training_support')
GROUP BY 1"""


async def daily_caps(db):
    """(sets each tag got in the last 24 hours — a v1 predecessor is the same set, not counted —, the cap for a tag
    short of labels or a declared check, the cap for any other tag)."""
    cfg = dict((await db.execute(text("SELECT key, value FROM tagger_config WHERE key = ANY(:keys)"),
                                 {"keys": list(DAILY_KEYS)})).all())
    caps = {key: int(cfg.get(key, default)) for key, default in DAILY_KEYS.items()}
    columns = (await db.execute(text(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name = 'tagger_review_set' AND column_name IN ('frozen_tag_name', 'schema_version')"))).scalar()
    today = dict((await db.execute(text(SETS_TODAY))).all()) if columns == 2 else {}   # an older schema: nothing counted
    return today, caps["review_sets_per_day_short"], caps["review_sets_per_day"]


def capped(today, cap):
    """The tags that reached the cap."""
    return {tag for tag, n in today.items() if n >= cap}


async def declared_overassigned(db, open_tags, held, limit):
    """kuralead 2026-11-30: a tag declared in tagger/overassignment_checks.json (bestiality: all machine-assigned,
    partners monster / tentacles / goblin / orc / anthro / a lone 1boy) gets present/absent sets mixed across its
    strata until each stratum has had per_stratum images asked. Counted as needed (付けすぎの確認), no cooldown."""
    made = []
    for tag, check in read_checks().items():
        if len(made) >= limit or tag in open_tags or tag in held:
            continue
        tag_id = (await db.execute(text("SELECT tag_id FROM tag_name WHERE name=:t AND ord=0"), {"t": tag})).scalar()
        if tag_id is None:
            continue
        per = int(check.get("per_stratum", 24))
        prior, pools, asked = [], [], {}
        for stratum in check.get("strata", []):
            row = (await db.execute(text(STRATUM), {
                "tag_id": tag_id, "tag": tag, "any": list(stratum["any"]),
                "none": list(stratum.get("none", [])) + prior, "limit": REVIEW_BATCH_SIZE,
            })).mappings().one()
            prior += list(stratum["any"])   # an image belongs to the first stratum it matches
            asked[stratum["name"]] = row["asked"]
            if per - row["asked"] > 0 and row["fresh"]:
                pools.append(list(row["fresh"])[:per - row["asked"]])
        # The owner's examples go first, once: their answer locks them, and locked images are the review page's reference.
        examples = [int(pid) for pid in check.get("examples", [])]
        if examples:
            examples = list((await db.execute(text(EXAMPLES_UNASKED), {"tag_id": tag_id, "ids": examples})).scalars().all())
        observed = await observe(db, examples + interleave(pools))
        if not observed:
            continue
        frame = digest({"kind": "declared_overassignment", "tag": tag, "images": observed})
        made.append((tag, {
            "schema": "human-review-set/2", "tag": tag, "purpose": "historical_label_recheck",
            "frame_sha256": frame, "model_sha256": None,
            "post_ids": [pid for pid, _ in observed],
            "media_sha256": {str(pid): sha for pid, sha in observed},
            "source_provenance": {"kind": recheck_kind("overassigned_recheck"),
                                   "artifact_sha256": digest({"check": check, "asked": asked})},
        }))
    return made


async def prepare_joint_batch(db, open_tags):
    from api.tagger_core.exclusive_training import (
        exclusive_relation, grouped_support_requirement, joint_minima, paired_evidence,
        paired_review_batch, split_examples,
    )

    left, right = JOINT_REVIEW_PAIR
    if open_tags.intersection(JOINT_REVIEW_PAIR) or not await exclusive_relation(db, left, right):
        return {}
    _, groups = await paired_evidence(db, left, right)
    classes = (left, right, "neither")
    minima = await joint_minima(db)
    counts, split = split_examples(groups, classes, **minima)
    if split["state"] == "split_available":
        return {}
    deficits = grouped_support_requirement(counts, classes, **minima)[
        "minimum_extra_examples_before_split"
    ]
    return await paired_review_batch(db, left, right, deficits=deficits)



async def prepare(db, *, target_tags=None, ordinary_limit=None):
    if target_tags is None:
        target_tags = TARGET_TAGS
    if not await available(db):
        raise RuntimeError("review registry inactive")
    from api.services.review_reselection import retired_refs
    retired = await retired_refs(db) or set()
    queues = await load(db)
    legacy = await legacy_lora_refs(db)
    if legacy is None:
        legacy = await asyncio.to_thread(read_legacy_lora_refs)
    review_lanes(queues, legacy)
    open_tags = set()
    adjudication_tags = set()
    paired_pending = False
    skipped_dominated = {}
    few_groups = {}
    for queue in queues:
        if queue["queue_sha256"] in retired or queue.get("superseded_by") or queue["schema"] not in (
                "human-review-set/2", "human-review-set/3"):
            continue
        if queue["review_lane"] == "lora_findings":
            continue
        if queue["purpose"] not in (
            "historical_label_recheck", "candidate_evaluation", "boundary_recheck", "training_support",
        ):
            continue
        third = is_adjudication(queue)
        # A tag already known open (or awaiting adjudication) learns nothing from another of its sets, unless this set
        # could still turn paired_pending on: skip the two queries (1750 sets, ~2 s inside the registry lock, 12-05).
        if (queue["tag"] in (adjudication_tags if third else open_tags)
                and (third or paired_pending or not is_paired_review(queue))):
            continue
        ids = await reviewable_post_ids(db, queue)
        answered = (await db.execute(text("""
            SELECT count(DISTINCT post_id) FROM tagger_human_review_event
            WHERE queue_sha256=:ref AND post_id=ANY(:ids) AND (NOT :third OR decision <> 'uncertain')
        """), {"ref": queue["queue_sha256"], "third": third, "ids": ids})).scalar_one()
        if answered < len(ids) and (not third or await awaiting_resolution(db, queue)):
            (adjudication_tags if third else open_tags).add(queue["tag"])
            paired_pending = paired_pending or is_paired_review(queue)
    incoming = {}
    suggestions = []
    used_frames = {q["frame_sha256"] for q in queues if q["purpose"] == "historical_label_recheck"}
    if len(adjudication_tags) < TARGET_TAGS:
        for conflict in await disagreements(db):
            tag = conflict["tag"]
            document = request(tag, conflict["post_id"], conflict["display_sha256"])
            if tag in adjudication_tags or document["frame_sha256"] in used_frames:
                continue
            if not await media_is_current(db, document):
                continue
            ref = digest(document)
            incoming[ref + ".json"] = json.dumps(
                document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            suggestions.append({"tag": tag, "images": 1, "reference": ref, "adjudication": True})
            adjudication_tags.add(tag)
            if len(adjudication_tags) == TARGET_TAGS:
                break
    routine_full = len(open_tags) >= target_tags
    if ordinary_limit is None and not routine_full:
        pair = await prepare_joint_batch(db, open_tags)
        incoming.update(pair)
        for queue in parse_queues(pair, canonical=True):
            tag = queue["tag"]
            open_tags.add(tag)
            suggestions.append({"tag": tag, "images": len(queue["post_ids"]),
                                "reference": queue["queue_sha256"]})
        # The matched queues are atomic. The final free suggestion slot may
        # therefore temporarily result in one extra tag.
        routine_full = len(open_tags) >= target_tags
    considered = set(JOINT_REVIEW_PAIR) if paired_pending else set()
    ordinary_added = 0
    candidates = (await db.execute(text(await candidates_sql(db)),
                                   {"overassigned": await overassigned_tags(db)})).mappings().all()
    # A tag held by a standing decision (defer/dismiss/block, e.g. its definition is awaiting the owner — huge_dildo
    # 2026-11-29 「意味がわからん」) gets no new review sets until the decision changes.
    held_tags = set((await db.execute(text(
        "SELECT tag FROM tagger_candidate_disposition_current WHERE disposition IN ('defer','dismiss','block')"
        " AND (valid_until IS NULL OR valid_until > now())"))).scalars().all())
    # owner 2026-11-29 「またnohumanがきたぞ」「simplebackgroundもだ」: no more questions about a tag the tagger is already
    # learning — one in training or awaiting its production check — nor an over-assigned tag whose owner "absent"
    # labels already number in the hundreds; those answers would only repeat what the next model learns from.
    # Standing decisions and the owner's pauses hold every kind of set; "already learning / labelled" holds
    # routine ones only (priority boundary sets are for exactly those tags).
    paused_tags_in_flight = set((await db.execute(text(IN_FLIGHT_OR_LABELLED))).scalars().all())
    # Many "absent" labels say nothing about the positive side: a tag whose learning stopped short of POSITIVE
    # labels is not held for them (kuralead 2026-12-01: condom_on_penis has 2,240 human negatives and 11 positives,
    # so its positive-side support set never came).
    only_absent = (paused_tags_in_flight - set((await db.execute(text(IN_FLIGHT))).scalars().all())
                   - held_tags - set(paused_tags()))
    held_tags |= paused_tags_in_flight
    held_tags |= paused_tags()
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)

    async def add_boundary():
        nonlocal ordinary_added
        # One slot per run, before the stopped tags: there are dozens of those and they are exempt from the
        # cooldown, so behind them the owner's priority tags would never get one.
        room = min(1, ordinary_limit - ordinary_added) if ordinary_limit is not None else 1
        if room <= 0:
            return
        # priority boundary sets are not held by "already learning / many absent labels": the owner asked for these tags
        for tag, document, _ in await priority_boundary(db, open_tags, held_tags - paused_tags_in_flight, room):
            ref = digest(document)
            incoming[ref + ".json"] = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            suggestions.append({"tag": tag, "images": len(document["post_ids"]), "reference": ref, "purpose": "priority_boundary",
                                "recheck_kind": "priority_boundary"})
            open_tags.add(tag)
            ordinary_added += 1

    await add_boundary()

    async def add_declared():
        nonlocal ordinary_added
        room = (ordinary_limit - ordinary_added) if ordinary_limit is not None else 1
        if room <= 0:
            return
        # declared checks and found errors are needed sets: the short-of-labels cap (#465)
        full = held_tags | capped(today, cap_short)
        found = await declared_overassigned(db, open_tags, full, min(1, room))
        found += await declared_suspects(db, open_tags | {t for t, _ in found}, full, min(2, room - len(found)))
        found += await found_error_rechecks(db, open_tags | {t for t, _ in found}, full, min(1, room - len(found)))
        for tag, document in found:
            ref = digest(document)
            incoming[ref + ".json"] = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            suggestions.append({"tag": tag, "images": len(document["post_ids"]), "reference": ref,
                                "purpose": "declared_overassignment", "recheck_kind": "overassigned_recheck"})
            open_tags.add(tag)
            ordinary_added += 1

    today, cap_short, cap_plain = await daily_caps(db)
    await add_declared()
    # Characters are at most CHARACTER_SHARE of the open sets (the registry's capacity), however many need sets.
    character_cap = int(REGISTRY_CAPACITY * CHARACTER_SHARE)
    open_characters = (await db.execute(text("""
        SELECT count(DISTINCT n.tag_id) FROM tag_name n JOIN tag t ON t.id=n.tag_id
        JOIN tag_category c ON c.id=t.category_id AND c.name='character' WHERE n.name = ANY(:tags)"""),
        {"tags": sorted(open_tags)})).scalar_one()
    for row in candidates:
        if ordinary_limit is not None and ordinary_added >= ordinary_limit:
            break
        if row.get("category") == "character" and open_characters >= character_cap:
            continue
        needed = row["source"] in NEEDED_SOURCES
        # Routine rechecks fill only up to the target; sets an answer moves something with are made first,
        # within the registry capacity (ordinary_limit), even when routine sets fill the screen.
        if not needed and (routine_full or len(open_tags) >= target_tags):
            break
        if (row["tag"] in NON_TRAINABLE_TAGS or row["tag"] in open_tags or row["tag"] in considered
                or (row["tag"] in held_tags
                    and not (row["tag"] in only_absent and await short_of_positives(db, row)))):
            continue
        last = row.get("last_requested_at")
        recent = last is not None and (now - last).total_seconds() < COOLDOWN_S
        considered.add(row["tag"])
        split_shortage, prediction_shortage = support_trigger(row["rejected_reason"])
        deficits = None
        if split_shortage or prediction_shortage:
            support = (await db.execute(text(SUPPORT_DEFICITS), {"tag_id": row["tag_id"],
                                                       "evaluation_audits": await evaluation_audit_ids(db)})).mappings().one_or_none()
            if support is not None and any(support.values()):
                deficits = support
                recent = False   # still short of labels: the next set is what unblocks it
            else:
                # A prediction shortfall alone belongs to the candidate's
                # independent evaluation. A resolved label shortage also
                # needs no further training-support review.
                continue
        # a day's sets per tag (#465): a tag short of labels (deficits, or listed as needing answers) gets more, never
        # all of them — the loop goes on to the next tag, so the stock is not smaller
        short = deficits is not None or row["source"] in ("need", "registration")
        if today.get(row["tag"], 0) >= (cap_short if short else cap_plain):
            continue
        if row["group_event"] is not None:
            # a tag dominated by one group is no longer skipped (the lead 12-06): the per-group cap below spreads its
            # set over the other groups; it is reported so the dashboard can see it
            dominated = await asyncio.to_thread(one_group_dominates, row["tag"], row["group_event"])
            if dominated:
                skipped_dominated[row["tag"]] = dominated
            recent = False       # whole groups not yet judged unblock the split
        if recent:
            continue
        preferred = await group_examples(db, row) if row["group_event"] is not None else []
        samples = (await db.execute(text(EXAMPLES), {
            "untagged": (await route_caps(db))["untagged_example"],
            "tag_id": row["tag_id"], "limit": REVIEW_BATCH_SIZE * 4,
            "gallery_pat": site_rules.gallery_host_regex(),
        })).mappings().all()
        observed = []
        unique_samples = {image["post_id"]: image for image in (*preferred, *samples)}
        ordered = support_order(unique_samples.values(), deficits) if deficits else unique_samples.values()
        groups = dict((await db.execute(text(GROUPS_OF), {"ids": list(unique_samples)})).all())
        if len({groups.get(i, ("post", i)) for i in unique_samples}) < MIN_GROUPS:
            few_groups[row["tag"]] = len(unique_samples)
            continue
        ordered = spread_by_group(list(ordered), groups)
        ordered = await spread_types(db, row["tag_id"], ordered)
        for image in ordered:
            if (image["byte_size"] or 0) > 16 * 1024 * 1024:
                continue
            try:
                sha = (await asyncio.wait_for(asyncio.to_thread(
                    rendition_hash, image["rendition_sha"], image["mime"]), 8)
                    if image["rendition_sha"] is not None else None)
            except (KuraError, TimeoutError):
                continue
            sha = sha or image["inline_sha"]
            if sha:
                observed.append((image["post_id"], sha, image["tagged"]))
                if len(observed) == REVIEW_BATCH_SIZE:
                    break
        if not observed:
            continue
        provenance = digest({"source": row["source"], "source_id": row["id"], "images": observed})
        frame = digest({"kind": "automatic_unjudged_review", "tag": row["tag"], "images": observed})
        intended = {"overassigned": "overassigned_recheck",
                    "registration": "blocked_group_split"}.get(row["source"], "historical_human_training")
        document = {
            "schema": "human-review-set/2",
            "tag": row["tag"], "purpose": "historical_label_recheck",
            "frame_sha256": frame,
            "model_sha256": None,
            "post_ids": [i for i, _, _ in observed],
            "media_sha256": {str(i): sha for i, sha, _ in observed},
            # The kind says what answering moves; the review screen counts the first two as needed.
            "source_provenance": {"kind": recheck_kind(intended),
                                  "artifact_sha256": provenance},
        }
        documents = support_documents(row["tag"], frame, observed, provenance) if deficits else (document,)
        ref = digest(documents[-1])
        for item in documents:
            incoming[digest(item) + ".json"] = json.dumps(
                item, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        suggestion = {"tag": row["tag"], "images": len(observed), "reference": ref}
        if deficits:
            suggestion.update(purpose="training_support", deficits=dict(deficits))
        elif intended != "historical_human_training":
            suggestion["recheck_kind"] = intended
        suggestions.append(suggestion)
        open_tags.add(row["tag"])
        if row.get("category") == "character":
            open_characters += 1
        ordinary_added += 1
        if ordinary_added == ordinary_limit:
            break
    if skipped_dominated:
        print(json.dumps({"one_group_dominated_spread": {t: {k: list(v) for k, v in d.items()}
                                                         for t, d in skipped_dominated.items()}}), flush=True)
    if few_groups:
        print(json.dumps({"skipped_few_groups": few_groups}), flush=True)
    return incoming, suggestions


# The registry's own limit (tagger_register_review_set): live non-/3, non-adjudication, non-age-check sets in the ordinary
# lane that still have an unanswered member, plus every live /1 set. Age checks (child) count separately, at most 4.
REGISTRY_CAPACITY = 20
# kuralead 2026-12-04 (owner 「キャラクター判定ばっかり来ている」): character sets are at most a fifth of the open sets.
CHARACTER_SHARE = 0.2
# Slots the automatic refill leaves to targeted sets (owner age checks, LoRA teacher checks): it filled every free
# slot within minutes and those sets waited (2026-11-29, pig-penis age check).
REFILL_HEADROOM = 4
OPEN_IN_CAPACITY = """
SELECT count(*) FROM tagger_review_set q
WHERE q.schema_version <> 3 AND NOT q.adjudication AND coalesce(q.lane, '') <> 'lora_findings'
  AND q.review_kind <> 'age_check'   -- age checks have their own 4-set capacity (migration 0222)
  AND NOT EXISTS (SELECT 1 FROM tagger_review_set_retirement r WHERE r.queue_sha256 = q.queue_sha256)
  AND (q.schema_version = 1 OR EXISTS (
        SELECT 1 FROM tagger_review_set_member m WHERE m.queue_sha256 = q.queue_sha256
          AND NOT EXISTS (SELECT 1 FROM tagger_review_member_answer e
                          WHERE e.queue_sha256 = m.queue_sha256 AND e.post_id = m.post_id)))
"""


LIVE_WITH_UNANSWERED = """
SELECT q.queue_sha256 FROM tagger_review_set q
WHERE q.schema_version = 2 AND NOT q.adjudication
  AND NOT EXISTS (SELECT 1 FROM tagger_review_set_retirement r WHERE r.queue_sha256 = q.queue_sha256)
  AND EXISTS (SELECT 1 FROM tagger_review_set_member m WHERE m.queue_sha256 = q.queue_sha256
              AND NOT EXISTS (SELECT 1 FROM tagger_review_member_answer e
                              WHERE e.queue_sha256 = m.queue_sha256 AND e.post_id = m.post_id))
"""


async def retire_unreviewable(db):
    """Retire live sets that still count against the registry capacity but show nothing to answer: every
    unanswered image has since become unreviewable (excluded, a youth tag added, a censored variant, gone).
    2026-11-29: 17 such sets filled the 20 slots while the owner's review page showed 2 sets — 「いま画像確認の対象が
    ないのだが」. Retired by the kuralead account; without that account nothing is retired."""
    actor = (await db.execute(text("SELECT id FROM \"user\" WHERE name='kuralead'"))).scalar_one_or_none()
    if actor is None:
        return 0
    refs = set((await db.execute(text(LIVE_WITH_UNANSWERED))).scalars().all())
    if not refs:
        return 0
    retired = 0
    for queue in await load(db):
        if queue["queue_sha256"] not in refs:
            continue
        ids = await reviewable_post_ids(db, queue)
        unanswered = (await db.execute(text("""
            SELECT count(*) FROM unnest(CAST(:ids AS integer[])) AS v(post_id)
            WHERE NOT EXISTS (SELECT 1 FROM tagger_review_member_answer e
                              WHERE e.queue_sha256 = :ref AND e.post_id = v.post_id)
        """), {"ids": list(ids), "ref": queue["queue_sha256"]})).scalar_one()
        if unanswered == 0:
            await db.execute(text("""
                INSERT INTO tagger_review_set_retirement (queue_sha256, actor_id)
                SELECT :ref, :actor WHERE NOT EXISTS (
                    SELECT 1 FROM tagger_review_set_retirement WHERE queue_sha256 = :ref)
            """), {"ref": queue["queue_sha256"], "actor": actor})
            retired += 1
    return retired


ENOUGH_ABSENT_LABELS = 500
IN_FLIGHT = """
WITH latest AS (
    SELECT DISTINCT ON (tag_id) tag_id, tag, to_stage FROM tagger_lifecycle_event
    ORDER BY tag_id, occurred_at DESC, id DESC)
SELECT tag FROM latest WHERE to_stage = 'training'
UNION
SELECT tag FROM tagger_registration_request WHERE status = 'pending'
"""
IN_FLIGHT_OR_LABELLED = IN_FLIGHT + f"""UNION
SELECT n.name FROM tagger_gt_label g JOIN tag_name n ON n.tag_id = g.tag_id AND n.ord = 0
WHERE g.derived_from = 'human_correction' AND g.verdict = 'negative'
GROUP BY n.name HAVING count(*) >= {ENOUGH_ABSENT_LABELS}
"""


def paused_tags(path=None) -> set[str]:
    """Tags the owner asked to stop seeing in review (kuralead keeps the JSON list, e.g. simple_background and
    huge_dildo on 2026-11-29). A missing or unreadable file pauses nothing."""
    import os
    from pathlib import Path

    path = Path(path or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
                / "kura-tagger" / "review-paused-tags.json")
    try:
        tags = json.loads(path.read_text())
    except (OSError, ValueError):
        return set()
    return {t for t in tags if isinstance(t, str)} if isinstance(tags, list) else set()


async def free_capacity(db):
    """Free registry slots, or None when this database cannot count them (older schema): then refill as before."""
    from sqlalchemy.exc import DBAPIError

    try:
        async with db.begin_nested():
            return REGISTRY_CAPACITY - REFILL_HEADROOM - (await db.execute(text(OPEN_IN_CAPACITY))).scalar_one()
    except DBAPIError:
        return None


async def retire_support_predecessors(db, incoming):
    """A training-support set is registered as a /1 request plus its media-bound /2 successor, the one people answer.
    The registry counts every live /1 set against the 20-set capacity forever, so each refill used up capacity it
    could never get back (2026-11-28 14:32 → 11-29: review_registry_capacity on every run; the review screen ran
    dry). The /2 successor stays served after its /1 is retired. Retired by the kuralead account (owner 11-28:
    each Kura worker has its own id and history); without that account nothing is retired."""
    actor = (await db.execute(text("SELECT id FROM \"user\" WHERE name='kuralead'"))).scalar_one_or_none()
    if actor is None:
        return 0
    refs = [name[:-5] for name, raw in incoming.items()
            if json.loads(raw).get("schema") == "human-review-set/1"
            and json.loads(raw).get("purpose") == "training_support"]
    for ref in refs:
        await db.execute(text("""
            INSERT INTO tagger_review_set_retirement (queue_sha256, actor_id)
            SELECT :ref, :actor WHERE NOT EXISTS (
                SELECT 1 FROM tagger_review_set_retirement WHERE queue_sha256 = :ref)
        """), {"ref": ref, "actor": actor})
    return len(refs)


# The sets this refill registered, {queue_sha256: {"tag", "needed"}}: only these may be retired to make room, never a
# set someone registered by hand (age checks, seeds, findings).
MADE_PATH = Path(os.environ.get("KURA_REVIEW_REFILL_MADE",
                                os.path.expanduser("~/.local/state/kura-tagger/review-refill-made.json")))
YIELD_AT_MOST = 2


def is_needed(suggestion):
    """A suggestion whose answers move something: what the review screen counts as needed (NEEDED_LABELS)."""
    return bool(suggestion.get("deficits") or suggestion.get("recheck_kind")
                or suggestion.get("purpose") in ("priority_boundary", "declared_overassignment"))


def load_made(path=None):
    try:
        data = json.loads(Path(path or MADE_PATH).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_made(entries, path=None):
    if not entries:
        return
    path = Path(path or MADE_PATH)
    merged = load_made(path) | entries
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, sort_keys=True, indent=0) + "\n")
    tmp.replace(path)


def screen_label(row, blocked):
    """The label the owner's review screen gives a set (dashboard_review_catalog.classify)."""
    from api.services.dashboard_review_catalog import classify
    return classify(row, blocked)[2]


def suggestion_row(x):
    """A prepared suggestion as the catalog would see the set once registered."""
    kind = x.get("recheck_kind") or ("priority_boundary" if x.get("purpose") == "priority_boundary" else None)
    return {"tag": x["tag"], "purpose": "training_support" if x.get("deficits") else "historical_label_recheck",
            "cohort_kind": None, "provenance_kind": kind, "review_kind": "recheck", "schema_version": 2,
            "lane": "lifecycle"}


YIELD_CHECK_EVERY_S = 600


def yield_check_due(now=None, path=None):
    """kuralead 2026-12-05 (morning DB summary): with the registry full, every 2-minute refill rebuilt all its
    suggestions only to ask whether a needed set waits — ~1,900 'asked' statements a day. The check now runs at most
    every YIELD_CHECK_EVERY_S; a needed set waits at most that long longer for a slot."""
    import os
    import time
    from pathlib import Path
    now = time.time() if now is None else now
    path = path or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger" / "review-yield-check"
    try:
        if now - path.stat().st_mtime < YIELD_CHECK_EVERY_S:
            return False
    except OSError:
        pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        os.utime(path, (now, now))
    except OSError:
        pass
    return True


async def yield_optional_to_needed(db, *, made=None, blocked=None, population=None):
    """When the registry is full and a set the review screen counts as needed (NEEDED_LABELS) waits, retire this
    refill's own sets the screen counts as optional and nobody has answered (oldest first, at most YIELD_AT_MOST)
    so the needed one fits. Answered sets stay (answers are kept either way); hand-registered sets and age checks
    are never touched. Retired by the kuralead account (kuralead 2026-12-01)."""
    from api.services.dashboard_review_catalog import NEEDED_LABELS
    made = load_made() if made is None else made
    if not made:
        return []
    actor = (await db.execute(text("SELECT id FROM \"user\" WHERE name='kuralead'"))).scalar_one_or_none()
    if actor is None:
        return []
    if blocked is None:
        from api.services.dashboard_learning import blocked_tags
        blocked = set(await blocked_tags(db))
    _, suggestions = await prepare(db, ordinary_limit=1)
    waiting = [x for x in suggestions if screen_label(suggestion_row(x), blocked) in NEEDED_LABELS]
    if not waiting:
        return []
    if population is None:
        from api.services.dashboard_review_catalog import population as catalog
        population = await catalog(db)
    optional = sorted((r for r in population
                       if r["queue_sha256"] in made and r["answered"] == 0 and r["answered"] < r["total"]
                       and r["review_kind"] != "age_check" and r["lane"] == "lifecycle"
                       and screen_label(r, blocked) not in NEEDED_LABELS),
                      key=lambda r: (r["created_at"], r["queue_sha256"]))
    retired = []
    # a training-support set takes two slots (/1 request + /2 set) until its /1 is retired; any other set takes one
    slots = sum(2 if x.get("deficits") else 1 for x in waiting)
    for r in optional[:min(YIELD_AT_MOST, slots)]:
        await db.execute(text("""
            INSERT INTO tagger_review_set_retirement (queue_sha256, actor_id)
            SELECT :ref, :actor WHERE NOT EXISTS (
                SELECT 1 FROM tagger_review_set_retirement WHERE queue_sha256 = :ref)
        """), {"ref": r["queue_sha256"], "actor": actor})
        retired.append(r["queue_sha256"])
    return retired


async def floor_target(db):
    """TARGET_TAGS, raised while the open review items are under tagger_config.review_open_floor (owner 12-06: the owner
    must always have something to verify) by enough sets of REVIEW_BATCH_SIZE to cover the gap."""
    import math
    from api.services.lifecycle_health import review_stock
    try:
        async with db.begin_nested():
            review = (await review_stock(db))["review"]
    except Exception:  # noqa: BLE001 - unmeasured stock keeps the ordinary target
        return TARGET_TAGS
    if review["open"] is None or review["open"] >= review["floor"]:
        return TARGET_TAGS
    return TARGET_TAGS + math.ceil((review["floor"] - review["open"]) / REVIEW_BATCH_SIZE)


async def run(execute):
    from api.db.session import async_session

    # Phase A (read-only, no registry lock): capacity + generation. This used to run under the
    # 'tagger_review_set_registry' advisory lock, so every API candidate registration convoys behind
    # a whole refill for as long as prepare() takes (pg_stat_statements 2026-12-09: mean 4.7s,
    # max 86s on tagger_register_review_set). prepare() only reads; retirement it has not seen yet
    # merely makes this run generate less, and the next timer run tops the registry up.
    async with async_session() as db:
        await db.execute(text("SET LOCAL statement_timeout='20s'"))
        await db.execute(text("SET LOCAL lock_timeout='2s'"))
        free = await free_capacity(db)
        if free is not None and free <= 0 and not execute:
            print(json.dumps({"suggestions": [], "registered": False, "capacity_free": free}))
            return
        # A training-support tag takes two slots (/1 request + /2 set) until its /1 is retired below; an import that
        # overflows the registry fails as a whole, so never ask for more than fits.
        target = await floor_target(db)
        incoming, suggestions = (await prepare(db, target_tags=target) if free is None
                                 else await prepare(db, target_tags=target, ordinary_limit=max(1, free // 2)))
        if not execute:
            print(json.dumps({"suggestions": suggestions, "registered": False}))
            return
    # Phase B (mutations only, under the registry lock): retire, yield, import, commit.
    async with async_session() as db:
        await db.execute(text("SET LOCAL statement_timeout='20s'"))
        await db.execute(text("SET LOCAL lock_timeout='2s'"))
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('tagger_review_set_registry',0))"))
        await retire_unreviewable(db)
        free = await free_capacity(db)
        yielded = []
        if free is not None and free <= 0 and yield_check_due():
            # kuralead 2026-12-01: optional sets had filled every slot while sets that unblock learning waited.
            yielded = await yield_optional_to_needed(db)
            if yielded:
                free = await free_capacity(db)
        if free is not None and free <= 0:
            print(json.dumps({"suggestions": [], "registered": False, "capacity_free": free}))
            return
        if incoming and free is not None:
            # Registrations that landed during phase A may have shrunk the free slots below what
            # prepare() sized for. Abort cleanly (retire/yield roll back with this transaction)
            # instead of failing the import on review_registry_capacity; the next run retries.
            ordinary = sum(1 for raw in incoming.values()
                           if json.loads(raw).get("schema") != "human-review-set/3")
            if ordinary > free:
                print(json.dumps({"suggestions": [], "registered": False, "capacity_free": free}))
                return
        if incoming:
            await import_sets(db, incoming)
            await retire_support_predecessors(db, incoming)
        await db.commit()
        if incoming:
            if not DB_ADMITS_RECHECK_KINDS:
                from api.tagger_core import review_kind_marks
                review_kind_marks.record({x["reference"]: x["recheck_kind"] for x in suggestions if x.get("recheck_kind")})
            record_made({x["reference"]: {"tag": x["tag"], "needed": is_needed(x)} for x in suggestions
                         if not x.get("adjudication")})
        print(json.dumps({"suggestions": suggestions, "registered": bool(incoming),
                          **({"yielded": yielded} if yielded else {})}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    asyncio.run(run(parser.parse_args().execute))


if __name__ == "__main__":
    main()
