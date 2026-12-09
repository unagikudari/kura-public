"""ops/install/database.py runs alembic: under a python without it (12-06: /usr/bin/python3, the owner's upgrade
failed twice) it re-runs itself under kura-api's python, or stops naming the command."""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_s = importlib.util.spec_from_file_location("install_database", REPO / "ops/install/database.py")
db = importlib.util.module_from_spec(_s); _s.loader.exec_module(db)


def test_the_runtime_comes_from_the_units_exec_start(tmp_path):
    py = tmp_path / "runtimes/1.247.0/bin/python"; py.parent.mkdir(parents=True); py.write_text("")
    show = f"{{ path=/usr/bin/true ; argv[]=x }}\n{{ path={py} ; argv[]={py} -m uvicorn api.main:app }}"
    assert db.runtime_python(show) == str(py)
    uv = tmp_path / "venv/bin/uvicorn"; uv.parent.mkdir(parents=True); uv.write_text(""); (uv.parent / "python").write_text("")
    assert db.runtime_python(f"{{ path={uv} ; argv[]={uv} api.main:app }}") == str(uv.parent / "python")


def test_without_alembic_it_reexecs_under_the_runtime(monkeypatch):
    monkeypatch.delenv("KURA_DATABASE_REEXEC", raising=False)
    seen = []
    db.ensure_alembic(["upgrade"], can_import=False, find=lambda: "/opt/kura/bin/python",
                      execv=lambda exe, args: seen.append((exe, args)))
    assert seen and seen[0][0] == "/opt/kura/bin/python" and seen[0][1][-1] == "upgrade"


def test_without_alembic_and_without_a_runtime_it_stops_naming_the_command(monkeypatch):
    monkeypatch.delenv("KURA_DATABASE_REEXEC", raising=False)
    with pytest.raises(SystemExit, match="Run it with kura-api's python: <kura-api runtime>/bin/python ops/install/database.py upgrade"):
        db.ensure_alembic(["upgrade"], can_import=False, find=lambda: None, execv=lambda *a: None)


def test_a_reexec_that_still_lacks_alembic_stops_instead_of_looping(monkeypatch):
    monkeypatch.setenv("KURA_DATABASE_REEXEC", "1")
    with pytest.raises(SystemExit, match="/opt/kura/bin/python ops/install/database.py upgrade"):
        db.ensure_alembic(["upgrade"], can_import=False, find=lambda: "/opt/kura/bin/python", execv=lambda *a: None)


def test_with_alembic_nothing_happens():
    db.ensure_alembic(["upgrade"], can_import=True, find=lambda: pytest.fail("looked for a runtime"), execv=None)
