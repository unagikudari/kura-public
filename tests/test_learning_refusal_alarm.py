"""The lead 12-07: a worker turned every measurement away for two days and nothing showed. A refusal is recorded with its
type; the health shows a streak of one reason and a row measuring too long in red."""
from __future__ import annotations

from tagger.learning_execution import refusal
from api.services.lifecycle_health import render_learning_alarms


def test_a_refusal_is_recorded_with_its_type():
    disk = refusal({"reason": "NotForThisWorker", "detail": "node-b has less than 17820238618 bytes free"})
    assert disk["phase"] == "refused" and disk["kind"] == "disk_free"
    assert refusal({"reason": "NotForThisWorker", "detail": "out of GPU memory 3 times"})["kind"] == "memory"
    assert refusal({"reason": "TimeoutExpired", "detail": "ssh"})["kind"] == "unreachable"
    assert refusal(None)["kind"] == "unreachable"


def test_the_panel_shows_each_alarm_red():
    html = render_learning_alarms({"state": "red", "refused": [{"tag": "anal", "kind": "disk_free", "n": 5, "event_id": 1}],
                                   "measuring_too_long": [{"tag": "dildo", "hours": 14.5, "event_id": 2}]}, str)
    assert "perf-bad" in html and "disk_free で 5 回続けて" in html and "14.5 時間" in html
    assert "止まりは無い" in render_learning_alarms({"state": "ok", "refused": [], "measuring_too_long": []}, str)
