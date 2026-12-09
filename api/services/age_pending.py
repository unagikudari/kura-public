"""One age gate: every post with an age question the owner has not answered 'not a child' (#194, 2026-12-05).

Since 1.486 the gate reads only the database: age_state (0235 — kept by triggers from age_question, where workers ask,
and age_answer, where only the owner answers; an answer covers the post's exact duplicates) — pending, child and
unknown are kept out. Since 12-05 22:2x (owner) nothing else: a tagger's `child` tag is a guess and no longer keeps a
post out — a teacher candidate carrying one is asked (reason tagger_youth_tag) and is pending until answered. The files below (AGE_SOURCES.json, the tag-findings lists, CHILD_SETS_WITHDRAWN.json) were moved
into age_question once by scripts/age_import.py and are no longer read by the gate; read_lists / read_withdrawn / ids_in
stay for that import. New questions go through POST /api/age/questions, never a file or a hand-registered review set.

Before 1.486 (kept for the record):
One age gate (kuralead 2026-11-30): every post someone flagged for the owner's age check and the owner has not cleared.

Why one place: on 11-30 a LoRA gate read only the flag lists whose file names matched `*age*.json` and missed
pov-child-flags (373 posts). The gate now asks Kura instead of choosing files itself.

The set is the union of
  - every list in the tag-findings directory that its declaration (AGE_SOURCES.json, one entry per file: "age" or
    "not_age") marks "age" — never chosen by file name; a file the declaration does not mention is reported as
    `unclassified`, so a new list cannot be missed silently; and
  - the unanswered members of Kura's `child` review sets,
minus the posts the owner cleared: a `child` pin with state absent (the owner's "not a child"). A post tagged or
pinned `child` stays in the set — it is decided, but it is still not a teacher image.

The owner's answer also covers the post's exact duplicates (owner 「当てはめていい」, 2026-12-03): post.status
'exact_dup' with duplicate_of — the same bytes — and nothing wider (not similar images, the same work, or a
censor variant). A post's own pin decides it as before; without one, a partner's pin carries over, `present`
before `absent` (the safe side), and the response names the post the owner answered (`carried_from_exact_dup`).

The lists come in a few shapes; `ids_in` reads each by its content, not its name.

A child set registered by mistake — no per-image reason to doubt the age — can be withdrawn (kuralead 2026-12-05, owner
「使っていい」: child sets go to the owner only with per-image evidence). WITHDRAWN names each such set with who decided
and why; its unanswered members stop counting. Retiring a set does not do this: a retired child set was usually
stopped for a reason, and its unanswered members stay pending (27 sets, 1005 posts on 12-05 — the owner's call).
An entry without a reason or a decider fails the whole gate closed."""
import json
import os
from pathlib import Path

from sqlalchemy import text

DECLARATION = "AGE_SOURCES.json"
WITHDRAWN = "CHILD_SETS_WITHDRAWN.json"
VERDICTS = {"yes", "no", "unclear"}
LIST_KEYS = ("needs_owner_review", "post_ids", "all")


def findings_dir():
    return Path(os.environ.get("KURA_AGE_FINDINGS_DIR") or Path.home() / "lora-data" / "tag-findings")


def _ints(values):
    out = set()
    for v in values:
        if isinstance(v, dict) and set(v) & {"id", "post_id"}:   # a row with its grounds: {"id": 1, "grounds": "..."}
            v = v.get("post_id", v.get("id"))
        if isinstance(v, bool):
            raise ValueError("boolean where a post id belongs")
        if isinstance(v, int) or (isinstance(v, str) and v.strip().isdigit()):
            out.add(int(v))
        else:
            raise ValueError(f"not a post id: {v!r}")
    return out


