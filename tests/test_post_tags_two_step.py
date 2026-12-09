"""/api/posts fills each post's tags in two indexed reads (post_tag for the page, then those tags by id) instead of
selectinload(Post.tags), whose post_tag ⋈ tag join the planner ran as a hash join over all of tag (kura-cc-tagger's
EXPLAIN 2026-12-05: 6.2 ms of each page on primary). The tags, their names, categories, counts and localizations must be
exactly what the join gave, in tag-id order (the order the join's index scan gave)."""
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import joinedload, selectinload

from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401
from api.db.models import Post, PostTag, Tag, TagCategory, TagLocalization, TagName, User
from api.routers import posts as P

T0 = datetime(2026, 1, 1)


def _old_options(localize):
    tags = selectinload(Post.tags).load_only(Tag.tag_id, Tag.post_count, raiseload=True)
    return (tags.raiseload("*"), tags.selectinload(Tag.names), tags.joinedload(Tag.category),
            tags.selectinload(Tag.localizations) if localize else tags.raiseload(Tag.localizations))


def _shape(post, localize):
    return [(t.tag_id, [n.name for n in t.names], t.category.name if t.category else None, t.post_count,
             sorted((l.locale, l.name) for l in t.localizations) if localize else None) for t in post.tags]


def test_two_step_tags_equal_the_join(search_database):
    async def scenario(sessions):
        engine = sessions.kw["bind"]
        metadata = sa.MetaData()
        for model in (User, Post, PostTag, Tag, TagName, TagCategory, TagLocalization):
            table = model.__table__.to_metadata(metadata)
            table.constraints = {c for c in table.constraints if not isinstance(c, sa.ForeignKeyConstraint)}
            table.foreign_keys.clear()
            for column in table.columns:
                column.foreign_keys.clear()
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
            post_t = metadata.tables["post"]
            for pid in (1, 2, 3):
                row = {"id": pid, "status": "ok", "safety": "safe", "type": "image", "creation_time": T0}
                for c in post_t.columns:
                    if not c.nullable and c.server_default is None and c.name not in row and not c.primary_key:
                        row[c.name] = 0 if isinstance(c.type, (sa.Integer, sa.BigInteger)) else (
                            False if isinstance(c.type, sa.Boolean) else T0 if isinstance(c.type, sa.DateTime) else "x")
                await conn.execute(post_t.insert(), row)
            cat = metadata.tables["tag_category"]
            req = {c.name for c in cat.columns if not c.nullable and c.server_default is None}
            for cid, name in ((1, "general"), (2, "character")):
                await conn.execute(cat.insert(), {k: v for k, v in {"id": cid, "name": name, "version": 1, "color": "#fff",
                                                                     "default": cid == 1, "order": cid, "ord": cid}.items()
                                                   if k in cat.c})
            for tid, cid, count in ((10, 1, 500), (11, 2, 3), (12, 1, 0), (13, 2, 77)):
                await conn.execute(sa.text("INSERT INTO tag (id, category_id, version, creation_time, post_count) "
                                           "VALUES (:i, :c, 1, :t, :n)"), {"i": tid, "c": cid, "t": T0, "n": count})
            n = 0
            for tid, names in ((10, ["long_hair", "長髪"]), (11, ["sakura_(sakura_wars)"]), (12, ["rare"]), (13, ["x", "y", "z"])):
                for ord_, name in enumerate(names):
                    n += 1
                    await conn.execute(sa.text("INSERT INTO tag_name (tag_name_id, tag_id, name, ord) VALUES (:n,:t,:m,:o)"),
                                       {"n": n, "t": tid, "m": name, "o": ord_})
            await conn.execute(sa.text("INSERT INTO tag_localization (tag_id, locale, name) VALUES "
                                       "(10,'ja','ロングヘア'),(13,'ja','エックス'),(13,'en','ex')"))
            await conn.execute(sa.text("INSERT INTO post_tag (post_id, tag_id) VALUES (1,13),(1,10),(1,11),(2,12)"))
        for localize in (False, True):
            async with sessions() as db:
                old = (await db.execute(sa.select(Post).options(*_old_options(localize)).order_by(Post.post_id))).scalars().unique().all()
                want = {p.post_id: sorted(_shape(p, localize)) for p in old}
            seen = []
            listen = lambda conn, cursor, statement, *a: seen.append(statement)
            sa.event.listen(engine.sync_engine, "before_cursor_execute", listen)
            try:
                async with sessions() as db:
                    new = (await db.execute(sa.select(Post).options(sa.orm.raiseload(Post.tags)).order_by(Post.post_id))).scalars().all()
                    await P.load_post_tags(db, new, localize)
                    got = {p.post_id: _shape(p, localize) for p in new}
            finally:
                sa.event.remove(engine.sync_engine, "before_cursor_execute", listen)
            assert got == want and got[3] == [] and [t[0] for t in got[1]] == [10, 11, 13]
            assert not any("JOIN tag " in s and "post_tag" in s for s in seen), seen
        async with sessions() as db:                            # an empty page reads nothing
            await P.load_post_tags(db, [], False)

    run(search_database, scenario)
