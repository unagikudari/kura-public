"""#238 stage 2 in the lead's order (12-07): one batch of 2,000 the first night, continuous after a clean first night,
and a drop in what the owner sees undoes the night and stops the plan."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ccn", ROOT / "scripts/character_candidate_night.py")
N = importlib.util.module_from_spec(spec)
spec.loader.exec_module(N)


def test_only_a_drop_is_a_difference():
    before = {"a": {"total": 100, "n": 90, "m": 10}, "b": {"total": 50, "n": 50, "m": 0}}
    moved = {"a": {"total": 100, "n": 80, "m": 20}, "b": {"total": 52, "n": 50, "m": 2}}   # rows moved; b grew
    assert N.differences(before, moved) == []
    hidden = {"a": {"total": 99, "n": 80, "m": 20}, "b": {"total": 50, "n": 49, "m": 0}}
    assert [d["tag"] for d in N.differences(before, hidden)] == ["a", "b"]


def test_the_plan_moves_on_only_after_a_clean_first_night():
    assert N.next_phase("first", [], 2000) == "continuous"
    assert N.next_phase("first", [], 0) == "first"
    assert N.next_phase("first", [{"tag": "a"}], 2000) == "stopped"
    assert N.next_phase("continuous", [{"tag": "a"}], 9000) == "stopped"
    assert N.next_phase("continuous", [], 9000) == "continuous"


def test_the_plan_starts_first_and_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert N.read_plan() == {"phase": "first"}
    N.write_plan({"phase": "stopped"})
    assert N.read_plan()["phase"] == "stopped"


def test_the_unit_runs_at_night_with_a_stop_time():
    service = (ROOT / "systemd/user/kura-character-candidate-night.service").read_text()
    timer = (ROOT / "systemd/user/kura-character-candidate-night.timer").read_text()
    assert "character_candidate_night.py run" in service and "--stop-at 07:00" in service
    assert "PGAPPNAME=%N" in service and "RuntimeMaxSec=" in service
    assert "OnCalendar=*-*-* 01:05:00" in timer and "Persistent=false" in timer
    assert N.FIRST_POSTS == 2000 and N.TOP == 50
