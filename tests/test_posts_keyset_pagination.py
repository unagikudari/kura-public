"""Keyset (cursor) paging for GET /api/posts, Phase 1 (post_id-only orders).

Design: docs/notes/list-posts-keyset-design-20261210.md. A cursor chains pages by the
last row's post_id instead of OFFSET's scan-and-discard; requests without a cursor keep
the exact offset behaviour. Runs on a throwaway full-schema PostgreSQL (head=True);
the totals caches are replaced with a direct count over the same listing set (totals
computation itself is covered by its own suites), everything else is the real handler.
"""
from __future__ import annotations

import base64
import json

import pytest
from sqlalchemy import func, select, text

from api.db.models import Post
from api.errors import KuraError
from api.routers import posts as P
from full_schema import cluster, load
from test_collector_next import run

NIGHT, ADVERTISEMENT, MUTWALK = 9101, 9102, 9103
POSTS = list(range(101, 121))            # 101..120
UNSAFE, SKETCHY, ADVERTISED = 115, 116, 119
CANDIDATES = {103, 117}                  # candidate rows for `night`, no night tag of their own


@pytest.fixture(scope="module")
def database_url():
    with cluster() as (home, port):
        url = load(home, port, head=True)
        run(url, _seed)
        yield url


async def _seed(sessions):
    async with sessions.begin() as db:
        category = (await db.execute(text("SELECT id FROM tag_category ORDER BY id LIMIT 1"))).scalar()
        assert category is not None, "baseline reference rows must carry a tag_category"
        for tid, name in ((NIGHT, "night"), (ADVERTISEMENT, "advertisement"), (MUTWALK, "mutwalk")):
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (:t,:c,now(),1)"),
                             {"t": tid, "c": category})
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (:t,:t,:n,0)"),
                             {"t": tid, "n": name})
        await db.execute(text("INSERT INTO tag_policy(tag_id,hide_from_listing,note) "
                              "VALUES (:t,true,'keyset fixture: advertisement hidden from listings')"),
                         {"t": ADVERTISEMENT})
        for pid in POSTS:
            safety = "unsafe" if pid == UNSAFE else "sketchy" if pid == SKETCHY else "safe"
            await db.execute(text(
                'INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type") '
                "VALUES (:i,1,now(),:s,'image',:cs,100,'ok','','image/png')"),
                {"i": pid, "s": safety, "cs": f"seed{pid}"})
            if pid % 2 == 0 or pid == UNSAFE:
                await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (:i,:t)"), {"i": pid, "t": NIGHT})
            if pid == ADVERTISED:
                await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (:i,:t)"),
                                 {"i": pid, "t": ADVERTISEMENT})
        for pid in CANDIDATES:
            await db.execute(text("INSERT INTO character_candidate(post_id,tag_id,score) VALUES (:i,:t,0.9)"),
                             {"i": pid, "t": NIGHT})


@pytest.fixture
def fake_totals(monkeypatch):
    """Totals over the same listing set, counted directly (the caches under test are elsewhere)."""
    import api.read_models.post_listing as pl

    async def count(db, query, safe):
        base, _pool = await P._listing_set(db, query, safe)
        stmt = select(func.count()).select_from(base.with_only_columns(Post.post_id).subquery())
        return (await db.execute(stmt)).scalar() or 0, 0, False

    async def totals_cached(db, safe, session_factory=None):
        return await count(db, "", safe)

    async def query_totals_cached(db, query, safe, counter, session_factory=None):
        return await count(db, query, safe)

    monkeypatch.setattr(pl, "totals_cached", totals_cached)
    monkeypatch.setattr(pl, "query_totals_cached", query_totals_cached)


async def _page(db, **kw):
    args = dict(localize=False, query="", candidates=False, offset=0, limit=40, cursor="",
                sort="", dir="desc", db=db, auth_user=None, safe=False, response=None)
    args.update(kw)
    resp = await P.list_posts(**args)
    return json.loads(resp.body)


