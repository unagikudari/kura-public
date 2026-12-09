"""0267 (#295 step 4): the learning execution records what only its job directory knew (dispatched / launch / oom /
progress as observations, interrupted as a settlement), and the governed candidate functions leave the per-candidate
events to the row trigger, handing it their reason. Applied as the owner, as ops/install/database.py upgrade does."""
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_tagger_learn_live import pg, world, _queue, _psql, TAG  # noqa: F401,E402
from full_schema import ROOT, cluster, load  # noqa: E402
from sqlalchemy import text  # noqa: E402
from tagger import learning_execution as execution  # noqa: E402
from api.tagger_core.transitions import acquire_lease, release_lease  # noqa: E402


def _m0267():
    spec = importlib.util.spec_from_file_location("m0267", ROOT / "api/alembic/versions/0267_owner_learning_observations.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_observations_keep_the_state_and_interrupted_settles(world):
    m = _m0267()
    for statement in m.LEARNING:
        _psql(world.url, "SET ROLE kura_reconciler", statement)

    async def scenario():
        ev = await _queue(world.sessions)
        async with world.sessions() as db:
            lease = await acquire_lease(db, "lifecycle:" + TAG, lease_seconds=60)
            with pytest.raises(Exception, match="learning_not_started"):
                await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=None, action="dispatched",
                                     payload={"worker": "w1"})
            await db.rollback()
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=None, action="start")
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="dispatched",
                                     payload={"worker": "w1", "unit": "u", "job_sha": "ab"})
            assert r["state"] == "measuring" and r["reason"] == "dispatched" and r["failure_count"] == 0
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="progress",
                                     payload={"phase": "measuring"})
            assert r["state"] == "measuring"
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="interrupted",
                                     payload={"stage": "features", "features_done": 10, "features_total": 40})
            assert r["state"] == "settled" and r["reason"] == "interrupted"
            rows = (await db.execute(text("SELECT reason, detail FROM tagger_learning_execution_event "
                                          "WHERE event_id = :e ORDER BY revision"), {"e": ev})).all()
            assert [x[0] for x in rows] == ["started", "dispatched", "progress", "interrupted"]
            detail = rows[3][1] if isinstance(rows[3][1], dict) else json.loads(rows[3][1])
            assert detail["features_done"] == 10 and rows[0][1] is None
            await release_lease(db, lease)
    asyncio.run(scenario())


def test_candidate_functions_hand_their_reason_to_the_per_candidate_event():
    import sqlalchemy as sa
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        eng = sa.create_engine(url.replace("+asyncpg", "+psycopg2"))
        with eng.begin() as c:
            assert c.execute(sa.text(_m0267().NEEDED_SQL)).scalar() is False      # nothing left for the owner
            general = c.execute(sa.text("SELECT id FROM tag_category WHERE name = 'general'")).scalar()
            c.execute(sa.text(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,{general},now(),1)"))
            c.execute(sa.text("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'t_a',0)"))
            c.execute(sa.text("INSERT INTO tagger_allowed_executor (db_role, scope) VALUES "
                              "(session_user, 'registration'), (session_user, 'reconciler-control') ON CONFLICT DO NOTHING"))
        with eng.begin() as c:
            c.execute(sa.text('SET LOCAL ROLE "kura_reconciler"'))
            c.execute(sa.text("INSERT INTO tagger_head_candidate (tag, tag_id, reason, added_by) VALUES ('t_a', 901, 'r', 'x')"))
        with eng.begin() as c:
            c.execute(sa.text("SELECT tagger_governed_hold_head_candidate('t_a', 'insufficient_gt', '{}'::jsonb)"))
            c.execute(sa.text("SELECT tagger_governed_release_head_candidate('t_a', 'GT grew')"))
            c.execute(sa.text("SELECT tagger_governed_dismiss_head_candidate('t_a', 'not a concept')"))
        with eng.begin() as c:
            rows = c.execute(sa.text("SELECT kind, detail, candidate_id IS NOT NULL FROM tagger_candidate_event "
                                     "WHERE tag = 't_a' ORDER BY seq")).all()
        assert [tuple(r) for r in rows] == [("added", rows[0][1], True), ("held", "candidate -> held", True),
                                            ("released", "GT grew", True), ("dismissed", "not a concept", True)]
        eng.dispose()
