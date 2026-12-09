"""0229 (censor twins' archive) applied the way the owner's script applies it: on a database at 0228, by alembic through
asyncpg, authenticated as a superuser and running as kura (ops/install/database.py upgrade; api/alembic/env.py's
KURA_MIGRATE_SESSION_AUTHORIZATION). kuralead 2026-12-05: the first 0229 sent its CREATE TABLEs in one execute, which
asyncpg refuses ("cannot insert multiple commands into a prepared statement") — the owner's upgrade would have stopped
on primary. This catches that shape of bug in CI, and checks what 0229 leaves: the tables, post_listing.archived, the
switch row, and that kura can read the archive (the grants the governed functions rely on)."""
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import BIN, ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    return subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                          env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                          capture_output=True, text=True, timeout=600)


def _psql(home, port, db, sql, user="postgres"):
    r = subprocess.run([str(BIN / "psql"), "-h", str(home), "-p", str(port), "-U", user, "-d", db, "-X", "-q", "-At",
                        "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_0229_runs_as_kura_through_asyncpg_on_a_database_at_0228():
    with cluster() as (home, port):
        url = load(home, port)
        db = urlsplit(url).path.lstrip("/")
        first = _alembic(url, "0228")
        assert first.returncode == 0, (first.stdout + first.stderr)[-3000:]
        assert _psql(home, port, db, "SELECT version_num FROM kura_alembic_version") == "0228"
        assert _psql(home, port, db, "SELECT to_regclass('public.post_archive') IS NULL") == "t"
        run = _alembic(url, "0229")
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        assert _psql(home, port, db, "SELECT version_num FROM kura_alembic_version") == "0229"
        tables = _psql(home, port, db, "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables WHERE "
                                       "schemaname = 'public' AND tablename IN ('post_archive', 'kura_switch', "
                                       "'censor_twin_batch', 'censor_twin_verdict')")
        assert tables == "censor_twin_batch,censor_twin_verdict,kura_switch,post_archive", tables
        assert _psql(home, port, db, "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
                                     "AND table_name = 'post_listing' AND column_name = 'archived'") == "1"
        assert _psql(home, port, db, "SELECT enabled FROM public.kura_switch WHERE name = 'archive_censored_twins'") == "t"
        for role in ("kura", "kura_reconciler"):
            assert _psql(home, port, db, f"SELECT has_table_privilege('{role}', 'public.post_archive', 'SELECT')") == "t"
