"""The library backup dumps as the runtime role, and pg_dump reads every sequence's value: after every migration the role
reads each sequence, including one the governed owner creates later (12-06: two owner sequences without a grant
stopped every backup at the dump; 0257)."""
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from full_schema import BIN, cluster, load

UNREADABLE = ("SELECT n.nspname||'.'||c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
              "WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast') AND c.relkind = 'S' "
              "AND CASE WHEN c.relkind = 'S' THEN NOT has_sequence_privilege('kura', c.oid, 'SELECT') ELSE false END ORDER BY 1")


def _psql(url: str, sql: str) -> list[str]:
    u = urlsplit(url); q = parse_qs(u.query)
    out = subprocess.run([str(BIN / "psql"), "-h", q["host"][0], "-p", q["port"][0], "-U", "postgres",
                          "-d", u.path.lstrip("/"), "-v", "ON_ERROR_STOP=1", "-Atc", sql],
                         capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line]


@pytest.fixture(scope="module")
def head():
    with cluster() as (home, port):
        yield load(home, port, head=True)


def test_the_runtime_role_reads_every_sequence_at_head(head):
    assert _psql(head, UNREADABLE) == []


def test_a_sequence_the_owner_creates_later_is_readable(head):
    _psql(head, "SET ROLE kura_reconciler; CREATE SEQUENCE public.later_owner_seq; RESET ROLE")
    assert _psql(head, UNREADABLE) == []


def test_a_later_privilege_on_the_default_does_not_make_0257_ask_again(head):
    """Review 12-06: with USAGE added to the default ('kura=rU/'), 0257 still sees nothing to grant, so a plain startup
    never asks for the owner."""
    import importlib.util
    from full_schema import ROOT
    spec = importlib.util.spec_from_file_location("m0257", next((ROOT / "api/alembic/versions").glob("0257_*.py")))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    _psql(head, "SET ROLE kura_reconciler; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO kura; RESET ROLE")
    assert _psql(head, m.NEEDED_SQL) == ["f"]
