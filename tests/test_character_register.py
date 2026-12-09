"""POST /api/characters (the lead 12-06, #210): any named caller registers a character's identity from a Kura tag — no
age in it; a second registration of the same tag returns the first; GET by-tag finds it; the machine key alone cannot."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from full_schema import cluster, load


def test_register_by_tag_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age, characters as C

    async def no_session(request, db):
        return None
    monkeypatch.setattr(age, "_session_user", no_session)

    def req(user_id=None):
        return SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=SimpleNamespace(user_id=user_id) if user_id else None),
                               headers={})

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            cat = (await db.execute(text("SELECT min(id) FROM tag_category"))).scalar()
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,:c,now(),1),(902,:c,now(),1)"), {"c": cat})
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (9901,901,'nakano_miku',0),(9902,901,'中野三玖',1),"
                                  "(9903,902,'lain_iwakura',0)"))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (92,'agent-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_character(key,label) VALUES ('lain_iwakura','Lain')"))   # a preset without a tag

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        out = await call(C.register, C.Register(tag="中野三玖", label="Nakano Miku — 五等分の花嫁"), req(92))
        assert out == {"key": "nakano_miku", "label": "Nakano Miku — 五等分の花嫁", "tag": "nakano_miku", "created": True}
        again = await call(C.register, C.Register(tag="nakano_miku"), req(92))
        assert again["key"] == "nakano_miku" and again["created"] is False
        found = await call(C.by_tag, "中野三玖", user=None)
        assert found["key"] == "nakano_miku" and found["state"] == "unrecorded"
        linked = await call(C.register, C.Register(tag="lain_iwakura"), req(92))                # links the preset's tag
        assert linked["key"] == "lain_iwakura" and linked.get("linked") is True
        with pytest.raises(KuraError) as e:
            await call(C.register, C.Register(tag="no_such_tag"), req(92))
        assert e.value.status == 404
        with pytest.raises(KuraError) as e:
            await call(C.register, C.Register(tag="nakano_miku"), req(None))
        assert e.value.status == 401
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
