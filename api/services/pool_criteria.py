"""Pool membership criteria: declaration shape + pure decision + facts SQL.

A pool may declare its membership rule as data (pool.membership_criteria,
migration 0298):

    {"core_tag": "pig", "not_tags": ["horse", "dog", "oolong"],
     "min_dim": 512, "respect_owner_addition": true}

NULL criteria means no declaration; the reconciler never touches such a
pool. Decisions are per member row, from facts read at reconcile time:

  learning_excluded  post is in post_learning_exclusion (trigger-kept set)
  group tags/pins    the exact-duplicate group (dup_content semantics),
                     except that for the CORE tag an absent pin anywhere in
                     the group outranks a partner's core tag (see below)
  owner_added        pool_post.added_by = 'owner' (pool addition itself is
                     the owner's present judgment that the row belongs)
  dim_ok             image_width/image_height both >= min_dim (None if either
                     is unknown)

Why absent-first here but present-first for age: age_pending's rule is
fail-safe for a safety gate — one partner's 'present' (child) must block
teaching. Pool criteria are a membership *definition*, not a safety gate:
an owner's absent pin on the root is a content-level 'not pig' judgment,
and resurrecting membership from a duplicate's stale pig tag would undo
exactly the judgment being recorded (the Misato type). Present pins still
count as core evidence when no absent pin exists in the group.

No writes live here; scripts/pool_criteria_reconciler.py applies decisions.
"""

ACTOR = "system:pool-criteria-reconciler"


def validate_criteria(raw):
    """Normalize a declared criteria dict; ValueError on any malformed part."""
    if not isinstance(raw, dict):
        raise ValueError("membership_criteria must be an object")
    core = raw.get("core_tag")
    if not isinstance(core, str) or not core:
        raise ValueError("membership_criteria.core_tag must be a non-empty string")
    not_tags = raw.get("not_tags", [])
    if not isinstance(not_tags, list) or not all(isinstance(t, str) and t for t in not_tags):
        raise ValueError("membership_criteria.not_tags must be a list of tag names")
    min_dim = raw.get("min_dim")
    if min_dim is not None and (not isinstance(min_dim, int) or isinstance(min_dim, bool) or min_dim < 0):
        raise ValueError("membership_criteria.min_dim must be a non-negative integer or null")
    respect = raw.get("respect_owner_addition", True)
    if not isinstance(respect, bool):
        raise ValueError("membership_criteria.respect_owner_addition must be a boolean")
    return {"core_tag": core, "not_tags": list(not_tags),
            "min_dim": min_dim, "respect_owner_addition": respect}


def decide(criteria, facts):
    """(decision, reason) for one member row. decision in keep/remove/pending.

    facts keys: learning_excluded (bool), tags (iterable[str], group union),
    core_any_present_pin, core_any_absent_pin, root_has_core (bool),
    owner_added (bool), dim_ok (True/False/None).
    """
    crit = validate_criteria(criteria)
    tags = set(facts.get("tags") or ())
    if facts.get("learning_excluded"):
        return "remove", "learning_excluded"
    hit = sorted(set(crit["not_tags"]) & tags)
    if hit:
        return "remove", f"excluded_tag:{hit[0]}"
    if facts.get("core_any_absent_pin"):
        return "remove", "negative_judgment"
    if crit["min_dim"] is not None and facts.get("dim_ok") is False:
        return "remove", "below_min_dim"
    if crit["respect_owner_addition"] and facts.get("owner_added"):
        return "keep", "owner_addition"
    core_tag = crit["core_tag"]
    if facts.get("core_any_present_pin") or (core_tag in tags and facts.get("root_has_core")):
        if crit["min_dim"] is not None and facts.get("dim_ok") is None:
            return "pending", "dim_unknown"
        return "keep", "core_present"
    if core_tag in tags:
        # Core tag exists only on a duplicate copy; the root neither has it
        # nor carries a judgment -> undecided group, leave for the owner.
        return "pending", "undecided_group"
    return "remove", "core_absent"


MEMBER_FACTS_SQL = """
WITH grp AS (
  SELECT m.post_id,
         coalesce(CASE WHEN p.status IN ('exact_dup', 'pixel_dup') THEN p.duplicate_of END, p.id) AS root
  FROM pool_post m JOIN post p ON p.id = m.post_id
  WHERE m.pool_id = :pid
),
member AS (
  SELECT g.post_id, g.post_id AS member_id FROM grp g
  UNION SELECT g.post_id, g.root FROM grp g
  UNION SELECT g.post_id, d.id FROM grp g
  JOIN post d ON d.duplicate_of = g.root AND d.status IN ('exact_dup', 'pixel_dup')
),
tagagg AS (
  SELECT g.post_id, array_agg(DISTINCT tn.name) AS tags
  FROM grp g
  JOIN member mb ON mb.post_id = g.post_id
  JOIN post_tag pt ON pt.post_id = mb.member_id
  JOIN tag_name tn ON tn.tag_id = pt.tag_id AND tn.ord = 0
  GROUP BY g.post_id
),
pinagg AS (
  SELECT g.post_id,
         bool_or(x.state = 'present') AS any_present,
         bool_or(x.state = 'absent') AS any_absent
  FROM grp g
  JOIN member mb ON mb.post_id = g.post_id
  JOIN post_tag_pin x ON x.post_id = mb.member_id
  JOIN tag_name tn ON tn.tag_id = x.tag_id AND tn.ord = 0 AND tn.name = :core_tag
  GROUP BY g.post_id
),
rootcore AS (
  SELECT g.post_id,
         EXISTS (SELECT 1 FROM post_tag pt
                 JOIN tag_name tn ON tn.tag_id = pt.tag_id AND tn.ord = 0
                 WHERE pt.post_id = g.root AND tn.name = :core_tag) AS root_has_core
  FROM grp g
)
SELECT pp.post_id,
       pp.added_by,
       EXISTS (SELECT 1 FROM post_learning_exclusion ex
               WHERE ex.post_id = pp.post_id) AS learning_excluded,
       coalesce(t.tags, ARRAY[]::text[]) AS tags,
       coalesce(pn.any_present, false) AS core_any_present_pin,
       coalesce(pn.any_absent, false) AS core_any_absent_pin,
       rc.root_has_core,
       CASE WHEN CAST(:min_dim AS integer) IS NULL THEN true
            WHEN p.image_width IS NULL OR p.image_height IS NULL THEN NULL
            ELSE p.image_width >= CAST(:min_dim AS integer) AND p.image_height >= CAST(:min_dim AS integer)
       END AS dim_ok
FROM pool_post pp
JOIN post p ON p.id = pp.post_id
JOIN grp g ON g.post_id = pp.post_id
LEFT JOIN tagagg t ON t.post_id = pp.post_id
LEFT JOIN pinagg pn ON pn.post_id = pp.post_id
JOIN rootcore rc ON rc.post_id = pp.post_id
WHERE pp.pool_id = :pid
ORDER BY pp.ord
"""
