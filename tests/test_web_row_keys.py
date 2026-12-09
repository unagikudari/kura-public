"""DataTable's duplicate-key guard (#114): web/tests/row-keys.test.mjs run under node, so it gates with the rest."""
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import REAL_HOME  # the real home, read only (tests run in their own HOME)

ROOT = Path(__file__).resolve().parents[1]


def _node():
    found = shutil.which("node")
    if found:
        return found
    cands = sorted(REAL_HOME.glob(".nvm/versions/node/v2*/bin/node"))
    return str(cands[-1]) if cands else None


def test_row_keys_unit():
    node = _node()
    if not node:
        pytest.skip("node is not installed on this host")
    r = subprocess.run([node, "--test", "tests/row-keys.test.mjs"], cwd=ROOT / "web", capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[-2000:]
