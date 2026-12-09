"""0261 (#292): a learning-excluded pool carries a reason (not_useful / quality / ai_generated / other + text) and who
decided; the known reasons are filled (5363 quality, 10532 ai_generated, the rest not_useful), the rules are CHECKs,
every existing pool has one history row, and the API's list equals the migration's."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_the_api_list_equals_the_migration():
    spec = importlib.util.spec_from_file_location("m0261", ROOT / "api/alembic/versions/0261_pool_exclusion_reason.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import ast
    import re
    src = (ROOT / "api/routers/pools.py").read_text()
    assert ast.literal_eval(re.search(r"^EXCLUSION_REASONS = (\(.*?\))", src, re.M).group(1)) == mod.REASONS
    assert "age" not in mod.REASONS


def test_reasons_are_filled_and_kept_by_constraints():
    import sqlalchemy as sa

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0260")
        eng = sa.create_engine(url.replace("+asyncpg", "+psycopg2"))
        with eng.begin() as c:
            c.execute(sa.text("""INSERT INTO pool (id, version, category_id, creation_time, last_edit_time)
                SELECT i, 1, (SELECT id FROM pool_category LIMIT 1), now(), now() FROM unnest(ARRAY[5363, 10532, 700, 701]) i"""))
            c.execute(sa.text("""INSERT INTO tagger_auto_exclude_pool (pool_id, excluded, updated_by) VALUES
                (5363, true, 'owner'), (10532, true, 'owner'), (700, true, 'lead'), (701, false, 'owner')"""))
        _alembic(url, "head")
        with eng.begin() as c:
            rows = {r[0]: tuple(r[1:]) for r in c.execute(sa.text(
                "SELECT pool_id, excluded, reason, decided_by FROM tagger_auto_exclude_pool"))}
            assert rows == {5363: (True, "quality", "owner"), 10532: (True, "ai_generated", "owner"),
                            700: (True, "not_useful", "lead"), 701: (False, None, "owner")}
            assert c.execute(sa.text("SELECT count(*) FROM tagger_auto_exclude_pool_event")).scalar() == 4
        for bad in ("UPDATE tagger_auto_exclude_pool SET reason = 'age' WHERE pool_id = 700",
                    "UPDATE tagger_auto_exclude_pool SET reason = 'other', reason_text = NULL WHERE pool_id = 700"):
            with pytest.raises(sa.exc.IntegrityError):
                with eng.begin() as c:
                    c.execute(sa.text(bad))
        with eng.begin() as c:   # an excluded row never loses its reason: NULL becomes the default
            c.execute(sa.text("UPDATE tagger_auto_exclude_pool SET reason = NULL WHERE pool_id = 700"))
            assert c.execute(sa.text("SELECT reason FROM tagger_auto_exclude_pool WHERE pool_id = 700")).scalar() == "not_useful"
        with eng.begin() as c:   # the old code's write (no reason) still lands, with the default
            c.execute(sa.text("UPDATE tagger_auto_exclude_pool SET excluded = true WHERE pool_id = 701"))
            assert c.execute(sa.text("SELECT reason FROM tagger_auto_exclude_pool WHERE pool_id = 701")).scalar() == "not_useful"
            c.execute(sa.text("INSERT INTO pool (id, version, category_id, creation_time, last_edit_time) "
                              "VALUES (702, 1, (SELECT id FROM pool_category LIMIT 1), now(), now())"))
            c.execute(sa.text("INSERT INTO tagger_auto_exclude_pool (pool_id, excluded) VALUES (702, true)"))
            assert c.execute(sa.text("SELECT reason FROM tagger_auto_exclude_pool WHERE pool_id = 702")).scalar() == "not_useful"
        eng.dispose()
