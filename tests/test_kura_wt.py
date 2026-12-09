"""#528 (the lead 12-07): a worktree records its owner's lane; removing and sweeping touch only one's own lane's trees,
never a tree with changes (untracked included), and another lane's only after its owner confirms."""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("kura_wt", ROOT / "scripts/kura_wt.py")
kw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kw)


def sh(*a, cwd):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    r.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=r)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init", cwd=r)
    sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=r)
    monkeypatch.setattr(kw, "REPO", r)
    monkeypatch.setattr(kw, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setenv("KURA_TMP", str(tmp_path / "tmp"))
    monkeypatch.setenv("KURA_AGENT_USER", "lane-a")
    return r


def test_a_worktree_records_its_owner_and_lives_on_disk_under_its_lane(repo, tmp_path):
    wt = kw.add("x", "feat/x", "origin/main", "#528")
    assert wt == tmp_path / "tmp" / "wt" / "lane-a" / "x"
    assert kw.owner(wt)["lane"] == "lane-a" and kw.owner(wt)["purpose"] == "#528"
    assert not (wt / "kura-owner.json").exists()                     # in the private git dir, never in the tree


def test_without_a_lane_nothing_is_made(repo, monkeypatch):
    monkeypatch.delenv("KURA_AGENT_USER")
    with pytest.raises(SystemExit):
        kw.add("x", "feat/x", "origin/main", "")


def test_another_lane_s_tree_is_removed_only_after_its_owner_confirms(repo, monkeypatch):
    wt = kw.add("theirs", "feat/theirs", "origin/main", "")
    monkeypatch.setenv("KURA_AGENT_USER", "lane-b")
    with pytest.raises(SystemExit, match="lane-a's, not lane-b's"):
        kw.remove("theirs", is_held=lambda w: False)
    assert wt.exists()
    kw.remove("theirs", confirmed_by="lane-a", is_held=lambda w: False)
    assert not wt.exists()


def test_untracked_files_count_as_changes(repo):
    wt = kw.add("mine", "feat/mine", "origin/main", "")
    (wt / "notes.txt").write_text("work in progress")
    with pytest.raises(SystemExit, match="1 changed or untracked"):
        kw.remove("mine", is_held=lambda w: False)
    assert (wt / "notes.txt").exists()


def test_a_held_tree_is_kept(repo):
    wt = kw.add("busy", "feat/busy", "origin/main", "")
    with pytest.raises(SystemExit, match="open in a process"):
        kw.remove("busy", is_held=lambda w: True)
    assert wt.exists()


def test_the_sweep_takes_only_my_merged_clean_old_trees(repo, monkeypatch):
    old = kw.add("old", "feat/old", "origin/main", "")                 # merged: at origin/main
    dirty = kw.add("dirty", "feat/dirty", "origin/main", "")
    (dirty / "wip.txt").write_text("x")
    monkeypatch.setenv("KURA_AGENT_USER", "lane-b")
    theirs = kw.add("theirs", "feat/theirs2", "origin/main", "")
    monkeypatch.setenv("KURA_AGENT_USER", "lane-a")
    for wt in (old, dirty, theirs):
        f = kw.owner_file(wt)
        os.utime(f, (f.stat().st_atime - 48 * 3600, f.stat().st_mtime - 48 * 3600))
    out = kw.sweep(24, dry_run=False, is_held=lambda w: False)
    assert out["removed"] == ["old"] and not old.exists()
    assert dirty.exists() and theirs.exists()
    assert {"name": "dirty", "lane": "lane-a", "why": "changes"} in out["left"]
