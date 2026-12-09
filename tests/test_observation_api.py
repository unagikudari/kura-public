"""/api/observations on the real schema (0243, #242): the observer and its kind come from the caller, never the body —
an agent token writes agent_eye (or judge when it says so) and can never write 'human'; the owner's session writes
'human'; the machine key alone is refused; a database refusal (an agent retracting a person's row, a broken detail)
is a 4xx; the agent view shows the person's row where one exists."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from full_schema import cluster, load


def test_the_observation_api_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age, observations as O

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
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,2) i"""))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        pick = {"family": "f", "verdict": "out", "why": "mosaic"}
        session_as(None)                                                     # an agent's token
        out = await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="teacher_pick", detail=pick),
                                                        O.Observation(post_id=2, domain="judge", judge=True,
                                                                      detail={"question_ref": "q1", "label": "yes"})]), req(92))
        assert out["observer"] == "agent-test" and out["written"] == 2
        eye_id = out["ids"][0]
        with pytest.raises(KuraError) as e:                                  # the machine key names no one
            await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="pose", detail={})]), req(None))
        assert e.value.status == 401
        with pytest.raises(KuraError) as e:                                  # a broken detail is a 422, not a 500
            await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="concept", detail={"family": "f"})]), req(92))
        assert e.value.status == 422

        session_as((91, "owner-test"))                                       # the owner's browser session
        person = await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="teacher_pick",
                                                                         detail={**pick, "verdict": "in", "why": "looked"})]), req(91))
        rows = (await call(O.read, post_ids="1,2", kind="agent_eye", domain=None))["rows"]
        assert {(r["post_id"], r["observer_kind"]) for r in rows} == {(1, "human")}      # ⑦ the person's row wins
        assert [r["observer_kind"] for r in (await call(O.read, post_ids="2", kind="judge", domain=None))["rows"]] == ["judge"]
        with pytest.raises(KuraError) as e:                                  # a person is not a judge
            await call(O.write, O.Write(observations=[O.Observation(post_id=2, domain="pose", judge=True, detail={})]), req(91))
        assert e.value.status == 422

        session_as(None)                                                     # the agent cannot retract the person's row
        with pytest.raises(KuraError) as e:
            await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="teacher_pick", detail={},
                                                                    retracts_id=person["ids"][0], reason="disagree (test)")]), req(92))
        assert e.value.status == 403
        await call(O.write, O.Write(observations=[O.Observation(post_id=1, domain="teacher_pick", detail={},
                                                                retracts_id=eye_id, reason="mine was wrong (test)")]), req(92))
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
