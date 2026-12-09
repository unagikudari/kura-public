"""Post detail (get_post) resolves exact-duplicate group tags and pins.

The list paths (load_post_tags / get_post_pin_states) already resolve
through the exact group root (dup_content). The detail handler selected
Post.tags raw and read only the post's own pins, so a duplicate and its
root disagreed between list and detail. get_post now goes through the
same resolution.
"""
from full_schema import cluster, load
from test_collector_next import run


def test_detail_tags_and_pins_resolve_through_exact_group():
    async def scenario(sessions):
        async with sessions.begin() as db:
            for statement in (
                """INSERT INTO pool_category(id,version,name,color,"default")
                   VALUES(803,1,'fixture','#fff',false)""",
                """INSERT INTO tag_category(id,name,color,"default",version,"order")
                   VALUES(9001,'general','#0288d1',false,1,13)""",
                """INSERT INTO tag(id,category_id,creation_time,version)
                   VALUES(9101,9001,now(),1),(9102,9001,now(),1),(9103,9001,now(),1)""",
                """INSERT INTO tag_name(tag_id,name,ord)
                   VALUES(9101,'alpha_root_only',0),(9102,'pig',0),(9103,'beta_dup_only',0)""",
                """INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type",duplicate_of)
                   VALUES(7101,1,now(),'safe','image','c7101',100,'ok','','image/png',NULL),
                         (7102,1,now(),'safe','image','c7102',100,'exact_dup','','image/png',7101)""",
                "INSERT INTO post_tag(post_id,tag_id) VALUES(7101,9101),(7102,9102),(7102,9103)",
                "INSERT INTO post_tag_pin(post_id,tag_id,state,pinned_by) VALUES(7101,9101,'present','owner')",
            ):
                await db.execute(text(statement))

        from api.routers.posts import get_post
        async with sessions() as db:
            dup = await get_post(7102, False, db, None, False)
            dup_names = {t.names[0] for t in dup.tags}
            assert {"alpha_root_only", "pig", "beta_dup_only"} <= dup_names
            by_name = {t.names[0]: t for t in dup.tags}
            assert by_name["alpha_root_only"].pinned == "present"
            root = await get_post(7101, False, db, None, False)
            root_names = {t.names[0] for t in root.tags}
            assert {"alpha_root_only", "pig", "beta_dup_only"} <= root_names

    from sqlalchemy import text
    with cluster() as (home, port):
        run(load(home, port, head=True), scenario)
