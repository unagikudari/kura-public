"""0265 (#295 step 2): tagger_hold_rule holds every hold class with who releases it and its terms; a candidate's class
must be one of its rows (the CHECK list on the candidate, kept equal to the table until the reference replaces it); the reconciler reads the releasable classes from it."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def test_the_table_is_the_policy_and_guards_the_class():
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    sys.path.insert(0, str(ROOT))
    from api.tagger_core.transitions import DB_HOLD_REASON_CLASSES, RELEASE_TERMS, gt_releasable

    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        eng = sa.create_engine(url.replace("+asyncpg", "+psycopg2"))
        with eng.begin() as c:
            rows = {r[0]: (r[1], tuple(r[2])) for r in c.execute(sa.text(
                "SELECT reason_class, released_by, release_terms FROM tagger_hold_rule"))}
        assert set(rows) == set(DB_HOLD_REASON_CLASSES)
        assert {k for k, (by, _) in rows.items() if by == "gt_growth"} == {"insufficient_gt", "prevalence_ceiling"}
        assert all(terms == RELEASE_TERMS for by, terms in rows.values() if by == "gt_growth")

        async def read():
            engine = create_async_engine(url)
            async with AsyncSession(engine) as db:
                out = await gt_releasable(db)
            await engine.dispose()
            return out
        assert asyncio.run(read()) == {"insufficient_gt": frozenset(RELEASE_TERMS),
                                       "prevalence_ceiling": frozenset(RELEASE_TERMS)}

        general = eng.connect().execute(sa.text("SELECT id FROM tag_category WHERE name = 'general'")).scalar()
        with eng.begin() as c:
            c.execute(sa.text(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,{general},now(),1)"))
            c.execute(sa.text("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'t_a',0)"))
        with pytest.raises(sa.exc.IntegrityError):
            with eng.begin() as c:
                c.execute(sa.text('SET LOCAL ROLE "kura_reconciler"'))
                c.execute(sa.text("INSERT INTO tagger_head_candidate (tag, tag_id, reason, status, added_by, "
                                  "hold_reason_class) VALUES ('t_a', 901, 'r', 'held', 'x', 'made_up_class')"))
        with eng.begin() as c:
            c.execute(sa.text('SET LOCAL ROLE "kura_reconciler"'))
            c.execute(sa.text("INSERT INTO tagger_head_candidate (tag, tag_id, reason, status, added_by, "
                              "hold_reason_class) VALUES ('t_a', 901, 'r', 'held', 'x', 'insufficient_gt')"))
        eng.dispose()