def ids_in(doc):
    """(post ids, how they were read) from one flag list's content. ValueError when the shape is not a list of posts."""
    if isinstance(doc, str):
        return {int(t) for t in doc.replace(",", " ").split() if t.strip().isdigit()}, "every id in the text"
    if isinstance(doc, list):
        return _ints(doc), "the list"
    if not isinstance(doc, dict):
        raise ValueError("not a list of posts")
    for key in LIST_KEYS:
        if isinstance(doc.get(key), list):
            return _ints(doc[key]), f"'{key}'"
    if isinstance(doc.get("posts"), (dict, list)):
        posts = doc["posts"]
        return _ints(posts.keys() if isinstance(posts, dict) else posts), "'posts'"
    if doc and all(isinstance(k, str) and k.isdigit() for k in doc):
        values = list(doc.values())
        if all(isinstance(v, dict) and v and all(isinstance(x, str) and x in VERDICTS for x in v.values())
               for v in values):
            # post -> {dataset: VLM child_depicted verdict}: a post is a flag when any verdict is not "no"
            return {int(k) for k, v in doc.items() if any(x != "no" for x in v.values())}, "VLM verdict not 'no'"
        return _ints(doc.keys()), "every post key"
    raise ValueError("no list of posts in it")


def read_lists(root):
    """{"post_ids": set, "sources": {file: {count, read_as}}, "unclassified": [...], "missing": [...], "unreadable": {...}}"""
    declared = json.loads((root / DECLARATION).read_text())
    if not isinstance(declared, dict) or not all(v in ("age", "not_age") for v in declared.values()):
        raise ValueError(f"{DECLARATION}: every entry must be 'age' or 'not_age'")
    present = {p.name for p in root.iterdir() if p.name not in (DECLARATION, WITHDRAWN) and not p.name.startswith(".")}
    ids, sources, unreadable = set(), {}, {}
    for name in sorted(n for n, kind in declared.items() if kind == "age" and n in present):
        path = root / name
        try:
            if path.is_dir():
                raise ValueError("a directory")
            raw = path.read_text()
            doc = json.loads(raw) if name.endswith(".json") else raw
            found, how = ids_in(doc)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            unreadable[name] = str(exc)[:200]
            continue
        ids |= found
        sources[name] = {"count": len(found), "read_as": how}
    return {"post_ids": ids, "sources": sources, "unreadable": unreadable,
            "unclassified": sorted(present - set(declared)),
            "missing": sorted(n for n, kind in declared.items() if kind == "age" and n not in present)}


CHILD_SET_UNANSWERED = """
SELECT DISTINCT m.post_id FROM tagger_review_set_member m
JOIN tagger_review_set q USING (queue_sha256)
JOIN tag_name tn ON tn.tag_id = q.tag_id AND tn.ord = 0 AND tn.name = 'child'
WHERE NOT EXISTS (SELECT 1 FROM tagger_review_member_answer e
                  WHERE e.queue_sha256 = m.queue_sha256 AND e.post_id = m.post_id)
  AND m.queue_sha256 <> ALL(CAST(:withdrawn AS text[]))
"""

CHILD_STATE = """
SELECT x.post_id, x.state FROM post_tag_pin x
JOIN tag_name tn ON tn.tag_id = x.tag_id AND tn.ord = 0 AND tn.name = 'child'
WHERE x.post_id = ANY(:ids)
UNION
SELECT pt.post_id, 'tagged' FROM post_tag pt
JOIN tag_name tn ON tn.tag_id = pt.tag_id AND tn.ord = 0 AND tn.name = 'child'
WHERE pt.post_id = ANY(:ids)
"""


EXACT_DUP_PINS = """
WITH flagged AS (SELECT unnest(CAST(:ids AS int[])) AS post_id),
grp AS (SELECT f.post_id, coalesce(CASE WHEN p.status IN ('exact_dup', 'pixel_dup') THEN p.duplicate_of END, p.id) AS root
        FROM flagged f JOIN post p ON p.id = f.post_id),
partner AS (SELECT g.post_id, g.root AS other FROM grp g WHERE g.root <> g.post_id
            UNION
            SELECT g.post_id, d.id FROM grp g JOIN post d ON d.duplicate_of = g.root AND d.status IN ('exact_dup', 'pixel_dup')
            WHERE d.id <> g.post_id)
SELECT pa.post_id, pa.other, x.state FROM partner pa
JOIN post_tag_pin x ON x.post_id = pa.other
JOIN tag_name tn ON tn.tag_id = x.tag_id AND tn.ord = 0 AND tn.name = 'child'
WHERE x.state IN ('present', 'absent')
"""


