"""#436 (the lead 12-07): a test never reaches the production database — the merge suite ran a 4.9 s live count 906
times a day. conftest refuses production's address (Python sockets and libpq); only @pytest.mark.live_db passes, and
those run daily from scripts/live_db_checks.py."""
import json
import socket
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import watch_probe as wp  # noqa: E402


def test_a_socket_to_production_is_refused():
    for family, address in ((socket.AF_INET, ("127.0.0.1", 5432)), (socket.AF_UNIX, "/var/run/postgresql/.s.PGSQL.5432")):
        with socket.socket(family) as s:
            with pytest.raises(ConnectionRefusedError, match="#436"):
                s.connect(address)


def test_libpq_to_production_is_refused_and_a_test_cluster_is_not():
    psycopg2 = pytest.importorskip("psycopg2")
    for kw in ({"host": "127.0.0.1", "dbname": "kura", "user": "kura"}, {"dbname": "kura"}):
        with pytest.raises(ConnectionRefusedError, match="#436"):
            psycopg2.connect(**kw, connect_timeout=1)
    with pytest.raises(ConnectionRefusedError, match="#436"):
        psycopg2.connect("postgresql://kura@127.0.0.1:5432/kura")
    with pytest.raises(psycopg2.OperationalError):          # another port: reaches libpq (nothing listens there)
        psycopg2.connect(host="127.0.0.1", port=1, dbname="x", connect_timeout=1)


def test_the_live_db_tests_are_the_marked_ones():
    import subprocess
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "--collect-only", "-m", "live_db", "-p", "no:cacheprovider",
                        "tests/test_fast_total_matches_slow_total.py", "tests/test_quarantine_sot_sync.py"],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    ids = [line for line in r.stdout.splitlines() if "::" in line]
    assert len(ids) == 4 and all("test_where_clause" not in i and "advertisement" not in i for i in ids), r.stdout


def test_the_daily_run_is_red_on_a_failure_or_when_it_did_not_run(tmp_path):
    st = tmp_path / "s.json"
    assert wp.live_db_failures("daily", state=st) == 1                                   # never ran
    st.write_text(json.dumps({"failed": 0, "at_epoch": time.time()}))
    assert wp.live_db_failures("daily", state=st) == 0
    st.write_text(json.dumps({"failed": 2, "at_epoch": time.time()}))
    assert wp.live_db_failures("daily", state=st) == 2
    st.write_text(json.dumps({"failed": 0, "at_epoch": time.time() - 40 * 3600}))
    assert wp.live_db_failures("daily", state=st) == 1                                   # stale


def test_the_counts_come_from_the_junit_report(tmp_path):
    import live_db_checks as ldc
    j = tmp_path / "j.xml"
    j.write_text('<testsuites><testsuite><testcase classname="tests.test_a" name="t1"/>'
                 '<testcase classname="tests.test_a" name="t2"><failure/></testcase>'
                 '<testcase classname="tests.test_b" name="t3"><skipped/></testcase></testsuite></testsuites>')
    assert ldc.counts(j) == {"passed": 1, "failed": 1, "skipped": 1, "failed_ids": ["tests/test_a.py::t2"]}


def test_the_daily_run_takes_the_files_that_mark_live_db():
    import live_db_checks as ldc
    files = ldc.live_files()
    assert "tests/test_fast_total_matches_slow_total.py" in files and "tests/test_quarantine_sot_sync.py" in files
    assert "tests/test_tests_never_reach_production.py" not in files


def test_slot_mode_refuses_production_even_for_a_marked_test(monkeypatch):
    # Slot mode (tests/isolated_dsn.py) inverts the entrance: a live_db marker
    # (and record mode) must not let a slot run reach production, so a
    # mis-pointed slot DSN fails closed instead of touching the live DB.
    import conftest

    class FakeItem:
        def get_closest_marker(self, _name):
            return object()

    monkeypatch.setitem(conftest._current, "item", FakeItem())
    # Start from the no-slot entrance explicitly: when this suite itself runs
    # under scripts/test_slot.sh, KURA_TEST_SLOT=1 is already in the env and
    # the first assert below would see slot mode instead of the marked one.
    monkeypatch.delenv("KURA_TEST_SLOT", raising=False)
    assert conftest._allowed(("127.0.0.1", 5432)) is True            # the marked entrance, no slot
    monkeypatch.setenv("KURA_TEST_SLOT", "1")
    assert conftest._allowed(("127.0.0.1", 5432)) is False           # slot mode: never production
    monkeypatch.setenv("KURA_TEST_PRODUCTION_DB", "record")          # record mode must not override slot
    assert conftest._allowed(("::1", 5432)) is False
    assert conftest._allowed(("/tmp/kura-schema-pg-x/.s.PGSQL.65439")) is True   # slot addresses still pass
