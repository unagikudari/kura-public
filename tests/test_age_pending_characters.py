"""Owner 12-06 12:0x: 『キャラタグはキャラの年齢を規定しない』 — the age gate never holds a post because of its character tag.
A character's open, minor or not_minor answer leaves the gate unchanged; only a post's own age_question / age_answer
count (1.549.1 held every post carrying the tag of a character whose question was open; reverted). Runs every
migration to head on a disposable PostgreSQL 18 cluster."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_a_character_question_or_answer_never_holds_a_post():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from api.services.age_pending import pending

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **params):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), params)
                return r.all() if r.returns_rows else []

        async def gate():
            async with engine.connect() as c:
                return await pending(c)

        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,3) i"""))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))
            await db.execute(text("INSERT INTO tag_category(id,name,color,version,\"default\",\"order\") "
                                  "VALUES (900,'character_t','#000',1,false,9) ON CONFLICT DO NOTHING"))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (801,900,now(),1),(802,900,now(),1)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (1,801),(2,801),(3,802)"))

        await run("INSERT INTO kura_character(key,label,tag_id) VALUES ('char_a','A',801),('char_b','B',802)")
        await run("INSERT INTO character_age_question(character_key,evidence,asked_by_user_id,via) "
                  "VALUES ('char_a','{\"canon\":\"school (test)\"}',92,'token'),('char_b','{\"canon\":\"y (test)\"}',92,'token')")
        assert (await gate())["post_ids"] == []                                    # open: nothing held
        await run("SELECT character_age_answer_record('char_b','minor','owner (test)',NULL,91,'session')")
        r = await gate()
        assert r["post_ids"] == [] and r["child"] == []                            # minor: still nothing derived
        await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) VALUES (3,'age_doubt','{\"kind\":\"face\"}',92,'token')")
        assert (await gate())["post_ids"] == [3]                                   # the post's own question holds it
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
