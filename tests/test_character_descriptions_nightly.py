"""The lead 12-07: the remaining character descriptions are written by a nightly unit, not by hand — most-posted first,
paced by heat, stopping before morning, and each batch leaves one line counted from tag_description_event."""
from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tdw", ROOT / "scripts/tag_description_write.py")
W = importlib.util.module_from_spec(spec)
spec.loader.exec_module(W)


def test_the_stop_time_is_the_next_one():
    at = W._stop_time("07:00")
    now = dt.datetime.now()
    assert at > now and at - now <= dt.timedelta(days=1) and (at.hour, at.minute) == (7, 0)
    assert W._stop_time(None) is None


def test_the_unit_runs_at_night_paced_and_stops_before_morning():
    service = (ROOT / "systemd/user/kura-character-descriptions.service").read_text()
    timer = (ROOT / "systemd/user/kura-character-descriptions.timer").read_text()
    assert "--weak-characters" in service and "--pace" in service and "--stop-at 07:00" in service
    assert "--record" in service and "RuntimeMaxSec=" in service
    assert "OnCalendar=*-*-* 01:00:00" in timer and "Persistent=false" in timer


class _Cur:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        pass

    def fetchone(self):
        return self.row


class _Conn:
    def __init__(self, row):
        self.row = row

    def cursor(self):
        return _Cur(self.row)


def test_the_batch_line_counts_and_rates():
    t0 = dt.datetime(2026, 12, 7, 1, 0, tzinfo=dt.timezone.utc)
    line = W.batch_line(_Conn((300, 151, 149, 191, 40, t0, t0 + dt.timedelta(minutes=225))), "b")
    assert line == {"batch": "b", "tags": 300, "verified": 151, "excerpt": 149, "audited": 191, "audit_errors": 40,
                    "audit_error_rate": 0.209, "minutes": 225.0}
