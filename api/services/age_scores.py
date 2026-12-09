"""The tagger's scores for the age tags, written with each completion (#342 step 3, migration 0275).

A worker sends `age_scores: [{tag, score, threshold}]` for the age tags (age_tag), above and below the threshold. This
keeps the latest per post and tag in age_tag_score, skipping scores under tagger_config.age_score_floor. A name that is
not an age tag, or a score out of range, is counted and logged — never written, never a failed completion (an old or
wrong worker must not lose its tags over it).
"""
from __future__ import annotations

import logging

from sqlalchemy import text

log = logging.getLogger(__name__)

FLOOR_DEFAULT = 0.02

UPSERT = text("""
    INSERT INTO age_tag_score (post_id, tag_id, score, threshold, release_id, host, scored_at)
    SELECT :post, a.tag_id, :score, :threshold, :release, :host, now() FROM age_tag a WHERE a.tag_id = :tag_id
    ON CONFLICT (post_id, tag_id) DO UPDATE
       SET score = EXCLUDED.score, threshold = EXCLUDED.threshold, release_id = EXCLUDED.release_id,
           host = EXCLUDED.host, scored_at = EXCLUDED.scored_at""")
DROP_BELOW = text("DELETE FROM age_tag_score WHERE post_id = :post AND tag_id = ANY(:tag_ids)")
# #589: the completion that evaluated the post's age heads, even when every score is under the floor (0297)
PASS = text("""
    INSERT INTO age_score_pass (post_id, scored_at, release_id) VALUES (:post, now(), :release)
    ON CONFLICT (post_id) DO UPDATE SET scored_at = EXCLUDED.scored_at, release_id = EXCLUDED.release_id""")


async def record(db, post_id: int, scores, *, release_id: int | None, host: str | None) -> dict:
    """Write one completion's age scores. Returns counts: written, below_floor, unknown, invalid."""
    out = {"written": 0, "below_floor": 0, "unknown": 0, "invalid": 0}
    if not scores:
        return out
    tags = dict((await db.execute(text("SELECT name, tag_id FROM age_tag"))).all())
    floor = (await db.execute(text("SELECT value FROM tagger_config WHERE key = 'age_score_floor'"))).scalar()
    floor = FLOOR_DEFAULT if floor is None else float(floor)
    rows, below = [], []
    for s in scores:
        tag_id = tags.get(s.tag)
        if tag_id is None:
            out["unknown"] += 1
            continue
        if not (0 <= s.score <= 1 and 0 <= s.threshold <= 1):
            out["invalid"] += 1
            continue
        if s.score < floor:
            # a re-tag that now scores under the floor removes the old row: the table holds the latest score, and
            # a stale high score would keep the post in the most-uncertain questions
            below.append(tag_id)
            out["below_floor"] += 1
            continue
        rows.append({"post": post_id, "tag_id": tag_id, "score": float(s.score), "threshold": float(s.threshold),
                     "release": release_id, "host": host})
    if rows:
        await db.execute(UPSERT, rows)
        out["written"] = len(rows)
    if below:
        await db.execute(DROP_BELOW, {"post": post_id, "tag_ids": below})
    if rows or below:
        await _record_pass(db, post_id, release_id)
    if out["unknown"] or out["invalid"]:
        log.warning("age_scores post=%s host=%s: %d not an age tag, %d out of range (not written)",
                    post_id, host, out["unknown"], out["invalid"])
    return out


async def _record_pass(db, post_id: int, release_id: int | None) -> None:
    """Note that this completion evaluated the post's age heads; a database before 0297 has no table and skips it."""
    try:
        async with db.begin_nested():
            await db.execute(PASS, {"post": post_id, "release": release_id})
    except Exception as e:  # noqa: BLE001 - the record never fails a completion
        log.warning("age_score_pass post=%s not recorded: %s", post_id, str(e)[:160])
