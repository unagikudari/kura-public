"""The human-support statistic counts the labels that may teach without scanning post_tag (#239): its rule
(dashboard_human_support.teaches, the crossdressing posts read once from the tags' index) gives the same counts as
post_exclusion.training_label on the real schema, and the plan reaches post_tag only by those tags' ids, never by a scan."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load


def test_teaches_matches_training_label_and_reads_post_tag_by_tag():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from api.services.dashboard_human_support import CROSSED, teaches
    from api.tagger_core.post_exclusion import training_label

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,6) i"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) "
                                  "SELECT i,(SELECT min(id) FROM tag_category),now(),1 FROM generate_series(1,4) i"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES (1,'1boy',0),(2,'otoko_no_ko',0),"
                                  "(3,'solo',0),(4,'trap',0)"))
            # posts 1 and 2 carry a crossdressing tag (one by each name); 3-6 do not
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (1,2),(2,4),(3,3),(4,3)"))
            await db.execute(text("INSERT INTO post_learning_exclusion(post_id) VALUES (5)"))
            # GT rows as the governed sync would leave them; the governance triggers are not what this test is about,
            # so this disposable cluster seeds them with triggers off for this one statement
            await db.execute(text("SET LOCAL session_replication_role = replica"))
            await db.execute(text("""INSERT INTO tagger_gt_label(tag,post_id,verdict,derived_from,tag_id)
                SELECT t.name, p, 'positive', 'human_correction', t.tag_id
                FROM generate_series(1,6) p CROSS JOIN (VALUES ('1boy',1),('solo',3)) t(name,tag_id)"""))
            await db.execute(text("SET LOCAL session_replication_role = origin"))
            rows = (await db.execute(text(f"""
                WITH {CROSSED}
                SELECT g.tag, count(*) FILTER (WHERE {teaches('g')}) AS new,
                              count(*) FILTER (WHERE {training_label('g')}) AS old
                FROM tagger_gt_label g GROUP BY g.tag ORDER BY g.tag"""), {"evaluation_audits": []})).all()
            # 1boy: posts 1, 2 crossdressed and 5 excluded drop out -> 3, 4, 6; solo: only 5 drops out
            assert [(r.tag, r.new, r.old) for r in rows] == [("1boy", 3, 3), ("solo", 5, 5)]
            await db.execute(text("ANALYZE"))
            await db.execute(text("SET enable_seqscan = off"))   # tiny tables: ask what the planner can use
            plan = "\n".join(r[0] for r in await db.execute(text(f"""EXPLAIN
                WITH {CROSSED} SELECT count(*) FROM tagger_gt_label g WHERE {teaches('g')}"""), {"evaluation_audits": []}))
            lines = plan.splitlines()
            assert not any("Seq Scan on post_tag" in line for line in lines), plan
            assert "tagger_human_review_event" not in plan, plan       # evaluation answers come in as a parameter
            scan = next(i for i, line in enumerate(lines) if " on post_tag cp" in line)
            assert "Index Cond: (tag_id = ANY" in lines[scan + 1], plan    # reached by the crossdressing tags' ids
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
