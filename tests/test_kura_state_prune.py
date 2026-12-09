"""scripts/node/kura_state_prune.py — owner 2026-12-05 (#42): dated run directories older than 30 days go, listed first."""
from __future__ import annotations

import importlib.util
import os
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("kura_state_prune", REPO / "scripts/node/kura_state_prune.py")
prune_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune_mod)

NOW = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
OLD = NOW - 40 * 86400


def _dir(root: Path, name: str, mtime: float, content: str = "x") -> Path:
    d = root / name
    d.mkdir()
    f = d / "run.py"
    f.write_text(content)
    os.utime(f, (mtime, mtime))
    os.utime(d, (mtime, mtime))
    return d


def test_only_old_dated_directories_go_and_are_listed_first(tmp_path, monkeypatch):
    monkeypatch.setattr(prune_mod, "_in_use", lambda: [])
    root, log, units = tmp_path / "kura", tmp_path / "log", tmp_path / "units"
    root.mkdir()
    units.mkdir()
    old = _dir(root, "smegma-backbone-20261101", OLD)
    recent_name = _dir(root, "horse-20261201", OLD)                  # name says recent: kept
    touched = _dir(root, "candidate-20261101", OLD)
    os.utime(touched / "run.py", (NOW, NOW))                         # written lately: kept
    undated = _dir(root, "owner-rulings", OLD)                       # no date: kept
    named = _dir(root, "unit-uses-20261101", OLD)
    (units / "x.service").write_text(f"ExecStart=/usr/bin/python3 {named}/run.py\n")
    (root / "old-file-20261101.sh").write_text("echo")              # a file, not a directory: kept
    assert prune_mod.prune(root, log, 30, dry_run=True, units_dir=units, now=NOW) == 0
    assert old.exists()                                              # dry run deletes nothing
    assert prune_mod.prune(root, log, 30, dry_run=False, units_dir=units, now=NOW) == 0
    assert not old.exists()
    for kept in (recent_name, touched, undated, named, root / "old-file-20261101.sh"):
        assert kept.exists(), kept
    rows = (log / "20261220.tsv").read_text().splitlines()
    assert len(rows) == 1 and rows[0].split("\t")[1] == str(old)


def test_a_directory_a_process_holds_is_kept(tmp_path, monkeypatch):
    root = tmp_path / "kura"
    root.mkdir()
    held = _dir(root, "reader-20261101", OLD)
    monkeypatch.setattr(prune_mod, "_in_use", lambda: [str(held / "run.py")])
    assert prune_mod.prune(root, tmp_path / "log", 30, dry_run=False, units_dir=tmp_path / "none", now=NOW) == 0
    assert held.exists()


def test_symlinks_are_never_followed(tmp_path, monkeypatch):
    monkeypatch.setattr(prune_mod, "_in_use", lambda: [])
    root, elsewhere = tmp_path / "kura", tmp_path / "elsewhere"
    root.mkdir()
    target = _dir(tmp_path, "elsewhere-20261101", OLD)
    (root / "link-20261101").symlink_to(target)
    assert prune_mod.prune(root, tmp_path / "log", 30, dry_run=False, units_dir=tmp_path / "none", now=NOW) == 0
    assert target.exists() and (root / "link-20261101").is_symlink()


def test_short_retention_is_refused():
    try:
        prune_mod.main(["--days", "3", "--dry-run"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("--days 3 was accepted")
