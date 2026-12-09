"""Small request-local search sets preserve the relational search contract."""
import itertools
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import pytest
import sqlalchemy as sa
from test_collector_next import postgres, run  # noqa:F401
from api.db.models import Base
from scripts.collector_next_backup import pg_environment
from api.routers import pools as P


@pytest.fixture
def search_database(postgres):
    # Public ORM tables must not leak into other collector tests sharing the
    # temporary PostgreSQL server (notably authentication's minimal user table).
    name = 'pool_search_' + uuid4().hex
    env = pg_environment(postgres)
    subprocess.run(['psql','-X','-v','ON_ERROR_STOP=1','-c',f'CREATE DATABASE {name}'],
                   env=env,check=True,capture_output=True)
    try:
        yield postgres.replace('/postgres?', f'/{name}?')
    finally:
        subprocess.run(['psql','-X','-v','ON_ERROR_STOP=1','-c',f'DROP DATABASE {name}'],
                       env=env,check=True,capture_output=True)


def test_search_scope_equivalence_and_bounded_fallback(search_database, monkeypatch):
    from api import extension_hooks
    monkeypatch.setattr(extension_hooks, 'installed', lambda: {})  # this schema is core's ORM only
    async def scenario(sessions):
        engine = sessions.kw['bind']
        metadata = sa.MetaData()
        for model in Base.metadata.tables.values():
            table = model.to_metadata(metadata)
            table.constraints = {c for c in table.constraints if not isinstance(c, sa.ForeignKeyConstraint)}
            table.foreign_keys.clear()
            for column in table.columns:
                column.foreign_keys.clear()
        async with engine.begin() as db:
            await db.run_sync(metadata.create_all)
            statements = [
                "INSERT INTO pool_category(id,version,name,color,\"default\") VALUES(1,1,'default','#fff',true)",
                "INSERT INTO tag_category(id,version,name,color,\"default\",\"order\") VALUES(1,1,'default','#fff',true,0)",
                "INSERT INTO tag(id,category_id,version,creation_time,post_count) VALUES(1,1,1,now(),2)",
                "INSERT INTO tag_name(tag_id,name,ord) VALUES(1,'artist',0),(1,'alias',1)",
                "INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,\"mime-type\") SELECT i,1,now(),CASE WHEN i%2=1 THEN 'safe' ELSE 'unsafe' END,'image',i::text,i*100,CASE WHEN i=4 THEN 'pending' ELSE 'ok' END,'','image/png' FROM generate_series(1,4)i",
                "INSERT INTO post_tag(post_id,tag_id,locked) VALUES(3,1,false),(4,1,false)",
                "INSERT INTO pool(id,category_id,version,creation_time,last_edit_time,cover_post_id,verify_status,meta_tagging_status,meta_tagging_attempts) SELECT i,1,1,'2026-01-01','2026-01-02',CASE WHEN i=3 THEN NULL WHEN i=2 THEN 3 WHEN i=8 THEN 2 ELSE 1 END,CASE WHEN i=5 THEN 'pending' WHEN i=6 THEN 'excluded' END,'pending',0 FROM generate_series(1,8)i",
                "INSERT INTO pool_name(pool_name_id,pool_id,name,ord) SELECT i,i,CASE WHEN i=2 THEN 'unrelated' WHEN i=7 THEN 'other' WHEN i IN (4,5) THEN 'seed artist '||i ELSE 'artist '||i END,0 FROM generate_series(1,8)i",
                "INSERT INTO pool_name(pool_name_id,pool_id,name,ord) VALUES(20,1,'alternate artist',1)",
                "INSERT INTO pool_post(pool_id,post_id,ord) VALUES(1,1,0),(1,2,1),(2,3,0),(2,4,1),(4,1,0),(5,1,0),(6,1,0),(7,1,0),(8,2,0)",
            ]
            for statement in statements:
                await db.execute(sa.text(statement))
        async with sessions() as db:
            resolved = await P._resolve_pool_query_tags(db, ['ARTIST','alias','missing'])
            assert resolved == {'artist':[1], 'alias':[1], 'missing':[]}
            for query in ('artist','tag:alias','name:artist','artist name:unrelated','missing'):
                terms = P._parse_pool_query(query)
                for hide in (False,True):
                    legacy = P._apply_pool_filters(sa.select(P.Pool.pool_id),*terms,hide)
                    actual = P._apply_pool_filters(sa.select(P.Pool.pool_id),*terms,hide,resolved)
                    assert set((await db.execute(actual)).scalars()) == set((await db.execute(legacy)).scalars())
        optimized = P._pool_search_candidates
        P._candidate_memo.clear(); monkeypatch.setattr(P,'CANDIDATE_TTL_S',0)    # each case computes its own
        async def relational(db, base):
            return None
        async with sessions() as db:
            for query, safe, hide, empty in itertools.product(
                    ('artist', 'tag:alias', 'name:artist', 'artist name:unrelated', 'missing', ''),
                    (False, True), (False, True), (False, True)):
                for sort, direction, offset in (('updated','desc',0), ('id','asc',1)):
                    args = dict(query=query,safe=safe,hide_verify=hide,include_empty=empty,
                                sort=sort,dir=direction,offset=offset,limit=2,db=db)
                    monkeypatch.setattr(P,'_pool_search_candidates',relational)
                    expected = await P.list_pools(**args)
                    monkeypatch.setattr(P,'_pool_search_candidates',optimized)
                    actual = await P.list_pools(**args)
                    assert actual.model_dump() == expected.model_dump(), args
            args = dict(query='tag:artist',safe=False,hide_verify=True,include_empty=False,
                        sort='id',dir='asc',offset=0,limit=40,db=db)
            actual = await P.list_pools(**args)
            assert actual.total == 1 and actual.totalBytes == 300
            assert [r.id for r in actual.results] == [2]
            # The candidates are the whole set, computed once: never truncated, whatever the limit (#254).
            base = sa.select(P.Pool)
            monkeypatch.setattr(P,'POOL_SEARCH_CANDIDATE_LIMIT',1)
            assert len(await optimized(db,base)) == 8
            args['query']='artist'
            monkeypatch.setattr(P,'_pool_search_candidates',relational)
            expected = await P.list_pools(**args)
            monkeypatch.setattr(P,'_pool_search_candidates',optimized)
            broad = (await P.list_pools(**args)).model_dump()
            # a search keeping more pools than the limit: same total and page, no total size (it is no use in a list)
            assert broad['totalBytes'] == 0 and {**broad, 'totalBytes': expected.totalBytes} == expected.model_dump()
    run(search_database,scenario)


