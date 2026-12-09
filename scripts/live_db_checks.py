#!/usr/bin/env python3
"""The tests that read the production database on purpose, once a day (#436, the lead 12-07).

    live_db_checks.py [--state FILE]

They carry @pytest.mark.live_db: the suite deselects them and tests/conftest.py refuses any other test's connection to
production (the merge suite ran a 4.9 s live count 906 times a day). Here they run on their own, as
application_name kura-live-db-checks, and the counts go to ~/.local/state/kura/live-db-checks.json for the watch
(registry/watch-checks.json, live-db-checks-failing): passed, failed, skipped, the failed test ids, when.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "live-db-checks.json"
PYTHON = os.environ.get("KURA_LIVE_DB_PYTHON") or str(Path.home() / ".local/share/kura-api/venv/bin/python")


def counts(junit: Path) -> dict:
    out = {"passed": 0, "failed": 0, "skipped": 0, "failed_ids": []}
    for case in ET.parse(junit).getroot().iter("testcase"):
        nodeid = f"{case.get('classname', '').replace('.', '/')}.py::{case.get('name')}"
        if case.find("failure") is not None or case.find("error") is not None:
            out["failed"] += 1
            out["failed_ids"].append(nodeid)
        elif case.find("skipped") is not None:
            out["skipped"] += 1
        else:
            out["passed"] += 1
    return out


def live_files(root: Path = ROOT) -> list[str]:
    """The test files that mark anything live_db (collecting all of tests/ would pull in every importorskip)."""
    return sorted(str(p.relative_to(root)) for p in (root / "tests").glob("test_*.py")
                  if "mark.live_db" in p.read_text(encoding="utf-8", errors="replace")
                  and p.name != "test_tests_never_reach_production.py")


def run(state: Path = STATE) -> dict:
    env = dict(os.environ, PGAPPNAME="kura-live-db-checks")
    with tempfile.TemporaryDirectory(prefix="kldc-", dir="/var/tmp") as tmp:
        junit = Path(tmp) / "junit.xml"
        r = subprocess.run([PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "live_db",
                            f"--basetemp={tmp}/t", f"--junitxml={junit}", *live_files()],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=1800)
        out = counts(junit) if junit.exists() else {"passed": 0, "failed": 1, "skipped": 0,
                                                    "failed_ids": [f"pytest exited {r.returncode} without a report"]}
    out["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    out["at_epoch"] = int(time.time())
    state.parent.mkdir(parents=True, exist_ok=True)
    tmpf = state.with_suffix(".tmp")
    tmpf.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    tmpf.replace(state)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", type=Path, default=STATE)
    a = ap.parse_args(argv)
    out = run(a.state)
    print(f"live-db-checks: {out['passed']} passed, {out['failed']} failed, {out['skipped']} skipped")
    return 1 if out["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
