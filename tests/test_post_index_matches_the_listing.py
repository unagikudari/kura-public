"""GET /api/post/{id}/index gives a post's position in exactly the listing the grid shows
(#148): the same set (status ok, safe mode, every query filter, advertisements hidden unless
searched for) and the same total order, ties included (pool ord ties broken by post id,
equal update times by post id). A post outside the listing is said to be outside it.

Runs on a private, throwaway PostgreSQL cluster (or KURA_INDEX_TEST_DATABASE_URL pointing at
a database named kura_index_test); never the application database.
"""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sa = pytest.importorskip("sqlalchemy")
pytest.importorskip("asyncpg")
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from api.db.models import PoolPost, Post, PostTag, TagImplication, TagName  # noqa: E402
from api.routers import posts as P  # noqa: E402


@pytest.fixture(scope="module")
def database_url():
    configured = os.environ.get("KURA_INDEX_TEST_DATABASE_URL")
    if configured:
        assert sa.engine.make_url(configured).database == "kura_index_test", "test DB must be named kura_index_test"
        yield configured
        return
    bindir = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    if not (bindir / "initdb").exists():
        pytest.skip("needs PostgreSQL's initdb, or KURA_INDEX_TEST_DATABASE_URL")
    with tempfile.TemporaryDirectory(prefix="kura148-") as root:
        cluster = Path(root) / "db"
        subprocess.run([str(bindir / "initdb"), "-D", str(cluster), "-A", "trust", "-U", "tester"],
                       check=True, capture_output=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ctl = [str(bindir / "pg_ctl"), "-D", str(cluster)]
        subprocess.run([*ctl, "-l", str(Path(root) / "postgres.log"), "-o",
                        f"-h 127.0.0.1 -p {port} -k {root} -F", "-w", "start"], check=True, capture_output=True)
        try:
            yield f"postgresql+asyncpg://tester@127.0.0.1:{port}/postgres"
        finally:
            subprocess.run([*ctl, "-m", "immediate", "-w", "stop"], check=True, capture_output=True)


T0 = datetime(2026, 1, 1)
POOL, OTHER_POOL = 7, 8
# post id → (status, safety, pool ord or None, updated offset in minutes, tags)
FIXTURE = {}
for i in range(1, 42):                      # 41 pool members, all ord 0 (the issue's case)
    FIXTURE[i] = ("ok", "safe", 0, 0, set())
FIXTURE.update({
    50: ("ok", "safe", 2, 5, {"night"}), 51: ("ok", "unsafe", 2, 5, {"night"}),
    52: ("ok", "safe", 1, 5, {"night", "advertisement"}), 53: ("near_dup", "safe", 1, 1, {"night"}),
    54: ("ok", "safe", 3, 2, set()), 55: ("ok", "sketchy", 1, 2, {"night"}),
    60: ("ok", "safe", None, 9, set()), 61: ("ok", "safe", None, 9, {"advertisement"}),
})


@pytest.fixture(scope="module")
def sessions(database_url):
    async def setup():
        engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)   # each asyncio.run is its own loop
        metadata = sa.MetaData()
        for model in (Post, PoolPost, PostTag, TagName, TagImplication):
            table = model.__table__.to_metadata(metadata)
            table.constraints = {c for c in table.constraints if not isinstance(c, sa.ForeignKeyConstraint)}
            table.foreign_keys.clear()
            for column in table.columns:
                column.foreign_keys.clear()
        async with engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)
            await conn.run_sync(metadata.create_all)
            await conn.execute(sa.text("CREATE TABLE IF NOT EXISTS pool(id integer PRIMARY KEY, hidden boolean NOT NULL DEFAULT false)"))
            await conn.execute(sa.text("INSERT INTO pool(id) VALUES (7),(8) ON CONFLICT DO NOTHING"))
            tags = sorted({t for *_, ts in FIXTURE.values() for t in ts})
            tag_id = {t: n for n, t in enumerate(tags, 1)}
            for t, n in tag_id.items():
                await conn.execute(sa.text("INSERT INTO tag_name (tag_name_id, tag_id, name, ord) VALUES (:n, :n, :t, 0)"),
                                   {"n": n, "t": t})
            post_cols = {c.name for c in metadata.tables["post"].columns}
            for pid, (status, safety, ord_, minutes, ts) in FIXTURE.items():
                row = {"id": pid, "status": status, "safety": safety, "type": "image",
                       "creation_time": T0, "last_edit_time": T0 + timedelta(minutes=minutes)}
                required = {c.name: c for c in metadata.tables["post"].columns
                            if not c.nullable and c.server_default is None and c.name not in row and not c.primary_key}
                for name, col in required.items():
                    row[name] = 0 if isinstance(col.type, (sa.Integer, sa.BigInteger)) else (
                        False if isinstance(col.type, sa.Boolean) else T0 if isinstance(col.type, sa.DateTime) else "x")
                await conn.execute(metadata.tables["post"].insert(), {c: v for c, v in row.items() if c in post_cols})
                if ord_ is not None:
                    await conn.execute(sa.text("INSERT INTO pool_post (pool_id, post_id, ord) VALUES (:p, :i, :o)"),
                                       {"p": POOL, "i": pid, "o": ord_})
                for t in ts:
                    await conn.execute(sa.text("INSERT INTO post_tag (post_id, tag_id) VALUES (:i, :t)"),
                                       {"i": pid, "t": tag_id[t]})
            await conn.execute(sa.text("INSERT INTO pool_post (pool_id, post_id, ord) VALUES (:p, 60, 0)"), {"p": OTHER_POOL})
            # The listing row and its visibility triggers, as production has them (0176 + 0218).
            from api.read_models.post_listing import ARCHIVE_SCHEMA, SCHEMA, VISIBILITY_SCHEMA
            for q in ('CREATE TABLE IF NOT EXISTS post_archive(post_id int PRIMARY KEY, always boolean NOT NULL DEFAULT false)', 'CREATE TABLE IF NOT EXISTS kura_switch(name text PRIMARY KEY, enabled boolean NOT NULL)'):
                await conn.execute(sa.text(q))
            await conn.execute(sa.text("CREATE TABLE IF NOT EXISTS tag (id integer PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO tag SELECT DISTINCT tag_id FROM tag_name ON CONFLICT DO NOTHING"))
            for schema in (SCHEMA, VISIBILITY_SCHEMA, ARCHIVE_SCHEMA):
                for q in schema.read_text().split("-- statement-break"):
                    if q.strip():
                        await conn.execute(sa.text(q))
        return engine
    engine = asyncio.run(setup())
    yield async_sessionmaker(engine, expire_on_commit=False)
    asyncio.run(engine.dispose())


