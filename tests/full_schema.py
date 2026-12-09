"""A disposable PostgreSQL 18 cluster holding the schema baseline, loaded the way
ops/install/database.py create loads it (roles, extensions, the newest baseline).

Never the application database: the cluster lives in a temporary directory, on a
private socket, and is removed afterwards.
"""
from __future__ import annotations

import contextlib
import shutil
import socket
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

BIN = Path("/usr/lib/postgresql/18/bin")
ROOT = Path(__file__).resolve().parents[1]


@contextlib.contextmanager
def cluster():
    if not (BIN / "initdb").exists():
        pytest.fail("PG18 required: a full-schema test may not silently skip")
    home = Path(tempfile.mkdtemp(prefix="kura-schema-pg-"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    subprocess.run([str(BIN / "initdb"), "-D", str(home / "db"), "-A", "trust", "--no-locale",
                    "--encoding=UTF8", "-U", "postgres"], check=True, capture_output=True)
    subprocess.run([str(BIN / "pg_ctl"), "-D", str(home / "db"), "-l", str(home / "server.log"),
                    "-o", f"-k {home} -p {port} -c listen_addresses= -c fsync=off", "-w", "start"],
                   check=True, capture_output=True)
    try:
        yield home, port
    finally:
        subprocess.run([str(BIN / "pg_ctl"), "-D", str(home / "db"), "-m", "immediate", "-w", "stop"],
                       check=True, capture_output=True)
        shutil.rmtree(home)


def load(home: Path, port: int, baseline: Path | None = None, *, head: bool = False) -> str:
    """A new database with `baseline` (default: the newest) loaded; its asyncpg URL. head=True also migrates it to
    the current head — what a fresh install does (baseline, then every migration). kuralead 2026-12-04: a test of
    today's code paths looks at today's schema; against the bare 0186 baseline the ORM fails on every column added
    since (pool.hidden...). Tests that apply chosen migrations themselves keep the bare baseline (the default)."""
    baseline = baseline or sorted((ROOT / "api/alembic/baseline").glob("*.sql"))[-1]
    name = "k_" + uuid.uuid4().hex[:12]
    psql = [str(BIN / "psql"), "-h", str(home), "-p", str(port), "-U", "postgres", "-q", "-v", "ON_ERROR_STOP=1"]
    roles = "".join(f"DO $$BEGIN CREATE ROLE {r} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END$$;"
                    for r in ("kura", "kura_reconciler", "kura_audit"))
    subprocess.run([*psql, "-d", "postgres", "-c", roles, "-c", f'CREATE DATABASE "{name}"'],
                   check=True, capture_output=True)
    subprocess.run([*psql, "-d", name, "-c", "CREATE EXTENSION vector; CREATE EXTENSION pg_trgm; "
                    "CREATE EXTENSION fuzzystrmatch;", "-f", str(baseline)], check=True, capture_output=True)
    url = f"postgresql+asyncpg://postgres@/{name}?host={home}&port={port}"
    if head:
        import os
        import sys
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True, timeout=600)
        if run.returncode:
            raise RuntimeError("alembic upgrade head failed on the test database:\n" + (run.stdout + run.stderr)[-4000:])
    return url


def migrate(url: str, revision: str) -> None:
    """Apply a migration newer than the baseline by its ``UPGRADE`` statements (the baseline is
    regenerated rarely and never has to equal head; a test that needs a later shape says so)."""
    import importlib.util
    from urllib.parse import parse_qs, urlsplit
    path = next((ROOT / "api/alembic/versions").glob(f"{revision}_*.py"))
    spec = importlib.util.spec_from_file_location(f"m{revision}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    u = urlsplit(url); q = parse_qs(u.query)
    base = [str(BIN / "psql"), "-h", q["host"][0], "-p", q["port"][0], "-U", "postgres", "-d", u.path.lstrip("/")]
    at = subprocess.run([*base, "-Atc", "SELECT version_num FROM kura_alembic_version"],
                        capture_output=True, text=True).stdout.strip()
    if at and at >= revision:
        return            # load() already migrated to head: this revision is in place
    psql = [*base, "-q", "-v", "ON_ERROR_STOP=1", "-1"]
    for statement in module.UPGRADE:
        psql += ["-c", statement]
    subprocess.run(psql, check=True, capture_output=True)
