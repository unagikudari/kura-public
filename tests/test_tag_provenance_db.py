"""GET /api/post/{id}/tag-provenance (#250) on the real schema: each tag's origin (0240), the disagreements absent
(available false) until kura-cc-tagger's view post_tagger_disagreement exists, then grouped per tag and kind with
their releases, the most frequent first. The view here is a stand-in of the agreed shape
(post_id, tag, kind, at, audit_id, release_id) — the real one is 0245's, its rows are tested with it."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from full_schema import cluster, load


def test_tag_provenance_on_the_real_schema():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.routers import tag_provenance as tp

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES (1,1,now(),'safe','image','x1',10,'ok','','image/png')"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (801,1,now(),1),(802,1,now(),1),(803,1,now(),1)"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES (801,'smile',0),(802,'1girl',0),(803,'solo',0),(803,'alone',1)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (1,801),(1,802),(1,803)"))
            await db.execute(text("UPDATE post_tag SET origin='human' WHERE tag_id=801"))
            await db.execute(text("UPDATE post_tag SET origin='source_author', origin_unit='work' WHERE tag_id=803"))

            # head has 0245's real view; this disposable database drops it to see the page before it exists
            await db.execute(text("DROP VIEW IF EXISTS post_tagger_disagreement CASCADE"))

        async def get():
            async with AsyncSession(engine) as db:
                return await tp.tag_provenance(1, SimpleNamespace(headers={}), db=db, user=None)

        out = await get()
        assert out["origins"]["smile"] == {"origin": "human", "unit": None}
        assert out["origins"]["solo"] == {"origin": "source_author", "unit": "work"}     # the first name only
        assert out["origins"]["1girl"]["origin"] == "unknown" and "alone" not in out["origins"]
        assert out["disagreements"] == {"available": False, "events": 0, "tags": []}
        assert out["candidates"] == []                                   # no character_candidate table yet

        # #403: the tagger's character candidates the post does not carry as a tag (0282's shape)
        async with engine.begin() as db:
            await db.execute(text("""CREATE TABLE IF NOT EXISTS character_candidate (post_id integer NOT NULL,
                tag_id integer NOT NULL, score real CHECK (score IS NULL OR (score >= 0 AND score <= 1)),
                release_id integer, produced_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (post_id, tag_id))"""))
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES (2,1,now(),'safe','image','x2',10,'ok','','image/png')"""))   # 0282's FK: the other post exists
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (804,1,now(),1),(805,1,now(),1)"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES (804,'reze',0),(805,'makima',0)"))
            await db.execute(text("INSERT INTO character_candidate(post_id,tag_id,score,release_id) VALUES "
                                  "(1,804,0.72,14),(1,805,NULL,NULL),(1,801,0.9,14),(2,804,0.5,14)"))
        out = await get()
        assert out["candidates"] == [{"tag": "reze", "score": 0.72, "release_id": 14},     # best first, unknown last;
                                     {"tag": "makima", "score": None, "release_id": None}]  # smile is a tag: not listed

        async with engine.begin() as db:
            await db.execute(text("""CREATE VIEW post_tagger_disagreement AS SELECT * FROM (VALUES
                (1, '1girl', 'tagger_added_person_said_no', now() - interval '2 days', 10::bigint, 13),
                (1, '1girl', 'tagger_added_person_said_no', now() - interval '1 day', 11::bigint, 14),
                (1, '1girl', 'tagger_added_person_said_no', now() - interval '20 hours', 15::bigint, 14),   -- rel14's retry: a row, not a release
                (1, '1girl', 'tagger_missed_person_added', now(), 12::bigint, 14),
                (1, 'smile', 'tagger_added_person_said_no', now(), 13::bigint, NULL),
                (2, 'smile', 'tagger_added_person_said_no', now(), 14::bigint, 13))
                AS v(post_id, tag, kind, at, audit_id, release_id)"""))
        out = await get()
        d = out["disagreements"]
        assert d["available"] and d["events"] == 4                      # releases, not the view's 5 rows
        first = d["tags"][0]
        assert (first["tag"], first["kind"], first["n"], first["rows"], first["releases"]) == ("1girl", "tagger_added_person_said_no", 2, 3, [13, 14])
        assert {(t["tag"], t["n"], tuple(t["releases"])) for t in d["tags"][1:]} == {("1girl", 1, (14,)), ("smile", 1, ())}
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
