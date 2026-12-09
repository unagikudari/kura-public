"""/api/age against the real 0235 schema on a disposable PostgreSQL 18 cluster (tests/full_schema.py): an agent asks,
the queue lists it with its reason and facets, an agent session is refused and an owner session answers, the state and
the detail follow (exact_dup copy included), a withdrawal by someone else is refused, the database's refusals become
403/409/404 answers, not 500s."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from full_schema import cluster, load


def test_the_age_api_on_the_real_schema(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age

    def req(user_id=None):
        return SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=SimpleNamespace(user_id=user_id) if user_id else None),
                               headers={})

    def session_as(who):
        async def fake(request, db):
            return who
        monkeypatch.setattr(age, "_session_user", fake)

    resp = SimpleNamespace(headers={})

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,4) i"""))
            await db.execute(text("UPDATE post SET status='exact_dup', duplicate_of=1 WHERE id=2"))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0),
                       (93,'other-agent','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))
            await db.execute(text("""INSERT INTO tag_category(id,name,color,"default","order",version)
                SELECT 95,'agetest','#000',false,95,1 WHERE NOT EXISTS (SELECT 1 FROM tag_category WHERE id = 95)"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version,description) VALUES "
                                  "(951,95,now(),1,'A synthetic tag (test).'),(952,95,now(),1,NULL)"))
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (951,951,'x',0),(952,952,'y',0)"))

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        session_as(None)
        out = await call(age.ask, age.Ask(post_ids=[1, 3, 99], reason="age_doubt", evidence={"kind": "face"}), req(92))
        assert out == {"asked": [1, 3], "already_waiting": [], "unknown_posts": [99]}
        again = await call(age.ask, age.Ask(post_ids=[1, 4], reason="character_guess", evidence={"tags": ["x"]}), req(92))
        assert again == {"asked": [4], "already_waiting": [1], "unknown_posts": []}

        q = await call(age.queue, req(92), resp, reason=None, limit=50, offset=0)
        assert q["total"] == 4 and q["can_answer"] is False                 # 1, its copy 2, 3, 4
        assert q["facets"]["reason"] == {"age_doubt": 3, "character_guess": 1}
        w = await call(age.waiting, req(92), resp)                        # the header's entry: the same count
        assert w == {"pending": q["total"], "can_answer": False}
        only = await call(age.queue, req(92), resp, reason="character_guess", limit=50, offset=0)
        assert [r["post_id"] for r in only["rows"]] == [4] and only["rows"][0]["asked_by"] == "agent-test"
        # the evidence's tags come with tag.description, the only source of the words (#388)
        assert only["rows"][0]["tags"] == [{"name": "x", "description": "A synthetic tag (test)."}]
        assert age._evidence_tags({"tags": "['x', 'y']", "loras": "['l']"}) == ["x", "y"]
        assert age._evidence_tags({"tag": "x", "stratum": "s", "seed": 1}) == ["x"]    # an age_tag_sample question
        assert await call(lambda names, db: age._tag_descriptions(db, names), {"x", "y", "unknown"}) == {"x": "A synthetic tag (test).", "y": None}

        # an agent's browser session is not the owner's: refused here, and by the database underneath
        session_as((92, "agent-test"))
        with pytest.raises(KuraError) as e:
            await call(age.answer, age.Answer(post_id=1, answer="not_child"), req(92))
        assert e.value.status == 403

        session_as((91, "owner-test"))
        detail = await call(age.answer, age.Answer(post_id=1, answer="not_child"), req(91))
        assert detail["state"] == "not_child" and detail["answers"][0]["answer"] == "not_child"
        st = await call(age.state, resp, post_ids="1,2,3,4,5")
        assert {k: v["state"] for k, v in st["states"].items()} == {"1": "not_child", "2": "not_child", "3": "pending", "4": "pending"}
        assert st["states"]["2"]["answered_on"] == 1                        # the copy carries the answer on post 1

        # a post the owner answered not_child is not asked again — nor its exact copy (owner 12-05)
        session_as(None)
        again = await call(age.ask, age.Ask(post_ids=[1, 2], reason="judge_flag"), req(92))
        assert again["asked"] == [] and again["refused_owner_answered_not_child"] == [1, 2]
        session_as((91, "owner-test"))
        copy = await call(age.post_detail, 2, req(91), resp)
        assert copy["state"] == "not_child" and copy["can_answer"] is True and copy["questions"]
        assert copy["askable"] is False                                    # answered not_child: no 「年齢を問う」
        assert (await call(age.post_detail, 3, req(91), resp))["askable"] is False   # no age tag, no judge flag

        # the owner's not_child closed the copy's question (0236, owner 12-05: not asked again)
        assert copy["questions"][0].get("withdrawn_reason", "owner answered not_child") == "owner answered not_child"
        # withdrawing: someone else's question is refused; the asker's is withdrawn; twice is a 409 from the database
        qid = (await call(age.post_detail, 3, req(92), resp))["questions"][0]["id"]
        session_as(None)
        with pytest.raises(KuraError) as e:
            await call(age.withdraw, qid, age.Withdraw(reason="not mine (test)"), req(93))
        assert e.value.status == 403
        qid4 = (await call(age.post_detail, 4, req(92), resp))["questions"][0]["id"]
        assert await call(age.withdraw, qid4, age.Withdraw(reason="asked by mistake (test)"), req(92)) == {"withdrawn": qid4}
        with pytest.raises(KuraError) as e:
            await call(age.withdraw, qid4, age.Withdraw(reason="again (test)"), req(92))
        assert e.value.status == 409
        st = await call(age.state, resp, post_ids="4")
        assert st["states"].get("4", {}).get("state") in (None, )                  # nothing asked, nothing answered

        # 取り消し (owner 12-06): the owner takes an answer back and the post is pending again with its question open;
        # anyone else is refused; a second retraction finds nothing to take back
        session_as((91, "owner-test"))
        child = await call(age.answer, age.Answer(post_id=3, answer="child"), req(91))
        assert child["state"] == "child"
        aid = child["answers"][0]["id"]
        session_as((92, "agent-test"))
        with pytest.raises(KuraError) as e:
            await call(age.retract, aid, req(92))
        assert e.value.status == 403
        session_as((91, "owner-test"))
        back = await call(age.retract, aid, req(91))
        assert back["retracted"] == aid and back["state"] == "pending" and back["answers"][0]["retracted"] is True
        with pytest.raises(KuraError) as e:
            await call(age.retract, aid, req(91))
        assert e.value.status == 404

        # the batch (a worker's sweep): each post its own ground and its own result; a refused item stops nothing
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,
                "mime-type") VALUES (60,1,now(),'safe','image','t60',10,'ok','','image/png')"""))
        session_as(None)
        out = await call(age.ask_batch, age.AskBatch(items=[
            age.AskItem(post_id=4, reason="judge_flag", evidence={"judge": "test"}),
            age.AskItem(post_id=4, reason="youth_tag"),                       # listed twice: the first item asks
            age.AskItem(post_id=3, reason="youth_tag"),
            age.AskItem(post_id=1, reason="judge_flag"),
            age.AskItem(post_id=60, reason="age_doubt", evidence={"kind": "height"}),
            age.AskItem(post_id=99, reason="judge_flag")]), req(92))
        assert {r["post_id"]: r["result"] for r in out["results"]} == {
            1: "refused_owner_answered_not_child", 3: "already_waiting", 4: "asked",
            60: "age_doubt_kind_required", 99: "unknown_post"}
        assert out["counts"]["asked"] == 1 and out["refused_reason"]
        q4 = (await call(age.post_detail, 4, req(92), resp))["questions"]
        assert [x["reason"] for x in q4 if not x.get("withdrawn_at") and not x.get("withdrawn_reason")][:1] == ["judge_flag"]
        with pytest.raises(KuraError) as e:                              # the machine key alone names no one
            await call(age.ask_batch, age.AskBatch(items=[age.AskItem(post_id=60, reason="judge_flag")]), req(None))
        assert e.value.status == 401

        # #342: the age page reads each age tag's precision from the 2-minute statistic, not the view per request
        from api.services import dashboard_stats
        assert (await call(age.tag_precision, resp)) == {"rows": [], "computed_at": None}
        async with AsyncSession(engine) as db:
            done = await dashboard_stats.refresh(db, ["age_tag_precision"])
        assert isinstance(done["age_tag_precision"], int), done
        tp = await call(age.tag_precision, resp)
        assert tp["computed_at"] and isinstance(tp["rows"], list)
        assert all({"tag", "precision", "precision_low", "precision_high", "tagged_posts"} <= set(r) for r in tp["rows"])

        # a migrated question has no asker: it is listed (asked_by 'migration'), not counted and dropped (12-05 production)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES (5,1,now(),'safe','image','t5',10,'ok','','image/png')"""))
            await db.execute(text("INSERT INTO age_question (post_id, reason, evidence, asked_by_user_id, via) "
                                  "VALUES (5, 'migrated', '{\"from\": \"test\"}', NULL, 'migration')"))
        mq = await call(age.queue, req(92), resp, reason="migrated", limit=50, offset=0)
        assert mq["total"] == len(mq["rows"]) >= 1 and mq["rows"][-1]["post_id"] == 5 and mq["rows"][-1]["asked_by"] == "migration"
        assert (await call(age.post_detail, 5, req(92), resp))["questions"][0]["asked_by"] == "migration"

        # characters: the waiting list puts the ones whose evidence says minor first; only the owner answers
        from api.routers import characters as ch
        async with engine.begin() as db:
            await db.execute(text("INSERT INTO kura_character(key,label) VALUES ('aira','Aira'),('lain_iwakura','Lain'),('zeta','Zeta')"))
        session_as(None)
        await call(ch.ask, "zeta", ch.Ask(evidence={"note": "no canon age found (test)"}), req(92))
        await call(ch.ask, "aira", ch.Ask(evidence={"minor": True, "reason": "ダンダダン: 高校生 (test)"}), req(92))
        with pytest.raises(KuraError) as e:
            await call(ch.ask, "nobody", ch.Ask(evidence={"x": 1}), req(92))
        assert e.value.status == 404
        lst = await call(ch.list_characters, req(92), resp, state="unrecorded", q=None, limit=100, offset=0)
        assert [r["key"] for r in lst["rows"]] == ["aira", "zeta", "lain_iwakura"]       # minor evidence first, then asked, then never asked
        assert lst["rows"][0]["evidence"]["reason"].startswith("ダンダダン") and lst["can_answer"] is False
        session_as((92, "agent-test"))
        with pytest.raises(KuraError) as e:
            await call(ch.answer, "lain_iwakura", ch.Answer(verdict="not_minor"), req(92))
        assert e.value.status == 403
        session_as((91, "owner-test"))
        out = await call(ch.answer, "lain_iwakura", ch.Answer(verdict="not_minor", reason="owner saw the pictures (test)"), req(91))
        assert out["state"] == "not_minor"
        session_as(None)
        with pytest.raises(KuraError) as e:                      # a character the owner answered not_minor is not asked again
            await call(ch.ask, "lain_iwakura", ch.Ask(evidence={"note": "again (test)"}), req(92))
        assert e.value.status == 409
        session_as((91, "owner-test"))
        facets = (await call(ch.list_characters, req(91), resp, state=None, q=None, limit=100, offset=0))["facets"]["state"]
        assert facets == {"unrecorded": 2, "not_minor": 1}
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))


