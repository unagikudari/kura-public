"""kuralead 2026-12-04: dashboard statistics are recomputed on their own cadence, not all every 2 minutes."""
import asyncio
from types import SimpleNamespace

from api.services import dashboard_stats as ds


def _db(rows):
    async def execute(*a, **k):
        return SimpleNamespace(all=lambda: rows)

    async def rollback():
        return None
    return SimpleNamespace(execute=execute, rollback=rollback)


def test_only_due_statistics_are_recomputed():
    now = 10_000.0
    rows = [("character_coverage", now - 600), ("tag_churn", now - 700), ("tagging_queue", now - 120)]
    due = asyncio.run(ds._due(_db(rows), ["character_coverage", "tag_churn", "tagging_queue", "gt_counts"], now))
    assert due == ["tag_churn", "tagging_queue", "gt_counts"]     # coverage waits its 30 minutes; the rest are due
    assert ds.CADENCE_S["character_coverage"] == 1800


def test_without_the_table_everything_is_due():
    async def execute(*a, **k):
        raise RuntimeError("relation dashboard_stat does not exist")

    async def rollback():
        return None
    db = SimpleNamespace(execute=execute, rollback=rollback)
    assert asyncio.run(ds._due(db, ["a", "b"], 0.0)) == ["a", "b"]


def test_a_statistic_that_times_out_costs_only_its_row(monkeypatch):
    """#239: the refresh runs under a 10 s statement_timeout; one statistic cut off must not stop the others."""
    calls = []

    async def execute(*a, **k):
        calls.append(a[1]["key"] if len(a) > 1 and isinstance(a[1], dict) and "key" in a[1] else "?")
        return None

    async def nothing():
        return None
    db = SimpleNamespace(execute=execute, rollback=nothing, commit=nothing)

    async def slow(db):
        raise TimeoutError("canceling statement due to statement timeout")

    async def quick(db):
        return {"n": 1}
    monkeypatch.setattr(ds, "STATS", {"slow": slow, "quick": quick})
    done = asyncio.run(ds.refresh(db, ["slow", "quick"]))
    assert done["slow"] == "failed: TimeoutError" and isinstance(done["quick"], int)
    assert calls == ["quick"]                                   # only the computed one is stored


def test_the_refresh_never_holds_a_statement_long():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "scripts" / "dashboard_stats_refresh.py").read_text()
    assert "statement_timeout = '10s'" in src and "lock_timeout = '2s'" in src