def expected(query: str, sort: str, dir: str, safe: bool) -> list[int]:
    """The listing worked out by hand from FIXTURE: the set and the order the grid shows."""
    words = query.split()
    rows = []
    for pid, (status, safety, ord_, minutes, ts) in FIXTURE.items():
        if status != "ok" or (safe and safety != "safe"):
            continue
        if "advertisement" not in query and "advertisement" in ts:
            continue
        if f"pool:{POOL}" in words and ord_ is None:
            continue
        if f"pool:{OTHER_POOL}" in words and pid != 60:
            continue
        if any(w not in ts for w in words if ":" not in w and not w.startswith("-")):
            continue
        if any(w[1:] in ts for w in words if w.startswith("-") and ":" not in w):
            continue
        rows.append(pid)
    pool = f"pool:{POOL}" in words
    if sort == "id":
        return sorted(rows, reverse=dir == "desc")
    if sort == "updated":
        return sorted(rows, key=lambda p: (FIXTURE[p][3], p), reverse=dir == "desc")
    if pool and sort == "page":
        return sorted(rows, key=lambda p: (FIXTURE[p][2], p), reverse=dir == "desc")
    if pool:
        return sorted(rows, key=lambda p: (FIXTURE[p][2], p))
    return sorted(rows, reverse=True)


def index(sessions, pid, query="", sort="", dir="desc", safe=False):
    async def go():
        async with sessions() as db:
            return await P.get_post_index(pid, query=query, sort=sort, dir=dir, db=db, safe=safe)
    return asyncio.run(go())


def listed(sessions, query="", sort="", dir="desc", safe=False):
    async def go():
        async with sessions() as db:
            base, pool = await P._listing_set(db, query, safe)
            stmt, keys, asc = P._listing_order(base, pool, sort, dir)
            stmt = stmt.with_only_columns(Post.post_id).order_by(*(k.asc() if asc else k.desc() for k in keys))
            return list((await db.execute(stmt)).scalars())
    return asyncio.run(go())


def test_the_issue_case_41_members_of_one_ord_the_largest_id_is_40(sessions):
    q = f"pool:{POOL}"
    order = expected(q, "", "desc", False)
    assert order[:41] == list(range(1, 42))
    assert index(sessions, 41, q) == {"idx": 40, "member": True}


CASES = [(q, s, d, safe)
         for q in ("", f"pool:{POOL}", f"pool:{POOL} night", f"pool:{POOL} -night", "night", "advertisement",
                   f"pool:{POOL} advertisement", f"pool:{OTHER_POOL}")
         for s in ("", "id", "updated", "page") for d in ("asc", "desc") for safe in (False, True)]


@pytest.mark.parametrize("query,sort,dir,safe", CASES)
def test_every_post_s_index_is_its_place_in_the_listing(sessions, query, sort, dir, safe):
    order = expected(query, sort, dir, safe)
    assert listed(sessions, query, sort, dir, safe) == order        # the listing itself is what the grid shows
    for place, pid in enumerate(order):
        assert index(sessions, pid, query, sort, dir, safe) == {"idx": place, "member": True}, (pid, place)
    for pid in set(FIXTURE) - set(order):
        assert index(sessions, pid, query, sort, dir, safe) == {"idx": 0, "member": False}, pid


