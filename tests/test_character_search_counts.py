"""#514: the top characters' search totals before and after stage 2 — any difference is reported (exit 1)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("csc", Path(__file__).resolve().parents[1] / "scripts/character_search_counts.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


def test_compare_reports_every_changed_or_missing_total():
    a = {"counts": {"x": {"total": 10}, "y": {"total": 5}, "z": {"total": 1}}}
    b = {"counts": {"x": {"total": 10}, "y": {"total": 4}}}
    assert C.compare(a, b) == [{"tag": "y", "before": 5, "after": 4}, {"tag": "z", "before": 1, "after": None}]
    assert C.compare(a, a) == []