async def _walk(db, limit, **kw):
    ids, cursor, pages = [], "", 0
    while True:
        page = await _page(db, limit=limit, cursor=cursor, **kw)
        pages += 1
        assert pages < 50, "walk did not terminate"
        ids += [r["id"] for r in page["results"]]
        cursor = page["nextCursor"]
        if cursor is None:
            return ids, pages


async def _offset_walk(db, limit, **kw):
    ids, offset = [], 0
    while True:
        page = await _page(db, limit=limit, offset=offset, **kw)
        ids += [r["id"] for r in page["results"]]
        offset += limit
        if len(page["results"]) < limit:
            return ids


# --- codec (no DB) -----------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_cursor_roundtrip():
    ctx = P._cursor_ctx("night", "", "desc", False, False)
    assert P._decode_cursor(P._encode_cursor(42, ctx), ctx) == 42


@pytest.mark.parametrize("cursor", [
    "!!!not-base64!!!",
    _b64(b"not json"),
    _b64(b'{"v":2,"k":[42],"ctx":"abcd1234"}'),
    _b64(b'{"v":1,"k":[42],"ctx":"abcd1234","extra":1}'),
    _b64(b'{"v":1,"k":[],"ctx":"abcd1234"}'),
    _b64(b'{"v":1,"k":[-1],"ctx":"abcd1234"}'),
    _b64(b'{"v":1,"k":["42"],"ctx":"abcd1234"}'),
    _b64(b'{"v":1,"k":[true],"ctx":"abcd1234"}'),
    _b64(b'{"v":1,"k":[42],"ctx":1234}'),
    _b64(b'{"v":1,"k":[42]}'),
    "e30",                                            # {}
    "x" * 2000,                                       # oversized
])
def test_malformed_cursors_are_422_never_500(cursor):
    with pytest.raises(KuraError) as caught:
        P._decode_cursor(cursor, P._cursor_ctx("", "", "desc", False, False))
    assert caught.value.status == 422
    assert caught.value.error == "cursor_invalid"


def test_cursor_context_mismatch_is_its_own_422():
    ctx = P._cursor_ctx("night", "", "desc", False, False)
    with pytest.raises(KuraError) as caught:
        P._decode_cursor(P._encode_cursor(42, ctx), P._cursor_ctx("", "", "desc", False, False))
    assert caught.value.status == 422
    assert caught.value.error == "cursor_context_mismatch"


# --- walks over the real handler ---------------------------------------------

VISIBLE_DESC = [p for p in sorted(POSTS, reverse=True) if p != ADVERTISED]


def test_default_order_keyset_walk_equals_offset_walk(database_url, fake_totals):
    async def scenario(sessions):
        async with sessions() as db:
            walked, pages = await _walk(db, 7)
            assert walked == VISIBLE_DESC == await _offset_walk(db, 7)
            assert pages == 3 and len(set(walked)) == len(walked)

            first = await _page(db, limit=7)
            assert [r["id"] for r in first["results"]] == VISIBLE_DESC[:7]
            assert first["offset"] == 0 and first["total"] == len(VISIBLE_DESC)
            assert first["nextCursor"]                         # offset page 1 now offers the chain

            second = await _page(db, limit=7, cursor=first["nextCursor"])
            assert [r["id"] for r in second["results"]] == VISIBLE_DESC[7:14]
            assert second["offset"] == 0                       # cursor pages report offset 0

            # ... and a cursor wins over a stray offset
            assert await _page(db, limit=7, cursor=first["nextCursor"], offset=999) == second
    run(database_url, scenario)


def test_id_sort_walks_both_directions(database_url, fake_totals):
    async def scenario(sessions):
        async with sessions() as db:
            asc, _ = await _walk(db, 6, sort="id", dir="asc")
            assert asc == sorted(VISIBLE_DESC)
            desc, _ = await _walk(db, 6, sort="id", dir="desc")
            assert desc == VISIBLE_DESC
            assert asc == await _offset_walk(db, 6, sort="id", dir="asc")
    run(database_url, scenario)


