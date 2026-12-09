"""Fleet health says what the replica ledger needs after a migration (2026-11-29)."""
import pytest


@pytest.mark.parametrize("doc,expect", [
    ({"state": "needs_manual", "pre": "0221", "post": "0222", "manual_revisions": ["0222"],
      "runbook": "docs/notes/replica-ddl-propagation.md"}, "要手動伝播"),
    ({"state": "attention", "pre": "0221", "post": "0222", "runbook": "r",
      "replicas": [{"host": "trainer", "state": "refused", "detail": "ledger is at 0219"}]}, "trainer: refused"),
    ({"state": "stamped", "pre": "0220", "post": "0221"}, "自動で進めました"),
])
def test_fleet_health_says_what_the_replica_ledger_needs(doc, expect):
    from api.services.lifecycle_health import render
    report = {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
              "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
              "checkout_lag": {"state": "current", "nodes": []}, "replica_propagation": doc}
    assert expect in render(report, str)
