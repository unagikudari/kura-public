"""Content-level tag/pin resolution across exact duplicates (read-time).

Precedent: api/services/age_pending.py EXACT_DUP_PINS + decide() — a post's
own pin decides; otherwise an exact partner's pin carries (present before
absent), named via the answering post. This module generalizes that rule
from the single 'child' tag to every tag, and adds the effective tag set
as the union across the exact group {root} + its exact_dup partners.

exact_dup groups share proven original bytes; pixel_dup groups share
pixels (a re-encode of the same picture) without proven byte identity.
near_dup never joins a group (similar images are not the same picture).
No writes; callers keep their own rows as the record.
"""

_GROUP = """
WITH flagged AS (SELECT unnest(CAST(:ids AS int[])) AS post_id),
grp AS (SELECT f.post_id,
               coalesce(CASE WHEN p.status IN ('exact_dup', 'pixel_dup') THEN p.duplicate_of END, p.id) AS root
        FROM flagged f JOIN post p ON p.id = f.post_id),
member AS (SELECT g.post_id, g.post_id AS member_id FROM grp g
           UNION
           SELECT g.post_id, g.root FROM grp g
           UNION
           SELECT g.post_id, d.id FROM grp g
           JOIN post d ON d.duplicate_of = g.root AND d.status IN ('exact_dup', 'pixel_dup'))
"""

# Effective tags: union of post_tag across the exact group, per flagged post.
CONTENT_TAGS_SQL = _GROUP + """
SELECT DISTINCT m.post_id, pt.tag_id
FROM member m JOIN post_tag pt ON pt.post_id = m.member_id
ORDER BY m.post_id, pt.tag_id
"""

# Partner pins: every pin row in the group, so the caller can apply
# own-first / present-before-absent without a second round trip.
CONTENT_PINS_SQL = _GROUP + """
SELECT m.post_id, m.member_id, tn.name, x.state
FROM member m
JOIN post_tag_pin x ON x.post_id = m.member_id
JOIN tag_name tn ON tn.tag_id = x.tag_id AND tn.ord = 0
"""


def group_root(post_id, status, duplicate_of):
    """The grp rule from age_pending: a duplicate resolves to its root post."""
    if status in ("exact_dup", "pixel_dup") and duplicate_of:
        return duplicate_of
    return post_id


def resolve_pins(rows):
    """Effective pin state per (post_id, tag_name) from grouped pin rows.

    rows: iterable of (post_id, member_id, tag_name, state) — one post's
    group members included, member_id == post_id is the post's own row.
    Own pin wins; otherwise present beats absent; ties keep the smallest
    answering member id. Returns ({(post, tag): state}, [(post, tag, state, via)]).
    """
    own = {}
    partner = {}
    for post_id, member_id, tag_name, state in rows:
        if state not in ("present", "absent"):
            continue
        key = (post_id, tag_name)
        if member_id == post_id:
            own[key] = state
        else:
            partner.setdefault(key, []).append((member_id, state))
    effective = {}
    carried = []
    for key in sorted(set(own) | set(partner)):
        if key in own:
            effective[key] = own[key]
            continue
        cands = partner[key]
        state = "present" if any(s == "present" for _, s in cands) else "absent"
        via = sorted(m for m, s in cands if s == state)
        effective[key] = state
        carried.append((key[0], key[1], state, via))
    return effective, carried


def classify_collision(original_digest_a, original_digest_b):
    """Status for a rendition-digest collision (backfill_media Pass 2).

    A shared rendition digest proves identical pixels, not identical
    original bytes: the same picture re-encoded (png vs webp) collides
    while its originals differ. exact_dup is reserved for proven
    original byte equality (both digests present and equal); differing
    or unverifiable originals are pixel_dup.
    """
    return classify_collision_sets(
        {original_digest_a} if original_digest_a is not None else set(),
        {original_digest_b} if original_digest_b is not None else set())


def classify_collision_sets(digests_a, digests_b):
    """classify_collision over each post's SET of retained-original digests.

    A post may retain several original files (e.g. the jpg and the png of
    the same picture); which one an index happens to pick first is not a
    fact. Byte equality is proven iff SOME retained file of one post is
    byte-identical to SOME retained file of the other (475310/916072:
    both retain the same jpg bytes while their recorded DB digests point
    at different renditions). Disjoint or unverifiable sets are pixel_dup.
    """
    if digests_a and digests_b and not digests_a.isdisjoint(digests_b):
        return "exact_dup"
    return "pixel_dup"
