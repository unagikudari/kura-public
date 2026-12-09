"""#528 (the lead 12-07): the hourly sweep stops orphaned test clusters and removes old, unheld test trees under the
known prefixes — never a tree a live cluster or process uses, never a young one, never pytest-of-<user> itself."""
import importlib.util
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("kura_tmp_sweep", ROOT / "scripts/kura_tmp_sweep.py")
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)

NOW = time.time()


def tree(base, name, hours_old):
    p = base / name
    (p / "db").mkdir(parents=True)
    (p / "db" / "f").write_text("x")
    for q in (p / "db" / "f", p / "db", p):
        os.utime(q, (NOW - hours_old * 3600, NOW - hours_old * 3600))
    return p


def test_orphans_are_stopped_and_old_unheld_trees_removed(tmp_path):
    orphan = tree(tmp_path, "kura-schema-pg-a", 30)
    running = tree(tmp_path, "kura-schema-pg-b", 30)
    young = tree(tmp_path, "merge-test-gate-c", 1)
    busy = tree(tmp_path, "kura150-d", 30)
    found = [{"pid": 10, "ppid": 1, "hours": 15, "dir": str(orphan / "db")},      # its test run is gone
             {"pid": 11, "ppid": 99, "hours": 15, "dir": str(running / "db")}]    # its test is still running
    stopped = []
    out = sw.sweep(24, 6, False, roots=[orphan, running, young, busy], found=found,
                   is_held=lambda p: p == busy, stopper=lambda c: stopped.append(c["pid"]) or True, now=NOW)
    assert stopped == [10]
    assert not orphan.exists() and [r["path"] for r in out["removed"]] == [str(orphan)]
    assert running.exists() and young.exists() and busy.exists()
    assert {"path": str(running), "why": "a cluster runs in it"} in out["left"]
    assert {"path": str(busy), "why": "open in a process"} in out["left"]


def test_a_dry_run_changes_nothing(tmp_path):
    old = tree(tmp_path, "kura-auth-pg-x", 30)
    found = [{"pid": 10, "ppid": 1, "hours": 15, "dir": str(old / "db")}]
    out = sw.sweep(24, 6, True, roots=[old], found=found, is_held=lambda p: False,
                   stopper=lambda c: (_ for _ in ()).throw(AssertionError("stopped in a dry run")), now=NOW)
    assert old.exists() and out["removed"] and out["stopped"]


def test_only_known_prefixes_and_never_pytest_of_itself(tmp_path, monkeypatch):
    import getpass
    for name in ("merge-test-gate-1", "kura148-x", "kura-schema-pg-y", "kura-auth-pg-z", "claude-1000", "other",
                 f"pytest-of-{getpass.getuser()}/pytest-7", f"pytest-of-{getpass.getuser()}/pytest-current"):
        (tmp_path / name).mkdir(parents=True)
    v = tmp_path / "var"
    for name in ("kura-mtg-abc", "kt-def", "kura-1000", "other"):
        (v / name).mkdir(parents=True)
    monkeypatch.setenv("KURA_TMP", str(tmp_path / "kt"))
    got = {str(p.relative_to(tmp_path)) for p in sw.test_roots(tmp_path, v)}
    assert got == {"merge-test-gate-1", "kura148-x", "kura-schema-pg-y", "kura-auth-pg-z",
                   f"pytest-of-{getpass.getuser()}/pytest-7", "var/kura-mtg-abc", "var/kt-def"}


def test_the_watch_reads_tmpfs_use_by_name_only():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import watch_probe as wp
    assert 0 <= wp.tmpfs_used_pct("tmp") <= 100
    assert wp.main(["tmpfs_used_pct", "--which", "/etc"]) == 2


def test_a_tree_removed_by_its_own_run_meanwhile_is_skipped(tmp_path):
    gone = tmp_path / "kura-schema-pg-gone"
    report = sw.sweep(24, 6, False, roots=[gone], found=[], is_held=lambda p: False, now=time.time() + 90000)
    assert report["removed"] == [] and report["left"] == []
