"""api/build_info.py reads display values only (the lead 12-06 17:11: a new worker read CHANGELOG.md half-written by a
checkout, a UTF-8 sequence cut in half, and died in its import — the reload failed). It reads VERSION and the
CHANGELOG from the commit, not the working tree, and a value it cannot read is unknown, never an exception."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "api" / "build_info.py"


def _load(root: Path):
    (root / "api").mkdir(parents=True, exist_ok=True)
    shutil.copy(SRC, root / "api" / "build_info.py")
    spec = importlib.util.spec_from_file_location(f"build_info_{root.name}", root / "api" / "build_info.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _repo(root: Path) -> None:
    run = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    (root / "VERSION").write_text("1.2.3\n")
    (root / "CHANGELOG.md").write_text("## 1.2.3 — 2026-12-06\nfix: x\n")
    run("add", "VERSION", "CHANGELOG.md")
    run("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "x")


def test_a_half_written_changelog_in_the_working_tree_is_not_read(tmp_path):
    _repo(tmp_path)
    (tmp_path / "CHANGELOG.md").write_bytes("## 1.2.4 — 2026-12-07\n名".encode()[:-1])    # cut mid-character
    (tmp_path / "VERSION").write_text("")                                                 # truncated mid-write
    m = _load(tmp_path)
    assert (m.VERSION, m.RELEASE_DATE) == ("1.2.3", "2026-12-06")


def test_without_git_a_broken_changelog_is_unknown_and_the_import_passes(tmp_path):
    (tmp_path / "VERSION").write_text("1.2.3\n")
    (tmp_path / "CHANGELOG.md").write_bytes(b"\xff\xfe## broken \xe5\x90")
    m = _load(tmp_path)
    assert m.VERSION == "1.2.3" and m.RELEASE_DATE == "unknown"
    assert m.as_dict()["releaseDate"] == "unknown"