def test_filters_are_unchanged_under_a_cursor(database_url, fake_totals):
    night = sorted({p for p in POSTS if p % 2 == 0} | {UNSAFE, SKETCHY}, reverse=True)
    async def scenario(sessions):
        async with sessions() as db:
            walked, _ = await _walk(db, 4, query="night", safe=True)
            assert walked == [p for p in night if p not in (UNSAFE, SKETCHY)]     # safe still filters
            walked, _ = await _walk(db, 4, query="night")                          # unsafe/sketchy visible again
            assert walked == night
            assert ADVERTISED not in walked
    run(database_url, scenario)


def test_cursor_context_mismatch_through_the_handler(database_url, fake_totals):
    async def scenario(sessions):
        async with sessions() as db:
            first = await _page(db, limit=4, query="night")
            cursor = first["nextCursor"]
            assert cursor
            for replay in (dict(query=""), dict(query="night", dir="asc"), dict(query="night", safe=True)):
                with pytest.raises(KuraError) as caught:
                    await _page(db, limit=4, cursor=cursor, **replay)
                assert caught.value.error == "cursor_context_mismatch", replay
    run(database_url, scenario)


def test_cursor_on_updated_sort_is_rejected_not_silently_offset(database_url, fake_totals):
    async def scenario(sessions):
        async with sessions() as db:
            ctx = P._cursor_ctx("", "updated", "desc", False, False)
            with pytest.raises(KuraError) as caught:
                await _page(db, limit=4, sort="updated", cursor=P._encode_cursor(POSTS[0], ctx))
            assert caught.value.status == 422
            assert caught.value.error == "cursor_unsupported_order"
    run(database_url, scenario)


def test_candidates_merge_walks_by_cursor(database_url, fake_totals, monkeypatch):
    monkeypatch.setattr(P, "_CAND_TABLE", None)      # re-probe against this database, not a cached verdict
    expected = sorted({p for p in POSTS if p % 2 == 0} | {UNSAFE, SKETCHY} | CANDIDATES, reverse=True)

    async def scenario(sessions):
        async with sessions() as db:
            walked, _ = await _walk(db, 5, query="tag+cand:night")
            assert walked == expected
            assert walked == await _offset_walk(db, 5, query="tag+cand:night")
    run(database_url, scenario)


def test_walk_is_stable_when_posts_change_mid_walk(database_url, fake_totals):
    """Design §4: a post inserted ahead of the cursor stays unseen until a refresh; a
    post deleted ahead of it simply never appears. No duplicates, no skips."""
    async def scenario(sessions):
        async with sessions() as db:
            for pid in range(201, 209):
                await db.execute(text(
                    'INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type") '
                    "VALUES (:i,1,now(),'safe','image',:cs,100,'ok','','image/png')"),
                    {"i": pid, "cs": f"mut{pid}"})
                await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (:i,:t)"),
                                 {"i": pid, "t": MUTWALK})
            await db.commit()
            first = await _page(db, limit=3, query="mutwalk")
            assert [r["id"] for r in first["results"]] == [208, 207, 206]

            await db.execute(text(
                'INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type") '
                "VALUES (209,1,now(),'safe','image','mut209',100,'ok','','image/png')"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (209,:t)"), {"t": MUTWALK})
            await db.execute(text("UPDATE post SET status='near_dup' WHERE id=204"))
            await db.commit()

            rest, cursor = [], first["nextCursor"]
            while cursor:
                page = await _page(db, limit=3, query="mutwalk", cursor=cursor)
                rest += [r["id"] for r in page["results"]]
                cursor = page["nextCursor"]
            assert [208, 207, 206] + rest == [208, 207, 206, 205, 203, 202, 201]
    run(database_url, scenario)
