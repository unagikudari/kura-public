"""post_tagger_disagreement (0245): a tagger release disagrees with the person's FINAL word — a quick back-and-forth by
the person (add, remove, add) folds into the final word; a scripted sweep is not a person."""
from __future__ import annotations

import asyncio

from datetime import timedelta

from full_schema import cluster, load


def test_the_final_word_decides_and_back_and_forth_folds():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,3) i"""))
            audit = ("INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,added_tags,removed_tags,release_id,created_at) "
                     "VALUES (:p,:a,'x',:s,:add,:rem,:r,now() - CAST(:ago AS interval))")
            rows = [  # post 1: release 6 adds x; the person removes, adds back, removes within 30 s — final no
                (1, 'script', 'auto_tag', ['x'], [], None, timedelta(days=10)), (1, 'human', 'manual', [], ['x'], None, timedelta(days=5)),
                (1, 'human', 'manual', ['x'], [], None, timedelta(days=5, seconds=-10)), (1, 'human', 'manual', [], ['x'], None, timedelta(days=5, seconds=-20)),
                # post 2: release 6 passes without y, the person adds y, release 7 also passes without y later (not counted: after)
                (2, 'script', 'auto_tag', ['z'], [], None, timedelta(days=10)), (2, 'human', 'manual', ['y'], [], None, timedelta(days=5)),
                (2, 'script', 'auto_tag', [], [], None, timedelta(days=1)),
                # post 3: a scripted sweep removed x — not a person, so no disagreement
                (3, 'script', 'auto_tag', ['x'], [], None, timedelta(days=10)), (3, 'script', 'bulk_remove:policy', [], ['x'], None, timedelta(days=5))]
            for p, a, s, add, rem, r, ago in rows:
                await db.execute(text(audit), {"p": p, "a": a, "s": s, "add": add, "rem": rem, "r": r, "ago": ago})
        async with engine.connect() as db:
            got = sorted((await db.execute(text("SELECT post_id, tag, kind, release_id FROM post_tagger_disagreement"))).all())
        assert got == [(1, "x", "tagger_added_person_said_no", None), (2, "y", "tagger_missed_person_added", None)]
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
