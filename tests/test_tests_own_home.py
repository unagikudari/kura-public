"""tests/conftest.py: a test runs in its own HOME and cannot write the real state (the lead 12-06, after a test wrote the
tagger's gt-sync-status.json in production)."""
import os
import tempfile
from pathlib import Path

import pytest

import conftest as C


def test_home_and_the_state_places_point_away_from_the_real_home():
    # #382: red only beside other workers, once — every assertion says what it saw, so the next red names the leak
    assert Path.home() != C.REAL_HOME and str(Path.home()).startswith(str(C._FAKE_HOME)), \
        f"HOME={Path.home()} fake={C._FAKE_HOME} real={C.REAL_HOME}"
    for var in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        v = os.environ[var]   # the fake home, or a test's own tmp (which may itself sit under ~/.cache: scripts/test_env.sh)
        assert v.startswith((str(C._FAKE_HOME), tempfile.gettempdir())) or not v.startswith(str(C.REAL_HOME) + "/."), \
            f"{var}={v} fake={C._FAKE_HOME} tmp={tempfile.gettempdir()}"
    leaked = {k: v for k, v in os.environ.items() if k.startswith("KURA_") and v.startswith(str(C.REAL_HOME / ".local/state"))}
    assert not leaked, leaked


def test_a_write_to_the_real_state_is_refused_and_recorded():
    # a folder that does not exist: if the guard failed, nothing would be written (FileNotFoundError instead)
    probe = C.REAL_HOME / ".local/state" / "kura-test-guard-probe-never-made" / "x.json"
    before = len(C.WROTE_REAL_STATE)
    with pytest.raises(PermissionError, match="real state"):
        open(probe, "w")
    with pytest.raises(PermissionError):
        os.open(probe, os.O_WRONLY | os.O_CREAT)
    with pytest.raises(PermissionError):
        os.replace(C._FAKE_HOME / "nothing", probe)
    assert len(C.WROTE_REAL_STATE) == before + 3
    del C.WROTE_REAL_STATE[before:]          # this test made them on purpose


def test_reading_the_real_home_and_writing_the_fake_one_are_allowed(tmp_path):
    assert C._guarded(C.REAL_HOME / ".local/state" / "x") is not None
    assert C._guarded(tmp_path / "x") is None
    (Path.home() / ".local/state" / "kura-x").mkdir(parents=True, exist_ok=True)
    (Path.home() / ".local/state" / "kura-x" / "s.json").write_text("{}")
    if (C.REAL_HOME / ".gitconfig").exists():
        assert (C.REAL_HOME / ".gitconfig").read_text() is not None
