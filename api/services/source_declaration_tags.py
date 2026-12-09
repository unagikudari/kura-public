"""The ai-generated tag from a source's own AI declaration (#584, the lead 12-07).

sync(db, post_id): the post carries ai-generated with origin 'source_declaration' while any site's current
ai_generated reading (post_declared_ai, 0290) is 'ai', and loses that row when none is. Only our own row is
removed: a human's or the tagger's ai-generated stays, with its origin. A human who removed the tag pinned it
absent, and the pin guard drops our insert, so a human's removal wins. Each change writes one post_tag_audit row.
Called in the declaration's own transaction (api/routers/source_declarations.py) and by
scripts/source_declaration_tags.py for the posts declared before.
"""
from __future__ import annotations

from sqlalchemy import text

TAG = "ai-generated"
ORIGIN = "source_declaration"


async def sync(db, post_id: int) -> str | None:
    """'added', 'removed' or None (nothing changed)."""
    tag_id = (await db.execute(text("SELECT tag_id FROM tag_name WHERE name = :n"), {"n": TAG})).scalar_one_or_none()
    if tag_id is None:
        return None
    declared = (await db.execute(text(
        "SELECT d.site, c.work_ref FROM post_declared_ai d "
        "JOIN post_source_declaration_current c ON c.post_id = d.post_id AND c.site = d.site AND c.key = 'ai_generated' "
        "WHERE d.post_id = :p AND d.value = 'ai' ORDER BY d.site LIMIT 1"), {"p": post_id})).first()
    if declared is not None:
        site = declared[0]
        changed = (await db.execute(text(
            "INSERT INTO post_tag (post_id, tag_id, locked, origin, origin_ref, origin_unit) "
            "VALUES (:p, :t, false, :o, :ref, 'work') ON CONFLICT (post_id, tag_id) DO NOTHING RETURNING tag_id"),
            {"p": post_id, "t": tag_id, "o": ORIGIN, "ref": f"{declared[0]}:{declared[1]}"})).first()
        what, added, removed = "added", [TAG], []
    else:
        changed = (await db.execute(text(
            "DELETE FROM post_tag WHERE post_id = :p AND tag_id = :t AND origin = :o RETURNING split_part(origin_ref, ':', 1)"),
            {"p": post_id, "t": tag_id, "o": ORIGIN})).first()
        what, added, removed = "removed", [], [TAG]
        site = changed[0] if changed is not None else None
    if changed is None:
        return None
    await db.execute(text(
        "INSERT INTO post_tag_audit (post_id, actor_type, actor_id, source, added_tags, removed_tags) "
        "VALUES (:p, 'script', :o, :src, :a, :r)"),
        {"p": post_id, "o": ORIGIN, "src": f"{ORIGIN}:{site}", "a": added, "r": removed})
    return what
