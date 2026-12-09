"""#403 (docs/notes/search-character-candidates.md): `cand:x` finds the tag as a character candidate, `cand:x>=s` only
scored candidates at or above s (an unknown score is not above anything), `-cand:x` excludes candidates; the
「候補も含める」 switch makes a bare `x` the tag or the tag as a candidate, and never widens `-x`; candidateMatch names
the searched tags a post has only as a candidate; the switch widens character tags only — a general tag such as
1girl stays as written, so its search keeps the single-tag fast count (#432); without the table (a replica in #238's first stage) a candidate
term finds nothing and the switch changes nothing."""
import pytest
import sqlalchemy as sa

from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401
from api.errors import KuraError
from api.routers import posts


def test_candidate_terms_on_private_postgres(search_database, monkeypatch):
    async def scenario(sessions):
        async with sessions.kw["bind"].begin() as db:
            for statement in [
                "CREATE TABLE post(id int PRIMARY KEY, status text, safety text)",
                "CREATE TABLE tag_category(id int PRIMARY KEY, name text)",
                "INSERT INTO tag_category VALUES (1,'general'),(2,'character')",
                "CREATE TABLE tag(id int PRIMARY KEY, post_count int, category_id int)",
                "CREATE TABLE tag_name(tag_id int, name text, ord int)",
                "CREATE TABLE tag_implication(parent_id int, child_id int)",
                "CREATE TABLE post_tag(post_id int, tag_id int, PRIMARY KEY(post_id,tag_id))",
                "INSERT INTO tag VALUES (1,1,2),(2,0,2),(3,1,1)",
                "INSERT INTO tag_name VALUES (1,'reze',0),(2,'makima',0),(3,'1girl',0)",
                "INSERT INTO post SELECT i,'ok','safe' FROM generate_series(1,6) i",
                "INSERT INTO post_tag VALUES (1,1),(1,3)",         # confirmed reze (and 1girl)
            ]:
                await db.execute(sa.text(statement))
        monkeypatch.setattr(posts, "_CAND_TABLE", None)

        async def ids(query):
            async with sessions() as db:
                clauses, _ = await posts._build_where_clauses(db, query)
                return set((await db.execute(sa.select(posts.Post.post_id).where(*clauses))).scalars())

        async def wc(query):
            async with sessions() as db:
                return await posts._with_candidates(db, query)

        # no table yet: candidate terms find nothing, the switch changes nothing
        assert await ids("cand:reze") == set()
        assert await wc("reze") == "reze"

        async with sessions.kw["bind"].begin() as db:
            for statement in [
                """CREATE TABLE character_candidate (post_id integer NOT NULL, tag_id integer NOT NULL,
                   score real CHECK (score IS NULL OR (score >= 0 AND score <= 1)), release_id integer,
                   produced_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (post_id, tag_id))""",
                # 1 is confirmed and a candidate (stage 1 writes both); 2 and 3 only candidates; 4's score is unknown
                "INSERT INTO character_candidate(post_id, tag_id, score) VALUES (1,1,0.9),(2,1,0.8),(3,1,0.4),(4,1,NULL),(5,2,0.7)",
            ]:
                await db.execute(sa.text(statement))
        monkeypatch.setattr(posts, "_CAND_TABLE", None)

        assert await ids("cand:reze") == {1, 2, 3, 4}
        assert await ids("cand:reze>=0.6") == {1, 2}           # an unknown score is not above anything
        assert await ids("-cand:reze") == {5, 6}
        assert await ids("reze") == {1}                        # a bare term reads confirmed tags only
        assert await wc("reze -makima tag:makima 1girl nobody re* fav:true") == \
            "tag+cand:reze -makima tag+cand:makima 1girl nobody re* fav:true"   # characters only
        assert await ids(await wc("reze")) == {1, 2, 3, 4}
        assert await ids(await wc("-reze")) == {2, 3, 4, 5, 6}   # -x never reads candidates
        assert await ids("cand:nobody") == set()

        async with sessions.kw["bind"].begin() as db:     # the grid's 候 title names the release (design §3)
            await db.execute(sa.text("UPDATE character_candidate SET release_id = 14 WHERE post_id = 2"))
        async with sessions() as db:
            got = await posts._candidate_matches(db, await posts._with_candidates(db, "reze"), [1, 2, 3, 4, 5])
            assert got == {2: [{"tag": "reze", "score": 0.8, "release_id": 14}],
                           3: [{"tag": "reze", "score": 0.4, "release_id": None}],
                           4: [{"tag": "reze", "score": None, "release_id": None}]}   # 1 is confirmed: not a match
            assert await posts._candidate_matches(db, "reze", [2]) == {}   # a search that does not read candidates

    run(search_database, scenario)


@pytest.mark.parametrize("term", ["cand:x>=2", "cand:x>=-0.1", "cand:x>=abc", "cand:>=0.5"])
def test_a_bad_floor_is_refused_in_words(term):
    with pytest.raises(KuraError) as e:
        posts._cand_term(term)
    assert e.value.status == 422


def test_a_tag_name_is_resolved_once_per_request(search_database):
    """A candidate search names its tag in the clause, each side of its page and its 候 marks; the ids are read once
    per session (2 statements each time before, 23 statements against 15 for the tag alone, 12-07). A new session reads
    again: a renamed tag is never served from another request."""
    async def scenario(sessions):
        async with sessions.kw["bind"].begin() as db:
            for statement in [
                "CREATE TABLE tag_name(tag_id int, name text, ord int)",
                "CREATE TABLE tag_implication(parent_id int, child_id int)",
                "INSERT INTO tag_name VALUES (7,'reze',0)",
            ]:
                await db.execute(sa.text(statement))
        seen = []
        engine = sessions.kw["bind"].sync_engine
        listen = lambda *a: seen.append(a[2])
        sa.event.listen(engine, "before_cursor_execute", listen)
        try:
            async with sessions() as db:
                first = await posts._tag_match_ids(db, "reze")
                reads = len(seen)
                assert [str(i) for i in first] == ["7"] and reads >= 1
                assert await posts._tag_match_ids(db, "reze") is first and len(seen) == reads
            async with sessions.kw["bind"].begin() as db:
                await db.execute(sa.text("UPDATE tag_name SET tag_id = 8"))
            async with sessions() as db:
                assert [str(i) for i in await posts._tag_match_ids(db, "reze")] == ["8"]
        finally:
            sa.event.remove(engine, "before_cursor_execute", listen)
    run(search_database, scenario)
