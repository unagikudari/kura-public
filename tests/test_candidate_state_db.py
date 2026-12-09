"""0266 (#295 step 3): the reconciler's per-tag decisions as tagger_candidate_state — one statement per tick, read back as
the dashboard's document; last_checked_at moves every tick, an event is appended only when a decision changes."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def test_a_tick_is_written_read_and_only_changes_are_events():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    sys.path.insert(0, str(ROOT))
    from api.services import tagger_progress as tp

    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]

        async def scenario():
            engine = create_async_engine(url)
            async with AsyncSession(engine) as db:
                assert (await tp.read_state(db))["observation_state"] == "missing"
                tick1 = {"t_a": {"disposition": "hold", "reason": "insufficient_labels", "gt_pos": 3},
                         "t_b": {"disposition": "dispatch", "reason": None, "gt_pos": 40}}
                await tp.write_state(db, tick1, min_gt_positive=20, min_gt_negative=50, min_gt_labels=10)
                await db.commit()
                got = await tp.read_state(db)
                assert got["observation_state"] == "current" and got["tags"] == tick1 and got["min_gt_negative"] == 50
                first = (await db.execute(text("SELECT last_checked_at FROM tagger_candidate_state WHERE tag='t_a'"))).scalar()
                await asyncio.sleep(0.01)
                tick2 = {"t_a": {"disposition": "hold", "reason": "insufficient_labels", "gt_pos": 5},   # same decision
                         "t_b": {"disposition": "held", "reason": "no_growth", "gt_pos": 40}}           # a new decision
                await tp.write_state(db, tick2, min_gt_positive=20, min_gt_negative=50, min_gt_labels=10)
                await db.commit()
                assert (await tp.read_state(db))["tags"] == tick2
                events = (await db.execute(text("SELECT tag, disposition FROM tagger_candidate_state_event ORDER BY id"))).all()
                assert [tuple(e) for e in events] == [("t_a", "hold"), ("t_b", "dispatch"), ("t_b", "held")]
                second = (await db.execute(text("SELECT last_checked_at FROM tagger_candidate_state WHERE tag='t_a'"))).scalar()
                assert second > first
            await engine.dispose()
        asyncio.run(scenario())
