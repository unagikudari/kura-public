"""0242: post_tag's statement triggers lock the touched tag rows in id order before the count triggers run, so
completions sharing tags cannot deadlock on them (12-05, 66 deadlocks). The lock trigger fires first (name order) and
the counts stay right."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_the_lock_trigger_fires_first_and_counts_stay_right():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            names = [r[0] for r in (await db.execute(text(
                "SELECT tgname FROM pg_trigger WHERE tgrelid='post_tag'::regclass AND NOT tgisinternal "
                "AND tgtype & 1 = 0 AND tgtype & 4 = 4 ORDER BY tgname"))).all()]      # statement, INSERT
            assert names[0] == "a_post_tag_lock_tags_ins" and "trg_tag_post_count_ins_stmt" in names
            cat = (await db.execute(text("SELECT min(id) FROM tag_category"))).scalar()
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,3) i"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version,post_count) SELECT i,:c,now(),1,0 FROM generate_series(901,903) i"), {"c": cat})
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) SELECT i+9000,i,'t'||i,0 FROM generate_series(901,903) i"))
        async with engine.begin() as db:
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (1,903),(1,901),(2,902),(2,901),(3,901)"))
        async with engine.begin() as db:
            await db.execute(text("DELETE FROM post_tag WHERE post_id=3"))
        async with engine.connect() as db:
            counts = dict((await db.execute(text("SELECT id, post_count FROM tag WHERE id BETWEEN 901 AND 903"))).all())
        assert counts == {901: 2, 902: 1, 903: 1}
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
