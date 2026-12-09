"""post_tag.origin (0240, owner 12-05 #173 (A)): a human path's kura.tag_actor gives 'human', an explicit origin is
kept, anything else is 'unknown' — never guessed; only known origins are accepted."""
from __future__ import annotations

import asyncio
import importlib

import pytest

from full_schema import cluster, load

migration = importlib.import_module("api.alembic.versions.0240_post_tag_origin")


def test_the_replica_takes_the_columns_and_the_migration_only_adds():
    assert "ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'unknown'" in migration.REPLICA_DDL
    assert migration.OLD_CODE_COMPATIBLE is True
    assert "NOT VALID" in "".join(migration.UPGRADE)          # no scan of the 68.8M existing rows


def test_origin_comes_from_the_writer_or_the_human_setting():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def origin(pid, tid):
            async with engine.connect() as db:
                return (await db.execute(text("SELECT origin, origin_ref, origin_unit FROM post_tag WHERE post_id=:p AND tag_id=:t"),
                                         {"p": pid, "t": tid})).one()

        async with engine.begin() as db:
            cat = (await db.execute(text("SELECT min(id) FROM tag_category"))).scalar()
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,4) i"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) SELECT i,:c,now(),1 FROM generate_series(901,904) i"), {"c": cat})
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) SELECT i+9000,i,'t'||i,0 FROM generate_series(901,904) i"))
        async with engine.begin() as db:                                   # a human path
            await db.execute(text("SELECT set_config('kura.tag_actor','human',true)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901)"))
        async with engine.begin() as db:                                   # the tagger names itself
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id,origin,origin_ref,origin_unit) VALUES (2,902,'tagger','release:7','page')"))
        async with engine.begin() as db:                                   # nobody says
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (3,903)"))
        assert await origin(1, 901) == ("human", None, None)
        assert await origin(2, 902) == ("tagger", "release:7", "page")
        assert await origin(3, 903) == ("unknown", None, None)
        with pytest.raises(Exception):
            async with engine.begin() as db:
                await db.execute(text("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (4,904,'guess')"))
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
