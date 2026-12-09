"""The health panel draws whatever state guards the adapter registered (stage 3c).

The extension's holds reader/renderer (moved from core) is tested
extension-side in tests/test_site_state_guards.py; here only the generic registration
loop in core is covered, with a neutral fake guard.
"""
import html

from api import site_rules
from api.services import lifecycle_health as L


def _report(**extra):
    return {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
            "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
            "checkout_lag": {"state": "current", "nodes": []}, **extra}


def test_no_registered_guard_is_no_line(monkeypatch):
    monkeypatch.setattr(site_rules, "_STATE_GUARDS", [])
    assert "sample holds" not in L.render(_report(), lambda v: html.escape(str(v)))


def test_a_registered_guard_fact_is_rendered(monkeypatch):
    seen = {}

    def renderer(fact, e):
        seen["fact"] = fact
        return f"<p>sample holds: {e(fact['state'])}</p>" if fact else ""

    guard = ("sample_holds", "sample", lambda: {"state": "decide"}, renderer)
    monkeypatch.setattr(site_rules, "_STATE_GUARDS", [guard])
    html_out = L.render(_report(sample_holds={"state": "decide"}), lambda v: html.escape(str(v)))
    assert "sample holds: decide" in html_out and seen["fact"] == {"state": "decide"}


def test_an_absent_guard_fact_renders_nothing(monkeypatch):
    guard = ("sample_holds", "sample", lambda: None, lambda fact, e: "<p>sample holds</p>" if fact else "")
    monkeypatch.setattr(site_rules, "_STATE_GUARDS", [guard])
    assert "sample holds" not in L.render(_report(sample_holds=None), lambda v: html.escape(str(v)))
