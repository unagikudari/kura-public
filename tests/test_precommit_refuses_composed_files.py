"""kura-ops #232: a file extension_sync placed from a pin is refused at the commit (it went onto a branch twice)."""
import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "scripts/hooks/pre-commit"


def load():
    loader = importlib.machinery.SourceFileLoader("kura_pre_commit", str(HOOK))
    spec = importlib.util.spec_from_loader("kura_pre_commit", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".kura-extensions.json").write_text(json.dumps(
        {"schema": 1, "extensions": [{"commit": "c" * 40, "files": {"api/routers/ext.py": "x"}}]}))
    (tmp_path / "api/routers").mkdir(parents=True)
    (tmp_path / "api/routers/ext.py").write_text("composed\n")
    (tmp_path / "core.py").write_text("mine\n")
    return tmp_path


def test_a_composed_file_is_refused_and_a_core_file_passes(tmp_path, monkeypatch, capsys):
    hook = load()
    monkeypatch.chdir(repo(tmp_path))
    subprocess.run(["git", "add", "core.py"], check=True)
    assert hook.composed_extension_files() == 0
    subprocess.run(["git", "add", "-f", "api/routers/ext.py"], check=True)
    assert hook.composed_extension_files() == 1
    assert "api/routers/ext.py" in capsys.readouterr().err


def test_without_a_manifest_nothing_is_refused(tmp_path, monkeypatch):
    hook = load()
    monkeypatch.chdir(repo(tmp_path))
    (tmp_path / ".kura-extensions.json").unlink()
    subprocess.run(["git", "add", "-f", "api/routers/ext.py"], check=True)
    assert hook.composed_extension_files() == 0
