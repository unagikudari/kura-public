"""kuralead 2026-12-05: with the registry full, the yield check runs at most every YIELD_CHECK_EVERY_S."""
from api.tagger_core import review_refill as r


def test_the_full_registry_check_runs_at_most_every_ten_minutes(tmp_path):
    stamp = tmp_path / "review-yield-check"
    assert r.yield_check_due(now=1000.0, path=stamp) is True
    assert r.yield_check_due(now=1000.0 + r.YIELD_CHECK_EVERY_S - 1, path=stamp) is False
    assert r.yield_check_due(now=1000.0 + r.YIELD_CHECK_EVERY_S, path=stamp) is True