def test_pool_bulk_age_answers_on_the_real_schema(monkeypatch):
    """One pool, one answer (owner 2026-12-10): the coverage counts split answered / waiting / never-asked, an
    agent session is refused, the owner's bulk answer records only the unanswered members (a waiting member's
    question closes with its answer), an already-answered member is never recorded twice, and a second bulk call
    records nothing."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from api.errors import KuraError
    from api.routers import age

    def req(user_id=None):
        return SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=SimpleNamespace(user_id=user_id) if user_id else None),
                               headers={})

    def session_as(who):
        async def fake(request, db):
            return who
        monkeypatch.setattr(age, "_session_user", fake)

    resp = SimpleNamespace(headers={})

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,3) i"""))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))
            await db.execute(text("""INSERT INTO pool(id,category_id,version,creation_time)
                SELECT 77, (SELECT id FROM pool_category ORDER BY id LIMIT 1), 1, now()"""))
            await db.execute(text("INSERT INTO pool_post(pool_id,post_id,ord) VALUES (77,1,0),(77,2,1),(77,3,2)"))
            await db.execute(text("""INSERT INTO tag_category(id,name,color,"default","order",version)
                SELECT 96,'agebulk','#000',false,96,1 WHERE NOT EXISTS (SELECT 1 FROM tag_category WHERE id = 96)"""))
            await db.execute(text("INSERT INTO tag(id,category_id,creation_time,version,description) VALUES "
                                  "(961,96,now(),1,'child tag (test)')"))
            await db.execute(text("INSERT INTO tag_name(tag_name_id,tag_id,name,ord) VALUES (961,961,'child',0)"))
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES (2,961)"))   # post 2 carries the tagger's child tag

        async def call(fn, *args, **kw):
            async with AsyncSession(engine) as db:
                await db.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await fn(*args, db=db, **kw)

        # post 1 answered alone, post 3 asked and waiting, post 2 never asked
        session_as(None)
        await call(age.ask, age.Ask(post_ids=[3], reason="age_doubt", evidence={"kind": "face"}), req(92))
        session_as((91, "owner-test"))
        await call(age.answer, age.Answer(post_id=1, answer="not_child"), req(91))

        pending = await call(age.pool_pending, 77, resp)
        assert pending["counts"] == {"members": 3, "not_child": 1, "child": 0, "unknown": 0,
                                      "pending": 1, "unanswered": 1}
        assert pending["answerable_ids"] == [2, 3]
        with pytest.raises(KuraError) as e:
            await call(age.pool_pending, 999, resp)
        assert e.value.status == 404

        # an agent's session cannot bulk-answer, and records nothing
        session_as((92, "agent-test"))
        with pytest.raises(KuraError) as e:
            await call(age.pool_answer, 77, age.PoolAnswer(answer="not_child"), req(92))
        assert e.value.status == 403 and e.value.error == "age_owner_only"

        session_as((91, "owner-test"))
        out = await call(age.pool_answer, 77, age.PoolAnswer(answer="not_child", note="pool を見て確認 (test)"), req(91))
        assert out["recorded"] == 2 and out["closed_questions"] == 1
        assert out["counts_before"]["not_child"] == 1
        st = await call(age.state, resp, post_ids="1,2,3")
        assert {k: v["state"] for k, v in st["states"].items()} == {"1": "not_child", "2": "not_child", "3": "not_child"}
        async with AsyncSession(engine) as db:
            notes = (await db.execute(text(
                "SELECT post_id, count(*), min(note) FROM age_answer WHERE post_id IN (1,2,3) GROUP BY post_id ORDER BY post_id"))).all()
        assert [(r[0], r[1]) for r in notes] == [(1, 1), (2, 1), (3, 1)]     # post 1 not recorded twice
        assert notes[1][2].startswith("pool 77 bulk: pool を見て確認")
        # the not_child answers also treat the child tag (owner 2026-12-10): post 2's tag comes off, and every
        # answered post carries the absent pin (1 from its single answer, 2-3 from the bulk)
        assert out["child_tag_removed"] == 1
        async with AsyncSession(engine) as db:
            pins = (await db.execute(text(
                "SELECT post_id, state, pinned_by FROM post_tag_pin WHERE tag_id = 961 ORDER BY post_id"))).all()
            tagged = (await db.execute(text("SELECT count(*) FROM post_tag WHERE post_id = 2 AND tag_id = 961"))).scalar()
            ver = (await db.execute(text("SELECT version FROM post WHERE id = 2"))).scalar()
        assert [(r[0], r[1], r[2]) for r in pins] == [(1, "absent", "owner-test"), (2, "absent", "owner-test"),
                                                       (3, "absent", "owner-test")]
        assert tagged == 0 and ver == 2

        again = await call(age.pool_answer, 77, age.PoolAnswer(answer="child"), req(91))
        assert again["recorded"] == 0 and again["counts_before"]["not_child"] == 3
        with pytest.raises(KuraError) as e:
            await call(age.pool_answer, 999, age.PoolAnswer(answer="not_child"), req(91))
        assert e.value.status == 404
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
