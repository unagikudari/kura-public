"""The lora extension's pool annotation behind the pool card's trained badge.

annotate_pools (api/optional/lora.py, composed from kura-lora) rolls the
authoritative lora_post rows up per pool through the lora_pool view: a pool
with trained posts reports them (distinct count + top loras by image
count); a pool without any is absent, so core renders no badge. Skipped
where the extension is not composed into this tree.
"""
import pytest
from sqlalchemy import text

from full_schema import cluster, load
from test_collector_next import run


def test_annotate_pools_reports_trained_posts_only():
    mod = pytest.importorskip('api.optional.lora')
    if not hasattr(mod, 'annotate_pools'):
        pytest.skip('composed lora extension predates annotate_pools')

    async def scenario(sessions):
        async with sessions.begin() as db:
            for statement in (
                """INSERT INTO pool_category(id,version,name,color,"default")
                   VALUES(801,1,'fixture','#fff',false)""",
                """INSERT INTO pool(id,category_id,version,creation_time)
                   VALUES(501,801,1,now()),(502,801,1,now())""",
                """INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                   VALUES(701,1,now(),'safe','image','c701',100,'ok','','image/png'),
                         (702,1,now(),'safe','image','c702',100,'ok','','image/png'),
                         (703,1,now(),'safe','image','c703',100,'ok','','image/png')""",
                'INSERT INTO pool_post(pool_id,post_id,ord) VALUES(501,701,0),(501,702,1),(502,703,0)',
            ):
                await db.execute(text(statement))
            model_id = (await db.execute(text(
                "INSERT INTO lora_model(name) VALUES('fixture') RETURNING id"))).scalar()
            await db.execute(text(
                'INSERT INTO lora_post(lora_id,post_id) VALUES(:m,701),(:m,702)'), {'m': model_id})

        async with sessions() as db:
            annotated = await mod.annotate_pools(db, [501, 502])
            assert annotated == {501: {'trained': {
                'postCount': 2,
                'loras': [{'id': model_id, 'name': 'fixture', 'imageCount': 2}],
            }}}
            assert await mod.annotate_pools(db, []) == {}

    with cluster() as (home, port):
        run(load(home, port), scenario)
