"""observation (0243, #242): one table for what people, agents' eyes and judges found on a picture. The old name stays
for the person's rows; an agent never retracts a person's row; in the agent/judge views a person's row takes precedence;
the new domains carry their detail shape."""
from __future__ import annotations

import asyncio

import pytest

from full_schema import cluster, load


def test_kinds_precedence_and_retraction():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **p):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), p)
                return r.all() if r.returns_rows else []

        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                SELECT i,1,now(),'safe','image','t'||i,10,'ok','','image/png' FROM generate_series(1,2) i"""))
        rec = ("SELECT observation_record(:p, :d, NULL, CAST(:det AS jsonb), :who, :kind, now(), :r, :why, 'kura', NULL)")
        eye = (await run(rec, p=1, d="teacher_pick", det='{"family":"f","verdict":"out","why":"mosaic"}', who="primary-cc-2",
                         kind="agent_eye", r=None, why=None))[0][0]
        await run(rec, p=2, d="teacher_pick", det='{"family":"f","verdict":"in","why":"clear"}', who="primary-cc-2",
                  kind="agent_eye", r=None, why=None)
        person = (await run(rec, p=1, d="teacher_pick", det='{"family":"f","verdict":"in","why":"owner looked"}', who="desk",
                            kind="human", r=None, why=None))[0][0]
        # the agent view shows the person's row for post 1 and the agent's own for post 2
        rows = {(r[0], r[1]) for r in await run("SELECT post_id, observer_kind FROM agent_eye_observation_current")}
        assert rows == {(1, "human"), (2, "agent_eye")}
        assert [r[0] for r in await run("SELECT post_id FROM human_observation_current")] == [1]
        # an agent cannot retract the person's row; the person can retract their own
        with pytest.raises(Exception, match="can only be retracted"):
            await run(rec, p=1, d="teacher_pick", det='{}', who="primary-cc-2", kind="agent_eye", r=person, why="disagree (test)")
        await run(rec, p=1, d="teacher_pick", det='{}', who="primary-cc-2", kind="agent_eye", r=eye, why="mine was wrong (test)")
        # the shape of the new domains
        with pytest.raises(Exception):
            await run(rec, p=2, d="concept", det='{"family":"f"}', who="primary-cc-2", kind="agent_eye", r=None, why=None)
        with pytest.raises(Exception):
            await run(rec, p=2, d="pose", det='{}', who="x", kind="robot", r=None, why=None)
        # the old writer still writes a person's row
        await run("SELECT human_observation_record(2, 'pose', 'person_1', CAST(:d AS jsonb), 'desk', now(), NULL, NULL, 'kura', NULL)",
                  d='{"pose_slug": "lying"}')
        assert (await run("SELECT observer_kind FROM observation WHERE domain='pose'"))[0][0] == "human"
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
