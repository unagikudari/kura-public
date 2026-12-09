"""Small display rows remain exact while unrelated tag edits leave them untouched."""
import asyncio
from sqlalchemy import text
from test_collector_next import postgres,run  # noqa:F401
from test_pool_search_candidates import search_database  # noqa:F401
from api.read_models.post_listing import ARCHIVE_SCHEMA,SCHEMA,VISIBILITY_SCHEMA,totals,rebuild


async def setup(sessions):
    async with sessions.begin() as db:
        for q in ('CREATE TABLE post(id int PRIMARY KEY,status text,safety varchar(32),file_size bigint,tags text[])',
                  'CREATE TABLE tag_name(tag_id int,name text,ord int)',
                  'CREATE TABLE post_tag(post_id int,tag_id int)',
                  'CREATE TABLE tag(id int PRIMARY KEY)', 'INSERT INTO tag VALUES (1),(2)',
                  'CREATE TABLE pool(id int PRIMARY KEY,hidden boolean NOT NULL DEFAULT false)',
                  'CREATE TABLE pool_post(pool_id int,post_id int,ord int)',
                  "INSERT INTO post VALUES(1,'ok','safe',10,'{}'),(2,'ok','unsafe',20,'{}'),(3,'pending','safe',30,'{}'),(4,'ok',NULL,NULL,'{}')",
                  "INSERT INTO tag_name VALUES(1,'advertisement',0),(2,'alias',0)",
                  'INSERT INTO post_tag VALUES(2,1),(2,1)',
                  # the archive's inputs (0223), as the listing row's archived flag reads them
                  'CREATE TABLE IF NOT EXISTS post_archive(post_id int PRIMARY KEY, always boolean NOT NULL DEFAULT false)',
                  'CREATE TABLE IF NOT EXISTS kura_switch(name text PRIMARY KEY, enabled boolean NOT NULL)'):
            await db.execute(text(q))
        for schema in (SCHEMA,VISIBILITY_SCHEMA,ARCHIVE_SCHEMA):
            for q in schema.read_text().split('-- statement-break'):
                if q.strip():await db.execute(text(q))


async def equal(db):
    for safe in (False,True):
        # visible: listed (status ok), not only in hidden pools, no tag that tag_policy hides (by tag identity)
        q="""SELECT count(*),coalesce(sum(p.file_size),0) FROM post p WHERE p.status='ok'
           AND NOT EXISTS (SELECT 1 FROM post_tag pt JOIN tag_policy tp ON tp.tag_id=pt.tag_id
                           WHERE pt.post_id=p.id AND tp.hide_from_listing)
           AND NOT (EXISTS (SELECT 1 FROM pool_post pp JOIN pool o ON o.id=pp.pool_id WHERE pp.post_id=p.id AND o.hidden)
                    AND NOT EXISTS (SELECT 1 FROM pool_post pp JOIN pool o ON o.id=pp.pool_id
                                    WHERE pp.post_id=p.id AND NOT o.hidden))"""+(" AND p.safety='safe'" if safe else '')
        expected=(await db.execute(text(q))).one()
        assert await totals(db,safe)==tuple(map(int,expected))
    diff=(await db.execute(text("""WITH expected AS (SELECT id,safety,file_size FROM post WHERE status='ok'),
      missing AS (SELECT * FROM expected EXCEPT ALL SELECT post_id,safety,file_size FROM post_listing),
      extra AS (SELECT post_id,safety,file_size FROM post_listing EXCEPT ALL SELECT * FROM expected)
      SELECT (SELECT count(*) FROM missing)+(SELECT count(*) FROM extra)"""))).scalar_one()
    assert diff==0


def test_projection_seed_changes_aliases_deletes_and_rebuild(search_database):
    async def scenario(sessions):
        await setup(sessions)
        async with sessions.begin() as db:
            await equal(db)
            before=(await db.execute(text('SELECT ctid::text FROM post_listing WHERE post_id=1'))).scalar_one()
            await db.execute(text("UPDATE post SET tags=ARRAY['new'] WHERE id=1"))
            assert (await db.execute(text('SELECT ctid::text FROM post_listing WHERE post_id=1'))).scalar_one()==before
            for q in ("UPDATE post SET file_size=15 WHERE id=1", "UPDATE post SET safety='safe' WHERE id=2",
                      "UPDATE post SET status='ok' WHERE id=3", "UPDATE post SET status='lost' WHERE id=1",
                      "UPDATE tag_name SET name='different' WHERE tag_id=1", "UPDATE tag_name SET name='advertisement' WHERE tag_id=2",
                      "UPDATE post SET id=5 WHERE id=3", "DELETE FROM post WHERE id=4",
                      "INSERT INTO post VALUES(6,'ok','safe',60,'{}')",
                      "INSERT INTO pool VALUES (7,false),(8,true)", "INSERT INTO pool_post VALUES (8,6,0),(7,2,0),(8,2,1)",
                      "UPDATE pool SET hidden=true WHERE id=7", "DELETE FROM pool_post WHERE pool_id=7",
                      "UPDATE pool SET hidden=false WHERE id=8",
                      "INSERT INTO tag_policy VALUES (2,true,'test')", "INSERT INTO post_tag VALUES (6,2)",
                      "DELETE FROM tag_policy WHERE tag_id=2", "DELETE FROM post_tag WHERE tag_id=1"):
                await db.execute(text(q));await equal(db)
            await db.execute(text('DELETE FROM post_listing WHERE post_id=6'))
            assert (await rebuild(db))['rows']==3
            await equal(db)
    run(search_database,scenario)