def test_hidden_pools_are_excluded_from_discovery_and_activity(search_database, monkeypatch):
    from api import extension_hooks
    from api.routers.activity import activity
    from api.routers.tags import discover_tag_links, list_tag_links

    monkeypatch.setattr(extension_hooks, 'installed', lambda: {})
    owner = SimpleNamespace(rank='administrator')
    async def scenario(sessions):
        metadata = sa.MetaData()
        for model in Base.metadata.tables.values():
            table = model.to_metadata(metadata)
            table.constraints = {c for c in table.constraints if not isinstance(c, sa.ForeignKeyConstraint)}
            table.foreign_keys.clear()
            for column in table.columns:
                column.foreign_keys.clear()
        async with sessions.kw['bind'].begin() as db:
            await db.run_sync(metadata.create_all)
            for statement in (
                "INSERT INTO tag_category(id,version,name,color,\"default\",\"order\") VALUES(1,1,'artist','#fff',true,0)",
                "INSERT INTO tag(id,category_id,version,creation_time) VALUES(1,1,1,now())",
                "INSERT INTO tag_name(tag_id,name,ord) VALUES(1,'example_artist',0)",
                "INSERT INTO pool(id,category_id,version,creation_time,hidden,meta_tagging_status,meta_tagging_attempts) VALUES(1,1,1,now(),true,'pending',0),(2,1,1,now(),false,'pending',0)",
                "INSERT INTO pool_name(pool_name_id,pool_id,name,ord) VALUES(1,1,'example hidden',0),(2,2,'example visible',0)",
                "INSERT INTO tag_link(tag_id,platform,url,pool_id) VALUES(1,'example','https://example.org/hidden',1),(1,'example','https://example.org/visible',2),(1,'example','https://example.org/external',NULL)",
                "INSERT INTO post(id,version,creation_time,primary_pool_id,safety,type,checksum,file_size,status,flags,\"mime-type\") SELECT i,1,timezone('UTC',now()),1,'safe','image',i::text,100,'ok','','image/png' FROM generate_series(1,2)i",
                "INSERT INTO pool_post(pool_id,post_id,ord) VALUES(1,1,0),(1,2,1),(2,2,0)",
                "UPDATE pool SET cover_post_id=1",
                "INSERT INTO post_tag(post_id,tag_id,locked) VALUES(1,1,false),(2,1,false)",
            ):
                await db.execute(sa.text(statement))
        async with sessions() as db:
            args = dict(query='example', offset=0, limit=40, include_empty=True, hide_verify=False,
                        sort='id', dir='asc', safe=False, db=db)
            for query in ('example', ''):
                listing = await P.list_pools(**dict(args, query=query))
                assert listing.total == 1
                [pool] = listing.results
                assert pool.id == 2 and pool.thumbnailUrl == '/api/post/2/thumbnail'
            from api.services.tag_thumbnails import representatives
            assert await representatives(db, [1]) == {1: 2}
            links = await discover_tag_links(None, None, None, None, None, 200, db)
            assert {(link['poolId'], link['poolCover']) for link in links} == {(None, None), (2, '/api/post/2/thumbnail')}
            links = await list_tag_links('example_artist', db)
            assert {link['url'].rsplit('/', 1)[-1] for link in links} == {'visible', 'external'}
            since = datetime.now(timezone.utc) - timedelta(minutes=1)
            events = (await activity(since=since, user=owner, db=db))['events']
            assert [(e['pool_id'], e['post_ids']) for e in events] == [(2, [2])]

    run(search_database, scenario)


def test_a_search_is_remembered_for_minutes(monkeypatch):
    import asyncio
    from api.routers import pools as P
    calls = []
    async def fake(db, base):
        calls.append(1); return [3, 2, 1]
    monkeypatch.setattr(P, '_pool_search_candidates', fake)
    P._candidate_memo.clear()
    key = ('censored', False, False, False)
    assert asyncio.run(P._remembered_candidates(None, None, key)) == [3, 2, 1]
    assert asyncio.run(P._remembered_candidates(None, None, key)) == [3, 2, 1] and len(calls) == 1
    asyncio.run(P._remembered_candidates(None, None, ('censored', True, False, False)))
    assert len(calls) == 2                                  # safe mode is its own search
    monkeypatch.setattr(P, 'CANDIDATE_TTL_S', 0)
    asyncio.run(P._remembered_candidates(None, None, key))
    assert len(calls) == 3
    P._candidate_memo.clear()
