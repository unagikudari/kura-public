"""/api/rulings on the real schema (#324 step 1): a lead transcription is the owner's ruling and needs a source; a lane
writes owner_only topics never; the owner's session writes via owner_screen and is the only one that revokes; the machine
key writes nothing; the database's refusals come back as answers. Every migration to head on a disposable PostgreSQL 18."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from full_schema import cluster, load


def test_the_rulings_api_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age, rulings as R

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
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'lead-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        async def refused(status, error, fn, *args, **kw):
            with pytest.raises(KuraError) as e:
                await call(fn, *args, **kw)
            assert (e.value.status, e.value.error) == (status, error), (e.value.status, e.value.error)

        session_as(None)
        await refused(401, "ruling_writer_required", R.add, R.NewRuling(topic="lora_hold", text="x"), req(None))
        charter = R.NewRuling(topic="teacher_charter", rule={"key": "school"}, text="学校は使用していい (test)",
                              via="lead_transcribed", source_ref="owner 12-03 (test)")
        a = (await call(R.add, charter, req(92)))["ruling"]
        assert (a["via"], a["decided_by"], a["recorded_by_user_id"]) == ("lead_transcribed", "owner", 92)
        await refused(422, "ruling_source_required", R.add,
                      R.NewRuling(topic="teacher_charter", text="x (test)", via="lead_transcribed"), req(92))
        await refused(403, "ruling_refused", R.add,
                      R.NewRuling(topic="lora_use", subject_kind="lora", subject_ref="abc", text="x (test)", decided_by="a-lane"), req(92))
        await refused(422, "ruling_unknown_topic", R.add, R.NewRuling(topic="no_such_topic", text="x (test)", decided_by="a-lane"), req(92))
        await refused(422, "ruling_subject_mismatch", R.add, R.NewRuling(topic="lora_hold", subject_kind="lora", text="x", decided_by="l"), req(92))
        await refused(403, "ruling_owner_screen_only", R.add, R.NewRuling(topic="lora_hold", text="x", via="owner_screen"), req(92))
        hold = (await call(R.add, R.NewRuling(topic="lora_hold", subject_kind="lora", subject_ref="abc", rule={"hold": True},
                                              text="待つ (test)", decided_by="a-lane"), req(92)))["ruling"]
        assert hold["via"] == "agent"
        cur = await call(R.list_rulings, req(92), topic=None, subject_kind=None, subject_ref=None, all=False)
        assert [r["id"] for r in cur["rulings"]] == [a["id"], hold["id"]] and cur["source"] == "ruling_current"
        assert "storage_policy" in {t["topic"] for t in (await call(R.topics, req(92)))["topics"]}

        # only the owner revokes; a revoked ruling leaves the current list and stays in ?all=1
        await refused(403, "ruling_refused", R.revoke, hold["id"], req(92))     # decided by a-lane, not lead-test
        await refused(403, "ruling_refused", R.revoke, a["id"], req(92))        # an owner_only topic: the owner only
        mine_hold = (await call(R.add, R.NewRuling(topic="lora_hold", subject_kind="lora", subject_ref="def", text="x (test)",
                                                   decided_by="lead-test"), req(92)))["ruling"]
        gone = (await call(R.revoke, mine_hold["id"], req(92)))["ruling"]       # whoever decided it may revoke it
        assert gone["revoked_by"] == "lead-test"
        session_as((91, "owner-test"))
        out = (await call(R.revoke, hold["id"], req(91)))["ruling"]
        assert out["revoked_by"] == "owner" and out["revoked_at"]
        await refused(409, "ruling_already_revoked", R.revoke, hold["id"], req(91))
        await refused(404, "ruling_not_found", R.revoke, 999999, req(91))
        mine = (await call(R.add, R.NewRuling(topic="storage_policy", rule={"key": "heic"}, text="iPhone の HEIC と同じで良い (test)",
                                              decided_by="anyone"), req(91)))["ruling"]
        assert (mine["via"], mine["decided_by"]) == ("owner_screen", "owner")   # the owner's screen: always the owner's
        session_as(None)
        cur = await call(R.list_rulings, req(92), topic=None, subject_kind=None, subject_ref=None, all=False)
        assert [r["id"] for r in cur["rulings"]] == [a["id"], mine["id"]]
        every = await call(R.list_rulings, req(92), topic="lora_hold", subject_kind=None, subject_ref=None, all=True)
        assert [r["id"] for r in every["rulings"]] == [hold["id"], mine_hold["id"]]
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
