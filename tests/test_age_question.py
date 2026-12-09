"""age_question / age_answer / age_state (0235, #194, docs/notes/age-question-design.md): workers only ask, only the
owner answers (the database checks it), the state is derived and covers exact_dup copies, nothing is rewritten.
Runs every migration to head on a disposable PostgreSQL 18 cluster (tests/full_schema.py)."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import pytest

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]
migration = importlib.import_module("api.alembic.versions.0235_age_question")


def test_the_tables_are_canonical_only():
    # read as text: replication/ is not in the public artifact, and this test is
    policy = (REPO / "replication/publication_policy.py").read_text()
    CANONICAL_ONLY_TABLES = policy.split("CANONICAL_ONLY_TABLES: frozenset[str] = frozenset(", 1)[1].split(")", 1)[0]
    topology = (REPO / "replication/kura_topology.sql").read_text()
    for t in ("kura_owner", "age_question", "age_answer", "age_state", "kura_character", "character_age_question", "character_age_answer"):
        assert f"'{t}'" in CANONICAL_ONLY_TABLES and f"'{t}'" in topology


def test_height_and_build_cannot_be_grounds():
    assert migration.DOUBT_KINDS == ("face", "body_without_secondary_sex_characteristics", "clothes_or_belongings", "context")


def test_only_the_owner_answers_and_the_state_follows():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **params):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), params)
                return r.all() if r.returns_rows else []

        async def state():
            return {r[0]: r[1] for r in await run("SELECT post_id, state FROM age_state")}

        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,5) i"""))
            await db.execute(text("UPDATE post SET status='exact_dup', duplicate_of=1 WHERE id=2"))
            await db.execute(text("""INSERT INTO "user"(id,name,rank,creation_time,avatar_style,version,password_revision)
                VALUES (91,'owner-test','administrator',now(),'gravatar',1,0),(92,'agent-test','regular',now(),'gravatar',1,0)"""))
            await db.execute(text("INSERT INTO kura_owner(user_id, note) VALUES (91, 'test owner')"))

        # a worker asks; a doubt has to say where in the picture
        await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) VALUES "
                  "(1,'age_doubt','{\"kind\":\"face\"}',92,'token'),(3,'character_guess','{\"tags\":[\"x\"]}',92,'mcp')")
        assert await state() == {1: "pending", 2: "pending", 3: "pending"}      # the copy of 1 waits too
        with pytest.raises(Exception, match="age_question_evidence_check|check constraint"):
            await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) "
                      "VALUES (4,'age_doubt','{\"kind\":\"height\"}',92,'token')")

        # an agent cannot answer, not through the function and not directly
        with pytest.raises(Exception) as e:
            await run("SELECT age_answer_record(1,'not_child',NULL,92,'session','')")
        assert "42501" in str(e.value) or "not the owner" in str(e.value)
        with pytest.raises(Exception, match="written only"):
            await run("INSERT INTO age_answer(post_id,answer,answered_by_user_id,via) VALUES (1,'not_child',91,'session')")

        # the owner answers; the answer counts for the copy; unknown keeps the post out
        await run("SELECT age_answer_record(1,'not_child',NULL,91,'session','')")
        await run("SELECT age_answer_record(3,'unknown',NULL,91,'session','')")
        assert await state() == {1: "not_child", 2: "not_child", 3: "unknown"}

        # owner 12-05: a post answered not_child is never asked again (nor its copy), and its open question was closed
        with pytest.raises(Exception, match="not asked again"):
            await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) VALUES (2,'judge_flag','{}',92,'token')")
        assert (await run("SELECT withdrawn_reason, withdrawn_by_user_id FROM age_question WHERE post_id = 1"))[0] == (
            "owner answered not_child", 91)
        # an 'unknown' can be asked about again (a new ground), and withdrawing that question gives the answer back
        qid = (await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) "
                         "VALUES (3,'judge_flag','{}',92,'token') RETURNING id"))[0][0]
        assert (await state())[3] == "pending"
        await run("SELECT age_question_withdraw(:q, 92, 'flagged by mistake (test)')", q=qid)
        assert (await state())[3] == "unknown"
        with pytest.raises(Exception, match="already withdrawn"):
            await run("SELECT age_question_withdraw(:q, 92, 'again (test)')", q=qid)

        # nothing is rewritten, and nobody writes the state by hand
        for sql in ("UPDATE age_answer SET answer='child'", "DELETE FROM age_answer", "DELETE FROM age_question",
                    "UPDATE age_question SET note='x'", "UPDATE age_state SET state='not_child'"):
            with pytest.raises(Exception):
                await run(sql)

        # a post that becomes a copy of an answered post takes its answer
        async with engine.begin() as db:
            await db.execute(text("UPDATE post SET status='exact_dup', duplicate_of=1 WHERE id=5"))
        assert (await state())[5] == "not_child"

        # the gate reads only age_state: 3 is 'unknown' (kept out), the answered copies 1, 2, 5 pass; a new question holds
        from api.services.age_pending import pending
        async with engine.connect() as c:
            r = await pending(c)
        assert r["post_ids"] == [3] and r["unknown"] == [3] and r["complete"] and r["source"] == "age_state"
        await run("INSERT INTO age_question(post_id,reason,evidence,asked_by_user_id,via) VALUES (4,'judge_flag','{}',92,'token')")
        async with engine.connect() as c:
            assert (await pending(c))["post_ids"] == [3, 4]

        # characters: a worker's canon finding is a question; only the owner answers; a newer question asks again
        await run("INSERT INTO kura_character(key,label) VALUES ('lain_iwakura','Lain')")
        assert (await run("SELECT state FROM character_age WHERE key='lain_iwakura'"))[0][0] == "unrecorded"
        await run("INSERT INTO character_age_question(character_key,evidence,asked_by_user_id,via) "
                  "VALUES ('lain_iwakura','{\"canon\":\"middle school (test)\",\"source\":\"ep1\"}',92,'token')")
        with pytest.raises(Exception, match="not the owner"):
            await run("SELECT character_age_answer_record('lain_iwakura','minor','',NULL,92,'session')")
        with pytest.raises(Exception, match="written only"):
            await run("INSERT INTO character_age_answer(character_key,verdict,answered_by_user_id,via) "
                      "VALUES ('lain_iwakura','minor',91,'session')")
        await run("SELECT character_age_answer_record('lain_iwakura','not_minor','owner saw the pictures (test)',NULL,91,'session')")
        assert (await run("SELECT state FROM character_age WHERE key='lain_iwakura'"))[0][0] == "not_minor"
        with pytest.raises(Exception, match="not asked again"):
            await run("INSERT INTO character_age_question(character_key,evidence,asked_by_user_id,via) "
                      "VALUES ('lain_iwakura','{\"note\":\"new finding (test)\"}',92,'mcp')")
        assert (await run("SELECT count(*) FROM character_age_question WHERE character_key='lain_iwakura' "
                          "AND withdrawn_reason = 'owner answered not_minor'"))[0][0] == 1
        await run("INSERT INTO kura_character(key,label) VALUES ('other_char','O')")
        qid = (await run("INSERT INTO character_age_question(character_key,evidence,asked_by_user_id,via) "
                         "VALUES ('other_char','{\"note\":\"x (test)\"}',92,'mcp') RETURNING id"))[0][0]
        await run("SELECT character_age_question_withdraw(:q, 92, 'mistake (test)')", q=qid)
        assert (await run("SELECT state FROM character_age WHERE key='other_char'"))[0][0] == "unrecorded"
        for sql in ("UPDATE character_age_answer SET verdict='minor'", "DELETE FROM character_age_answer",
                    "DELETE FROM character_age_question", "UPDATE character_age_question SET evidence='{\"x\":1}'"):
            with pytest.raises(Exception):
                await run(sql)
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))