def decide(flagged, own, partners):
    """(cleared, child, carried) from each post's own child states and its exact_dup partners' pins.

    own: {post: {"present"|"absent"|"tagged", ...}}; partners: [(post, partner, "present"|"absent")].
    A post's own pin decides it; otherwise a partner's pin does, present before absent."""
    cleared = {i for i, st in own.items() if "absent" in st}
    child = {i for i, st in own.items() if st & {"present", "tagged"}} - cleared
    via = {}
    for post_id, other, state in partners:
        via.setdefault(post_id, {}).setdefault(state, set()).add(other)
    carried = []
    for post_id in sorted(set(via) & set(flagged)):
        if own.get(post_id, set()) & {"present", "absent"}:
            continue
        found = via[post_id]
        state = "present" if "present" in found else "absent"
        if state == "present":
            child.add(post_id)
        elif post_id not in child:   # a machine `child` tag is never cleared by a duplicate's answer
            cleared.add(post_id)
        else:
            continue
        carried.append({"post_id": post_id, "state": state, "answered_via": sorted(found[state])})
    return cleared, child, carried


def read_withdrawn(root):
    """{queue_sha256: entry} from WITHDRAWN; ValueError on any entry without a set, a reason or a decider."""
    path = root / WITHDRAWN
    if not path.exists():
        return {}
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict) or doc.get("schema") != "kura-child-sets-withdrawn/1" or not isinstance(doc.get("sets"), list):
        raise ValueError(f"{WITHDRAWN}: schema kura-child-sets-withdrawn/1 with a 'sets' list")
    out = {}
    for e in doc["sets"]:
        ref = e.get("queue_sha256") if isinstance(e, dict) else None
        if not (isinstance(ref, str) and len(ref) == 64 and all(c in "0123456789abcdef" for c in ref)
                and str(e.get("reason") or "").strip() and str(e.get("decided_by") or "").strip()):
            raise ValueError(f"{WITHDRAWN}: every entry needs a 64-hex queue_sha256, a reason and decided_by")
        out[ref] = e
    return out


# owner 2026-12-05 22:2x: the gate decides only by the owner's answers — a tagger's `child` tag no longer keeps a
# post out by itself (it is a guess, tag-evidence-rules); a teacher candidate with a tagger youth tag is ASKED
# (age_question reason tagger_youth_tag) and stays pending until the owner answers.
GATE = """
SELECT s.post_id, s.state FROM age_state s WHERE s.state IN ('pending', 'child', 'unknown')
"""


async def pending(db, root=None):
    """The gate, from age_state. Same response shape as before (kura-lora reads post_ids and child)."""
    rows = (await db.execute(text(GATE))).all()
    held = {}
    for post_id, state in rows:
        held[post_id] = "child" if state == "child" or held.get(post_id) == "child" else state
    cleared = (await db.execute(text("SELECT count(*) FROM age_state WHERE state = 'not_child'"))).scalar()
    post_ids = sorted(held)
    return {"schema": "kura-age-pending/1", "source": "age_state", "count": len(post_ids), "post_ids": post_ids,
            "child": sorted(p for p, st in held.items() if st == "child"),
            "unknown": sorted(p for p, st in held.items() if st == "unknown"),
            "cleared_by_owner": cleared, "carried_from_exact_dup": [], "from_child_sets": 0,
            "withdrawn_child_sets": [], "sources": {}, "unclassified": [], "unreadable": {}, "missing": [],
            "complete": True}
