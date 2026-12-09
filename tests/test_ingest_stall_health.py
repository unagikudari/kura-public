"""The fleet health panel says when nothing reaches the archive (owner 2026-11-29: 9 hours without a post, unseen)."""
from api.services import lifecycle_health as lh


def test_no_post_for_hours_with_a_backlog_is_a_stall():
    out = lh.ingest_state(9 * 3600, 0, 604, 6 * 86400)
    assert out["state"] == "stalled"
    html = lh.render({"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
                      "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
                      "checkout_lag": {"state": "current", "nodes": []}, "ingest": out}, lambda v: str(v))
    assert "取り込みが止まっています" in html and "604 件" in html


def test_flowing_and_idle_are_not_alarms():
    assert lh.ingest_state(60, 120, 10, 3600)["state"] == "flowing"
    assert lh.ingest_state(10 * 3600, 0, 0, None)["state"] == "idle"
    assert lh.ingest_state(None, 0, 5, 100)["state"] == "stalled"      # an empty archive with work waiting



def _report(**extra):
    return {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
            "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
            "checkout_lag": {"state": "current", "nodes": []}, **extra}


def test_a_registered_guard_fact_is_rendered_by_its_renderer(monkeypatch):
    # stage 3c: core lifecycle_health only assembles registered guard facts and calls
    # their renderers; a concrete consumer's reader/renderer lives in its adapter
    # (extension-side coverage: tests/test_site_state_guards.py).
    from api import site_rules
    guard = ("sample_guard", "sample", lambda: {"parked": True},
             lambda fact, e: "<p>sample consumer parked</p>" if fact else "")
    monkeypatch.setattr(site_rules, "_STATE_GUARDS", [*site_rules.state_guards(), guard])
    html = lh.render(_report(sample_guard={"parked": True}), lambda v: str(v))
    assert "sample consumer parked" in html


def test_an_absent_guard_fact_renders_nothing(monkeypatch):
    from api import site_rules
    guard = ("sample_guard", "sample", lambda: None,
             lambda fact, e: "<p>sample consumer parked</p>" if fact else "")
    monkeypatch.setattr(site_rules, "_STATE_GUARDS", [*site_rules.state_guards(), guard])
    html = lh.render(_report(sample_guard=None), lambda v: str(v))
    assert "sample consumer parked" not in html
