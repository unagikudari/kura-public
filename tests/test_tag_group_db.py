"""tag_group / tag_group_member / tag_group_event (0273, #357, docs/notes/tag-group.md) and /api/tag-groups on the real
schema: members by tag id, every add and remove in the append-only history with who and why, a tag's deletion recorded,
owner_only groups changed from the owner's session only, writing needs a named user. Every migration to head on a
disposable PostgreSQL 18 cluster (tests/full_schema.py)."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]


def _migration():
    spec = importlib.util.spec_from_file_location("m0273", REPO / "api/alembic/versions/0273_tag_group.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return {n: set(tags) for n, _, tags in m.GROUPS}


def test_the_first_groups_are_the_leads_decision_and_cover_the_old_lists():
    """Until each reader moves to the table (docs/notes/tag-group.md §3), its constant stays inside its group."""
    g = _migration()
    assert g["censor_core"] == {"censored", "mosaic_censoring", "bar_censor"}
    assert g["censor_core"] < g["censor_any"] and len(g["censor_any"]) == 10
    from api.routers.similar import CENSOR_TAGS
    assert set(CENSOR_TAGS) <= g["censor_any"]
    from api.tagger_core.review_censor_variants import CENSOR_REVIEW_TAGS
    assert set(CENSOR_REVIEW_TAGS) - {"uncensored", "censor"} == g["censor_core"]   # 'censor' is no tag
    for script, const in (("scripts/censor_twins.py", "MARKERS"), ("scripts/export_censor_gt.py", "CENSORED_TAGS")):
        src = (REPO / script).read_text()
        line = next(l for l in src.splitlines() if l.startswith(const + " ="))
        assert {t.strip(" '\"") for t in line.split("=", 1)[1].strip(" (){}").split(",") if t.strip(" '\"")} == g["censor_core"]


def test_tag_groups_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age, tag_groups as G

    def req(user_id=None):
        return SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=SimpleNamespace(user_id=user_id) if user_id else None),
                               headers={})

    def session_as(who):
        async def fake(request, db):
            return who
        monkeypatch.setattr(age, "_session_user", fake)

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'lane-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))
            cat = (await db.execute(text("SELECT id FROM tag_category ORDER BY id LIMIT 1"))).scalar()
            for i, n in ((501, "censored"), (502, "nipple_bar"), (503, "blur_censor"), (504, "tears")):
                await db.execute(text("INSERT INTO tag(id, category_id, creation_time, version) VALUES (:i, :c, now(), 1)"),
                                 {"i": i, "c": cat})
                await db.execute(text("INSERT INTO tag_name(tag_id, name, ord) VALUES (:i, :n, 0)"), {"i": i, "n": n})
            await db.execute(text("INSERT INTO tag_name(tag_id, name, ord) VALUES (503, 'blur_censorship', 1)"))

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        async def sql(q, **p):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(q), p)
                return r.all() if r.returns_rows else []

        async def refused(status, error, fn, *args, **kw):
            with pytest.raises(KuraError) as e:
                await call(fn, *args, **kw)
            assert (e.value.status, e.value.error) == (status, error), (e.value.status, e.value.error)

        session_as(None)
        names = {g["name"]: g for g in (await call(G.groups))["groups"]}
        assert set(names) >= {"censor_core", "censor_any"} and names["censor_core"]["owner_only"] is False
        await refused(401, "tag_group_writer_required", G.add, "censor_any", "censored", G.Change(why="x"), req(None))
        await refused(404, "tag_group_not_found", G.add, "no_group", "censored", G.Change(why="x"), req(92))
        await refused(404, "tag_not_found", G.add, "censor_any", "no_such_tag", G.Change(why="x"), req(92))
        out = await call(G.add, "censor_any", "blur_censorship", G.Change(why="an alias finds its tag (test)"), req(92))
        assert out == {"group": "censor_any", "tag": "blur_censor", "tag_id": 503, "added": True}
        assert (await call(G.add, "censor_any", "blur_censor", G.Change(why="again (test)"), req(92)))["added"] is False
        await call(G.add, "censor_any", "nipple_bar", G.Change(why="covers a nipple (test)"), req(92))
        await call(G.add, "censor_core", "censored", G.Change(why="core (test)"), req(92))
        g = await call(G.group, "censor_any", events=False)
        assert [(m["name"], m["added_by"], m["via"]) for m in g["members"]] == [("blur_censor", "lane-test", "agent"),
                                                                             ("nipple_bar", "lane-test", "agent")]
        out = await call(G.remove, "censor_any", "nipple_bar", G.Change(why="not a censor after all (test)"), req(92))
        assert out["removed"] is True

        # a row is not edited, the history is append-only, and a tag's deletion is recorded
        with pytest.raises(Exception, match="not edited"):
            await sql("UPDATE tag_group_member SET why = 'x' WHERE tag_id = 503")
        with pytest.raises(Exception, match="append-only"):
            await sql("DELETE FROM tag_group_event")
        await sql("DELETE FROM tag_name WHERE tag_id = 501")
        await sql("DELETE FROM tag WHERE id = 501")
        ev = (await call(G.group, "censor_any", events=True))["events"]
        assert [(e["tag_id"], e["op"], e["by_name"], e["why"]) for e in ev] == [
            (503, "add", "lane-test", "an alias finds its tag (test)"),
            (502, "add", "lane-test", "covers a nipple (test)"),
            (502, "remove", "lane-test", "not a censor after all (test)")]
        core = (await call(G.group, "censor_core", events=True))
        assert core["members"] == [] and core["events"][-1]["why"] == "the tag was deleted (cascade)"

        # an owner_only group: the owner's session only
        await sql("INSERT INTO tag_group(name, description, owner_only) VALUES ('probe_owner', 'test', true)")
        await refused(403, "tag_group_owner_only", G.add, "probe_owner", "tears", G.Change(why="x (test)"), req(92))
        session_as((91, "owner-test"))
        await call(G.add, "probe_owner", "tears", G.Change(why="the owner's (test)"), req(91))
        m = (await call(G.group, "probe_owner", events=False))["members"][0]
        assert (m["added_by"], m["via"]) == ("owner", "owner_screen")
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