def test_the_import_finds_the_owners_character_rulings(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("age_import", REPO / "scripts/age_import.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    (tmp_path / "characters.json").write_text(__import__("json").dumps({
        "higuchi_kaede": {"label": "K", "minor": False, "adult_confirmed": True,
                          "minor_reason": "owner 判断 12-05: 成人 —「すでにデビューから 5 年以上」"},
        "rhea_own": {"label": "R", "minor": False, "adult_confirmed": True, "minor_reason": "成人女性（owner 2026-11-23「明らかに成人だ」）"},
        "fuuka": {"label": "F", "minor": True, "minor_reason": "自動判定: high school"},
        "emma": {"label": "E", "minor": False, "adult_confirmed": True, "minor_reason": "成人女性。年齢の明記なし（2026-11-15 確認）"},
        "plain": {"label": "P", "minor": False, "adult_confirmed": True, "minor_reason": ""}}, ensure_ascii=False))
    (tmp_path / "fuuka.txt").write_text("x\n# minor\n")
    got = {k: (a, e) for k, _l, a, e in mod.classify_characters(tmp_path / "characters.json")}
    assert got["higuchi_kaede"][0][0] == "not_minor" and got["higuchi_kaede"][0][2].isoformat().startswith("2026-12-05")
    assert got["rhea_own"][0][2].isoformat().startswith("2026-11-23")
    # a worker's check, an automatic guess and a bare flag are evidence for the owner, never answers
    assert got["emma"][0] is None and got["plain"][0] is None and got["fuuka"][0] is None
    assert got["fuuka"][1]["kind"] == "automatic_guess" and got["fuuka"][1]["minor_line"] is True


def test_the_gate_decides_by_the_owners_answers_only():
    """owner 12-05 22:2x: a tagger's child tag is a guess — the gate reads age_state only (pending / child / unknown)."""
    from api.services import age_pending
    assert "post_tag" not in age_pending.GATE and "tag_name" not in age_pending.GATE
    from api.routers.age import ASKABLE
    assert "tagger_youth_tag" in ASKABLE
    mig = importlib.import_module("api.alembic.versions.0241_age_question_tagger_youth_tag")
    assert "tagger_youth_tag" in mig.REASONS and mig.OLD_CODE_COMPATIBLE is True
