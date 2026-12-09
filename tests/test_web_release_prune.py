"""scripts/web_release_prune.py (owner 2026-12-05: build in /tmp, keep only what is returned to): which releases stay
and which old leftovers in ~ go."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import web_release_prune as prune  # noqa: E402

NOW = 2_000_000_000.0
DAY = 86400


def _release(root, name, created, activated=True):
    d = root / "releases" / name
    d.mkdir(parents=True)
    (d / "release.json").write_text(json.dumps({"name": name, "created_at": created, "activated": activated}))
    return d


def test_keeps_active_previous_newest_young_and_running(tmp_path):
    root = tmp_path / "kura-web"
    old = [_release(root, f"r{i}", NOW - (20 - i) * DAY) for i in range(10)]   # r0 oldest … r9 newest, all activated
    young = _release(root, "young", NOW - 3600, activated=False)              # a failed switch an hour ago
    never = _release(root, "never", NOW - 9 * DAY, activated=False)
    (root / "active.json").write_text(json.dumps({"release": str(old[2]), "previous": {"release": str(old[1])}}))
    gone = prune.plan_releases(root, 3, NOW, running=lambda name: name == "r3")
    assert gone == sorted([old[0], old[4], old[5], old[6], never])           # r7-r9 newest 3, r1/r2 pointers, r3 runs
    assert young not in gone


def test_without_the_active_pointer_nothing_is_removed(tmp_path):
    root = tmp_path / "kura-web"
    _release(root, "r0", NOW - 30 * DAY)
    assert prune.plan_releases(root, 0, NOW, running=lambda n: False) == []


def test_old_home_leftovers_go_and_fresh_ones_stay(tmp_path):
    old = tmp_path / "kura-web-transfer-aaaa1111"; old.mkdir()
    fresh = tmp_path / "kura-web-release-bbbb2222"; fresh.mkdir()
    os.utime(old, (NOW - 7200, NOW - 7200)); os.utime(fresh, (NOW - 60, NOW - 60))
    (tmp_path / "kura-other").mkdir()
    assert prune.plan_leftovers(tmp_path, NOW) == [old]


def test_main_removes_releases_with_their_env(tmp_path, capsys):
    root = tmp_path / "kura-web"; home = tmp_path / "home"; (home / ".config/kura-web-releases").mkdir(parents=True)
    keep = _release(root, "keep", time.time() - 10 * DAY)
    gone = _release(root, "gone", time.time() - 11 * DAY, activated=False)
    (home / ".config/kura-web-releases/gone.env").write_text("x")
    (root / "active.json").write_text(json.dumps({"release": str(keep)}))
    prune._running = lambda name: False
    assert prune.main(["--root", str(root), "--home", str(home), "--keep", "1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["releases"] == 1 and not gone.exists() and keep.exists()
    assert not (home / ".config/kura-web-releases/gone.env").exists()