def test_independent_posts_do_not_share_an_aggregate_writer_lock(search_database):
    async def scenario(sessions):
        await setup(sessions)
        async with sessions.begin() as first:
            await first.execute(text('UPDATE post SET file_size=11 WHERE id=1'))
            async with sessions.begin() as second:
                await second.execute(text("SET LOCAL lock_timeout='250ms'"))
                await second.execute(text('UPDATE post SET file_size=22 WHERE id=2'))
        async with sessions.begin() as db:await equal(db)
    run(search_database,scenario)


def test_shared_totals_are_exact_until_the_listing_changes(search_database, tmp_path):
    """/api/posts reads the listing totals from a snapshot shared by every API worker (the scan took 64–68 ms of each
    request, kuralead 2026-12-04). Exact while post_listing has not changed since the snapshot; right after a change
    (an owner's delete or upload) the old numbers come marked approximate and a refresh starts, which makes them exact
    again."""
    from api.read_models.post_listing import totals_cached

    async def scenario(sessions):
        await setup(sessions)
        path = tmp_path / 'totals.json'
        async with sessions() as db:
            assert await totals_cached(db, False, path=path) == (*(await totals(db, False)), False)
            assert await totals_cached(db, True, path=path) == (*(await totals(db, True)), False)
        before = (await totals_cached_fresh(sessions, path))
        async with sessions.begin() as db:
            await db.execute(text("INSERT INTO post VALUES(9,'ok','safe',90,'{}')"))
        async with sessions() as db:
            await db.execute(text('SELECT pg_stat_force_next_flush()'))
        for _ in range(50):                                    # the change counter reaches the shared stats
            async with sessions() as db:
                n, b, approx = await totals_cached(db, False, path=path, session_factory=sessions)
            if approx: break
            await asyncio.sleep(0.1)
        assert approx and (n, b) == before[:2]               # the old numbers, said to be approximate
        await asyncio.sleep(0.3)                             # the background refresh
        async with sessions() as db:
            n2, b2, approx2 = await totals_cached(db, False, path=path)
            assert not approx2 and (n2, b2) == await totals(db, False) and n2 == n + 1

    async def totals_cached_fresh(sessions, path):
        async with sessions() as db:
            return await totals_cached(db, False, path=path)
    run(search_database, scenario)


def test_search_totals_are_shared_when_slow_and_exact_when_cheap(search_database, tmp_path):
    """kuralead 2026-12-05: /api/posts?query=1girl spent 771 ms of 850 counting. A slow search's total comes from a
    shared snapshot, approximate after a change to the tables a search reads (here post_tag) and exact again after the
    background refresh; a cheap search (pool page, small tag) is counted exactly on every request."""
    from api.read_models import post_listing as L

    async def real(db):
        r = (await db.execute(text("SELECT count(*), coalesce(sum(p.file_size),0) FROM post p "
                                   "WHERE EXISTS (SELECT 1 FROM post_tag t WHERE t.post_id=p.id AND t.tag_id=2)"))).one()
        return int(r[0]), int(r[1])

    async def slow(db):
        await asyncio.sleep(L.QUERY_SLOW_MS / 1000 + 0.02)
        return await real(db)

    async def flushed_change(sessions, sql):
        async with sessions.begin() as db:
            await db.execute(text(sql))
        async with sessions() as db:
            await db.execute(text('SELECT pg_stat_force_next_flush()'))

    async def scenario(sessions):
        await setup(sessions)
        d = tmp_path / 'q'
        async with sessions() as db:
            assert await L.query_totals_cached(db, 'alias', False, slow, directory=d) == (0, 0, False)
            assert await L.query_totals_cached(db, 'cheap', False, real, directory=d) == (0, 0, False)
        await flushed_change(sessions, 'INSERT INTO post_tag VALUES (1,2)')
        for _ in range(50):
            async with sessions() as db:
                n, b, approx = await L.query_totals_cached(db, 'alias', False, slow, session_factory=sessions, directory=d)
            if approx:
                break
            await asyncio.sleep(0.1)
        assert approx and (n, b) == (0, 0)                     # the old numbers, said to be approximate
        async with sessions() as db:                            # the cheap one is already exact
            assert await L.query_totals_cached(db, 'cheap', False, real, session_factory=sessions, directory=d) == (1, 10, False)
        for _ in range(50):                                     # the background refresh
            await asyncio.sleep(0.1)
            async with sessions() as db:
                n, b, approx = await L.query_totals_cached(db, 'alias', False, slow, directory=d)
            if not approx:
                break
        assert (n, b, approx) == (1, 10, False)
        async with sessions() as db:                            # safe mode is its own snapshot
            assert (await L.query_totals_cached(db, 'alias', True, slow, directory=d))[:2] == (1, 10)
        assert len(list(d.glob('*.json'))) == 3
    run(search_database, scenario)
