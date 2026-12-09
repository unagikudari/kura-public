"""A tag a person removed stays removed: no post carries a tag it has an absent pin for (kuralead 12-05, after counting
the tagger's re-adds — 3 in all of history, the one real one from a removal made before absent pins existed, fixed by
a back-filled pin). Measured on the canonical database; where it cannot be reached the test skips (not measured is
not a pass). The connection goes through libpq's environment, never a command line (kura#43 item 3)."""
from __future__ import annotations

import os
import subprocess
import urllib.parse
from pathlib import Path

import pytest
from conftest import REAL_HOME  # the real home, read only (tests run in their own HOME)

ENV_FILE = REAL_HOME / "kura" / "api" / "env"


def _pg_env() -> dict | None:
    if not ENV_FILE.exists():
        return None
    url = next((l.split("=", 1)[1].strip().strip('"').strip("'") for l in ENV_FILE.read_text().splitlines()
                if l.startswith("DATABASE_URL=")), None)
    if not url:
        return None
    u = urllib.parse.urlsplit(url.replace("+asyncpg", ""))
    env = dict(os.environ, PGHOST=u.hostname or "", PGPORT=str(u.port or 5432), PGUSER=urllib.parse.unquote(u.username or ""),
               PGDATABASE=u.path.lstrip("/"), PGCONNECT_TIMEOUT="10", PGOPTIONS="-c default_transaction_read_only=on")
    if u.password:
        env["PGPASSWORD"] = urllib.parse.unquote(u.password)
    return env


def _query(sql: str) -> str | None:
    env = _pg_env()
    if env is None:
        return None
    proc = subprocess.run(["psql", "-XtAc", sql], capture_output=True, text=True, env=env, timeout=60)
    return proc.stdout.strip() if proc.returncode == 0 else None


@pytest.mark.skipif(_query("SELECT 1") != "1", reason="the canonical database cannot be reached — not measured, so not a pass")
def test_no_post_carries_a_tag_the_person_said_no_to():
    got = _query("SELECT count(*) FROM post_tag_pin x JOIN post_tag pt ON pt.post_id = x.post_id AND pt.tag_id = x.tag_id "
                 "WHERE x.state = 'absent'")
    assert got == "0", f"{got} posts carry a tag with an absent pin — the tagger (or a script) overrode a person's removal"
