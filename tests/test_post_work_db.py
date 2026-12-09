"""0260 (#284): collections and works on the real schema — the full pass groups a work's pool, its duplicate and its
censor pair, keeps a creator pool and a curated collection from joining works, nests mega sub folders under their
share for the training group while each folder stays its own work, marks a work with two artists unknown_split; then
the triggers queue the posts a write touches and the 5-minute pass moves only them (a post joining a pool, a duplicate
undone, a post deleted)."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


@pytest.fixture(autouse=True)
def _neutral_creator_scope():
    """Stage 3c-2: the creator-pool exclusion reads site_rules.scope(url); register the
    neutral fixture host's creator shape alongside the adapter's rules instead of
    naming a real source in the fixture URLs."""
    import re as _re
    from api import site_rules
    site_rules.register_scope_rule(
        lambda url: "creator" if url and _re.match(r"https?://example\.test/users/\d+", url) else None)
    yield
    site_rules._SCOPE_RULES.pop()


@pytest.fixture(scope="module")
def db_url():
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        yield url


def _refresh():
    spec = importlib.util.spec_from_file_location("pwr", ROOT / "scripts" / "post_work_refresh.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FIXTURE = """
INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type",source,sha256)
SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png',NULL,NULL FROM generate_series(1,20) i;
INSERT INTO pool(id,category_id,version,creation_time)
SELECT i,(SELECT id FROM pool_category ORDER BY id LIMIT 1),1,now() FROM (VALUES (10),(11),(12),(13),(14),(15)) v(i);
INSERT INTO pool_url(pool_id,url,is_primary) VALUES
  (10,'https://example.test/artworks/1',true),   -- a work
  (11,'https://example.test/users/9',true),      -- a creator: not a collection
  (12,'manual:pool/12',true),                     -- curated: not a collection
  (13,'mega:FID/a/b',true), (14,'mega:FID/a/c',true),
  (15,'https://example.test/artworks/2',true);
INSERT INTO pool_post(pool_id,post_id,ord) VALUES
  (10,1,0),(10,2,1),(10,3,2),(11,3,0),(11,4,1),(12,4,0),(12,6,1),(13,8,0),(14,9,0),(15,14,0),(15,15,1);
UPDATE post SET source='https://example.test/same' WHERE id IN (6,7);
UPDATE post SET status='exact_dup', duplicate_of=1 WHERE id=5;
INSERT INTO censor_pair(id,censored_post_id,uncensored_post_id,method,confirmed,created_at,updated_at)
VALUES (1,10,11,'manual',true,now(),now()), (2,12,13,'manual',false,now(),now());
INSERT INTO tag_category(id,name,color,"default","order",version)
  SELECT 90,'artist','#000',false,9,1 WHERE NOT EXISTS (SELECT 1 FROM tag_category WHERE name = 'artist');
INSERT INTO tag(id,category_id,creation_time,version)
  SELECT i,(SELECT id FROM tag_category WHERE name = 'artist'),now(),1 FROM (VALUES (901),(902)) v(i);
INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (901,901,'artist_a',0),(902,902,'artist_b',0);
SELECT set_config('kura.tag_actor','human',true);
INSERT INTO post_tag(post_id,tag_id) VALUES (1,901),(2,901),(14,901),(15,902);
"""


def test_collections_and_works_on_the_real_schema(db_url):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    pwr = _refresh()

    async def scenario():
        engine = create_async_engine(db_url)
        async with engine.begin() as db:
            for statement in [s for s in FIXTURE.split(";\n") if s.strip()]:
                await db.execute(text(statement))
            await db.execute(text("DELETE FROM post_work_dirty"))

        async def rows(sql, **kw):
            async with AsyncSession(engine) as db:
                return (await db.execute(text(sql), kw)).all()

        async def refresh(**kw):
            async with AsyncSession(engine) as db:
                return await pwr.run(db, **kw)

        def by_post(rs):
            return {int(p): (int(w), int(g)) for p, w, g in rs}

        out = await refresh(full=True)
        assert out["full"] and out["drift"] == out["posts"]       # the first pass: every post is new
        pw = by_post(await rows("SELECT post_id, work_id, group_id FROM post_work"))
        # the work pool, its duplicate (5), one work; the creator pool (11) and the curated one (12) join nothing
        assert pw[1] == pw[2] == pw[3] == pw[5] == (1, 1)
        assert 4 not in pw
        # the same posted URL is a collection: 6 and 7 together (12's curated membership does not count)
        assert pw[6] == pw[7] and pw[6][0] == 6
        # sub folders: each its own work, one group for the share
        assert pw[8][0] == 8 and pw[9][0] == 9 and pw[8][1] == pw[9][1] == 8
        # a confirmed censor pair is one work; an unconfirmed one is nothing
        assert pw[10] == pw[11] == (10, 10) and 12 not in pw and 13 not in pw
        works = {int(i): s for i, s in await rows("SELECT id, split FROM work")}
        assert works[1] == "single_author" and works[14] == "unknown_split"
        parents = dict(await rows("SELECT c.key, p.key FROM collection c LEFT JOIN collection p ON p.id = c.parent_id "
                                  "WHERE c.kind = 'mega_folder'"))
        assert parents == {"FID/a/b": "FID/a", "FID/a/c": "FID/a", "FID/a": "FID", "FID": None}
        assert len(await rows("SELECT 1 FROM post_collection WHERE post_id = 3")) == 1   # only the work pool

        # the triggers queue what a write touches, and the 5-minute pass moves only it
        async with engine.begin() as db:
            await db.execute(text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (10,16,3)"))
            await db.execute(text("UPDATE post SET status='ok', duplicate_of=NULL WHERE id=5"))
        queued = {int(p) for (p,) in await rows("SELECT post_id FROM post_work_dirty")}
        assert {16, 5} <= queued
        assert (await refresh())["dirty"] >= 2
        pw = by_post(await rows("SELECT post_id, work_id, group_id FROM post_work"))
        assert pw[16] == (1, 1) and 5 not in pw and pw[1] == pw[2] == pw[3] == (1, 1)

        async with engine.begin() as db:      # a new post is queued by the insert trigger; a deleted one leaves
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,
                flags,"mime-type",source) VALUES (21,1,now(),'safe','image','c21',10,'ok','','image/png',
                'https://example.test/same')"""))
            await db.execute(text("DELETE FROM pool_post WHERE post_id = 2"))
            await db.execute(text("DELETE FROM post WHERE id = 2"))
        queued = {int(p) for (p,) in await rows("SELECT post_id FROM post_work_dirty")}
        assert {21, 2} <= queued
        await refresh()
        pw = by_post(await rows("SELECT post_id, work_id, group_id FROM post_work"))
        assert 2 not in pw and pw[21] == pw[6] == pw[7]

        # a pool that is a declared channel carries the declared author (and only a declaration does).
        # Stage 3c: the pool-channel URL pattern is the adapter's registered answer, so this case
        # registers a neutral pattern and uses a matching neutral URL (the derivation under test
        # binds whatever pattern is registered).
        from api import site_rules as _sr
        _sr.pool_channel_regex()  # ensure the adapter registration has happened
        _saved_patterns = _sr._POOL_CHANNEL_PATTERNS[:]
        _sr._POOL_CHANNEL_PATTERNS[:] = [r"example\.test/channels/[0-9]+/([0-9]+)"]
        try:
            async with engine.begin() as db:
                await db.execute(text("INSERT INTO pool(id,category_id,version,creation_time) "
                                      "SELECT 16, (SELECT id FROM pool_category ORDER BY id LIMIT 1), 1, now()"))
                await db.execute(text("INSERT INTO pool_url(pool_id,url,is_primary) VALUES "
                                      "(16,'https://example.test/channels/111/222',true)"))
                await db.execute(text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (16,17,0),(16,18,1)"))
                await db.execute(text("INSERT INTO discord_channel_author(channel_id,author_tag_id,declared_by,evidence) "
                                      "VALUES ('222', 901, 'owner', '{}')"))
            await refresh(full=True)
        finally:
            _sr._POOL_CHANNEL_PATTERNS[:] = _saved_patterns
        assert dict(await rows("SELECT key, author_tag_id FROM collection WHERE kind = 'pool' AND key = '16'")) == {"16": 901}

        # the daily pass finds nothing to correct after the 5-minute ones
        assert (await refresh(full=True))["drift"] == 0
        await engine.dispose()

    asyncio.run(scenario())


def test_the_pure_grouping():
    pwr = _refresh()
    links = [(1, "pool", "10"), (2, "pool", "10"), (3, "mega_folder", "F/a"), (4, "mega_folder", "F/b"),
             (5, "duplicate", "1"), (1, "duplicate", "1")]   # the root carries its own key, as the SQL gives it
    got = pwr.assign(links)
    assert got[1] == got[2] == got[5] == (1, 1)
    assert got[3] == (3, 3) and got[4] == (4, 3)
    assert pwr.mega_parents("F/a/b") == ["F/a", "F"]
    works = pwr.splits(got, {1: {7}, 2: {7}, 5: {8}})
    assert works[1] == ("unknown_split", 1, 3) and works[3] == ("single_author", 3, 1)


def test_a_function_owned_by_another_role_is_left_as_it_is(db_url):
    """On the canonical some of post's trigger functions belong to postgres, and the migration runs as the runtime
    role: it must skip such a function instead of failing with 'must be owner' (review 12-06)."""
    import importlib.util as iu
    from sqlalchemy import create_engine, text
    spec = iu.spec_from_file_location("m0260", ROOT / "api" / "alembic" / "versions" / "0260_post_work.py")
    mig = iu.module_from_spec(spec)
    spec.loader.exec_module(mig)
    sync_url = db_url.replace("+asyncpg", "+psycopg2")   # the lock has psycopg2, not psycopg 3 (the bare default since SQLAlchemy 2.1) — #314
    engine = create_engine(sync_url)
    with engine.begin() as c:
        c.execute(text("ALTER FUNCTION public.age_state_post_changed() OWNER TO postgres"))
        before = c.execute(text("SELECT prosrc FROM pg_proc WHERE proname = 'age_state_post_changed'")).scalar()
        c.execute(text('SET LOCAL ROLE kura'))
        stmt = next(s for s in mig.POST_FUNCTIONS if mig.function_name(s) == "age_state_post_changed")
        assert mig.replace_if_owned(c, stmt + "\n-- changed") is False
        own = next(s for s in mig.POST_FUNCTIONS if mig.function_name(s) == "trg_post_reset_dups_before_delete")
        assert mig.replace_if_owned(c, own) is True
        c.execute(text("RESET ROLE"))
        assert c.execute(text("SELECT prosrc FROM pg_proc WHERE proname = 'age_state_post_changed'")).scalar() == before
        c.execute(text("ALTER FUNCTION public.age_state_post_changed() OWNER TO kura"))
    engine.dispose()
