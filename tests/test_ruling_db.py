"""ruling / ruling_topic / ruling_current (0271, 0272, #324 step 1, docs/notes/ruling.md): append-only, owner_only topics
decided by the owner only, a topic's required rule keys, revocation once, superseding within a topic, and the view.
Runs every migration to head on a disposable PostgreSQL 18 cluster (tests/full_schema.py)."""
from __future__ import annotations

import asyncio

import pytest

from full_schema import cluster, load


def test_rulings_are_append_only_and_owner_only_topics_need_the_owner():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **params):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), params)
                return r.all() if r.returns_rows else []

        async def current():
            return sorted(r[0] for r in await run("SELECT id FROM ruling_current"))

        topics = {r[0]: r[1] for r in await run("SELECT topic, owner_only FROM ruling_topic")}
        assert topics["storage_policy"] is True and topics["teacher_charter"] is True and topics["lora_hold"] is False
        # 0294 (the lead 12-07, task #228): teacher_charter names its keys per subject kind — one vocabulary for the lead who writes the rows
        # and the gate that reads them (the gate read own_generation_exception while the rows said generated_teacher_exception)
        keys = (await run("SELECT schema->'keys' FROM ruling_topic WHERE topic = 'teacher_charter'"))[0][0]
        assert keys["pool"]["generated_teacher_exception"] == "boolean" and keys["lora"]["own_lora_output_as_teacher"] == "boolean"
        assert "own_generation_exception" not in keys["pool"]

        add = ("INSERT INTO ruling (topic, subject_kind, subject_ref, rule, text, decided_by, via, source_ref) "
               "VALUES (:t, :k, :r, CAST(:rule AS jsonb), :x, :by, :via, 'test') RETURNING id")
        a = (await run(add, t="teacher_charter", k="global", r=None, rule='{"key": "school"}',
                       x="学校の要素は年齢の根拠でない (test)", by="owner", via="lead_transcribed"))[0][0]
        # an owner_only topic refuses anyone but the owner, whatever the path
        with pytest.raises(Exception, match="decided by the owner only"):
            await run(add, t="lora_use", k="lora", r="abc", rule="{}", x="x (test)", by="some-lane", via="agent")
        # a lead transcription is always the owner's ruling (CHECK)
        with pytest.raises(Exception, match="check constraint"):
            await run(add, t="lora_hold", k="lora", r="abc", rule="{}", x="x (test)", by="some-lane", via="lead_transcribed")
        # global has no subject, anything else has one
        with pytest.raises(Exception, match="check constraint"):
            await run(add, t="lora_hold", k="lora", r=None, rule="{}", x="x (test)", by="some-lane", via="agent")
        b = (await run(add, t="lora_hold", k="lora", r="abc", rule='{"hold": true}', x="待つ (test)", by="some-lane", via="agent"))[0][0]
        assert await current() == [a, b]

        # a topic's schema names the keys a rule must carry
        await run("INSERT INTO ruling_topic (topic, schema, owner_only, description) "
                  "VALUES ('probe_t', '{\"required\": [\"why\"]}', false, 'test')")
        with pytest.raises(Exception, match="needs rule.why"):
            await run(add, t="probe_t", k="global", r=None, rule="{}", x="x (test)", by="l", via="agent")

        # superseding: the old row leaves the view; only within its topic
        c = (await run(add + "", t="lora_hold", k="lora", r="abc", rule='{"hold": false}', x="解く (test)", by="some-lane", via="agent"))[0][0]
        await run("UPDATE ruling SET revoked_at = NULL WHERE id = :i", i=c)        # a no-op update is allowed
        with pytest.raises(Exception, match="another topic"):
            await run("INSERT INTO ruling (topic, subject_kind, rule, text, decided_by, via, supersedes) "
                      "VALUES ('teacher_charter', 'global', '{}', 'x (test)', 'owner', 'lead_transcribed', :s)", s=b)
        d = (await run("INSERT INTO ruling (topic, subject_kind, subject_ref, rule, text, decided_by, via, supersedes) "
                       "VALUES ('lora_hold', 'lora', 'abc', '{}', '置き換え (test)', 'some-lane', 'agent', :s) RETURNING id", s=b))[0][0]
        assert await current() == [a, c, d]

        # append-only: no delete, no rewrite; a revocation happens once and brings back what the row superseded
        for sql in ("DELETE FROM ruling WHERE id = :i", "UPDATE ruling SET text = 'rewritten' WHERE id = :i",
                    "UPDATE ruling SET decided_by = 'someone' WHERE id = :i"):
            with pytest.raises(Exception, match="append-only"):
                await run(sql, i=a)
        await run("UPDATE ruling SET revoked_at = now(), revoked_by = 'owner' WHERE id = :i", i=d)
        assert await current() == [a, b, c]
        with pytest.raises(Exception, match="already revoked"):
            await run("UPDATE ruling SET revoked_at = now(), revoked_by = 'owner' WHERE id = :i", i=d)
        with pytest.raises(Exception, match="not revoked"):
            await run("INSERT INTO ruling (topic, subject_kind, rule, text, decided_by, via, revoked_at, revoked_by) "
                      "VALUES ('lora_hold', 'global', '{}', 'x (test)', 'l', 'agent', now(), 'owner')")
        # who revokes: an owner_only topic's ruling the owner only; another the owner or whoever decided it
        with pytest.raises(Exception, match="by the owner or by whoever decided it"):
            await run("UPDATE ruling SET revoked_at = now(), revoked_by = 'some-lane' WHERE id = :i", i=a)   # teacher_charter
        with pytest.raises(Exception, match="by the owner or by whoever decided it"):
            await run("UPDATE ruling SET revoked_at = now(), revoked_by = 'another-lane' WHERE id = :i", i=c)
        e = (await run(add, t="lora_hold", k="lora", r="xyz", rule="{}", x="e (test)", by="some-lane", via="agent"))[0][0]
        await run("UPDATE ruling SET revoked_at = now(), revoked_by = 'some-lane' WHERE id = :i", i=e)
        # a ruling that supersedes another until a date: once it expires, the one it replaced is back
        f = (await run(add, t="lora_hold", k="lora", r="def", rule="{}", x="f (test)", by="some-lane", via="agent"))[0][0]
        await run("INSERT INTO ruling (topic, subject_kind, subject_ref, rule, text, decided_by, via, supersedes, valid_until) "
                  "VALUES ('lora_hold', 'lora', 'def', '{}', 'defer (test)', 'some-lane', 'agent', :s, now() - interval '1 hour')", s=f)
        assert f in await current()
        # an expired ruling leaves the view
        await run("INSERT INTO ruling (topic, subject_kind, rule, text, decided_by, via, valid_until) "
                  "VALUES ('lora_hold', 'global', '{}', 'old (test)', 'l', 'agent', now() - interval '1 day')")
        assert await current() == [a, b, c, f]
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))

