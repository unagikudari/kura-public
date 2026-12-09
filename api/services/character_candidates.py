"""The tagger's character output as candidates (#238, migration 0282).

A completion's character tags (category character in its tags, with their scores from `character_scores` when the
worker sends them) replace the post's candidates: the latest output stands, a character the tagger no longer sees on the
post leaves. Nothing is written where a person pinned the tag absent — a person's "no" is not undone by an estimate.
Phase 1 writes this beside post_tag; nothing reads it yet but the search to come.
"""
from __future__ import annotations

from sqlalchemy import text

UPSERT = text("""
    INSERT INTO character_candidate (post_id, tag_id, score, release_id, produced_at)
    SELECT :post, n.tag_id, :score, :release, now() FROM tag_name n
    JOIN tag t ON t.id = n.tag_id JOIN tag_category k ON k.id = t.category_id AND k.name = 'character'
    WHERE n.name = :name
      AND EXISTS (SELECT 1 FROM post WHERE id = :post)
      AND NOT EXISTS (SELECT 1 FROM post_tag_pin p WHERE p.post_id = :post AND p.tag_id = n.tag_id AND p.state = 'absent')
    ON CONFLICT (post_id, tag_id) DO UPDATE SET score = EXCLUDED.score, release_id = EXCLUDED.release_id,
                                             produced_at = EXCLUDED.produced_at""")
DROP_OTHERS = text("""
    DELETE FROM character_candidate c WHERE c.post_id = :post
      AND c.tag_id NOT IN (SELECT n.tag_id FROM tag_name n WHERE n.name = ANY(:names))""")


async def available(db) -> bool:
    """Whether this database has the table (0282). A schema before it — or a test double that cannot say — writes no
    candidates: the completion itself must never fail over them."""
    result = await db.execute(text("SELECT to_regclass('public.character_candidate') IS NOT NULL"))
    scalar = getattr(result, "scalar", None)
    return bool(scalar()) if callable(scalar) else False


async def record(db, post_id: int, tags, scores, *, release_id: int | None) -> int:
    """tags: the completion's TagItems; scores: {name: score} (may lack names — their score is then unknown)."""
    if not await available(db):
        return 0
    names = [t.name for t in tags or [] if (getattr(t, "category", None) or "") == "character"]
    by_name = {}
    for s in scores or []:
        if 0 <= s.score <= 1:
            by_name[s.tag] = float(s.score)
    for name in names:
        await db.execute(UPSERT, {"post": post_id, "name": name, "score": by_name.get(name), "release": release_id})
    await db.execute(DROP_OTHERS, {"post": post_id, "names": names})
    return len(names)