def test_list_posts_and_the_index_share_one_definition():
    import inspect
    src = inspect.getsource(P.list_posts), inspect.getsource(P.get_post_index)
    for s in src:
        assert "_listing_parts(" in s and "_listing_order(" in s   # one set builder (with its page form) and one order


def test_hidden_membership_does_not_hide_a_post_from_its_visible_pool(sessions):
    async def go():
        async with sessions() as db:
            await db.execute(sa.text("UPDATE pool SET hidden=true WHERE id=7"))
            await db.execute(sa.text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (8,1,1)"))
            for post, query, visible in (
                (1, "", True), (2, "", False), (1, "pool:7", False),
                (1, "pool:8", True), (60, "", True),
            ):
                result = await P.get_post_index(post, query=query, sort="", dir="desc", db=db, safe=False)
                assert result["member"] is visible
            await db.rollback()
    asyncio.run(go())


def test_the_largest_tags_totals_are_warmed_before_anyone_searches(sessions, tmp_path):
    """kuralead 2026-12-05: the first search of a large tag counted in the request (1girl ~0.9 s). The largest tags get
    their search-totals snapshot ahead of time — with and without safe mode, by the tag's first name — once; a second
    round keeps them; one worker warms at a time."""
    import fcntl
    from api.read_models import post_listing as L

    async def go():
        async with sessions.begin() as db:
            await db.execute(sa.text("ALTER TABLE tag ADD COLUMN IF NOT EXISTS post_count integer"))
            await db.execute(sa.text("UPDATE tag t SET post_count = CASE n.name WHEN 'night' THEN 5 ELSE 2 END "
                                     "FROM tag_name n WHERE n.tag_id = t.id"))
        d = tmp_path / "q"
        assert await P.warm_search_totals(sessions, limit=1, directory=d) == {"counted": 2, "kept": 0, "skipped": False}
        for safe, expected in ((False, 3), (True, 1)):        # night: 50, 51, 55 (52 is an advertisement, 53 a near_dup)
            snap = L._read_totals(L._query_path(d, "night", safe))
            async with sessions() as db:
                base, _, _, _ = await P._listing_parts(db, "night", safe)
                assert snap["n"] == (await P._total_counter(base)(db))[0] == expected
        assert await P.warm_search_totals(sessions, limit=1, directory=d) == {"counted": 0, "kept": 2, "skipped": False}
        with open(d / "warm.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert (await P.warm_search_totals(sessions, limit=1, directory=d))["skipped"] is True
    asyncio.run(go())


def test_a_character_with_its_candidates_pages_by_each_side_and_matches_the_set(sessions, monkeypatch):
    """#403: `tag+cand:x` (the grid's 「候補も含める」) is the tag's listing joined with its candidates'. The grid page
    takes each side's first rows and merges them; every page must be the slice of the whole set in id order, with the
    listing's own filters (status, safe mode, advertisements) on both sides."""
    async def go():
        async with sessions.begin() as db:
            await db.execute(sa.text("CREATE TABLE character_candidate(post_id int, tag_id int, score real, "
                                     "release_id int, PRIMARY KEY(post_id, tag_id))"))
            # night is on 50, 51, 52 (advertisement), 53 (near_dup), 55; candidates add 54 and 60 and repeat 50
            await db.execute(sa.text("INSERT INTO character_candidate(post_id, tag_id) SELECT p, tag_id FROM tag_name, "
                                     "(VALUES (50),(52),(53),(54),(60)) v(p) WHERE name = 'night'"))
        monkeypatch.setattr(P, "_CAND_TABLE", None)
        try:
            for safe, whole in ((False, [60, 55, 54, 51, 50]), (True, [60, 54, 50])):
                async with sessions() as db:
                    base, pool, _, _ = await P._listing_parts(db, "tag+cand:night", safe)
                    stmt, keys, asc = P._listing_order(base, pool, "", "desc")
                    got = list((await db.execute(stmt.with_only_columns(Post.post_id).order_by(
                        *(k.asc() if asc else k.desc() for k in keys)))).scalars())
                    assert got == whole
                    for offset in range(len(whole) + 1):
                        page = await P._candidate_page_ids(db, "tag+cand:night", safe, "", "desc", None, offset, 2)
                        assert page == whole[offset:offset + 2]
                    assert await P._candidate_page_ids(db, "tag+cand:night", safe, "", "asc", None, 0, 2) == \
                        sorted(whole)[:2]
                    # other searches keep the set's own order
                    assert await P._candidate_page_ids(db, "tag+cand:night", safe, "updated", "desc", None, 0, 2) is None
                    assert await P._candidate_page_ids(db, "tag+cand:night night", safe, "", "desc", None, 0, 2) is None
                    assert await P._candidate_page_ids(db, "night", safe, "", "desc", None, 0, 2) is None
        finally:
            async with sessions.begin() as db:
                await db.execute(sa.text("DROP TABLE character_candidate"))
            monkeypatch.setattr(P, "_CAND_TABLE", None)
    asyncio.run(go())
