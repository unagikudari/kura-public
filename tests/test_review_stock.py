"""#342 stock (owner 12-06 「何で検証して欲しい画像が無いんだ」): the age questions are topped up under the floor, and the
dashboard shows each stock against its floor — 0 is red."""
from __future__ import annotations

import importlib.util

from api.services import lifecycle_health as lh
from tests.full_schema import ROOT


def test_stock_states():
    assert lh.stock_state(0, 50) == "empty"
    assert lh.stock_state(49, 50) == "low"
    assert lh.stock_state(50, 50) == "ok"
    assert lh.stock_state(None, 50) == "unmeasured"


def test_an_empty_stock_renders_red():
    html = lh.render_review_stock({"age": {"open": 0, "floor": 50, "state": "empty"},
                                   "review": {"open": 135, "floor": 50, "state": "ok"}}, lambda x: str(x))
    assert "perf-bad" in html and "在庫 0" in html and "135" in html
    assert lh.render_review_stock(None, str) == ""


class _Cur:
    def __init__(self, rows):
        self.rows = list(rows)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        pass

    def fetchone(self):
        return self.rows.pop(0)


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return _Cur(self.rows)


def test_age_stock_fills_only_under_the_floor():
    spec = importlib.util.spec_from_file_location("age_stock", ROOT / "scripts/age_stock.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.open_and_floor(_Conn([(12,), (50,)])) == (12, 50)
    assert m.open_and_floor(_Conn([(80,), None])) == (80, m.FLOOR)


def test_tags_without_a_description_show_as_blocked():
    html = lh.render_review_stock({"age": {"open": 60, "floor": 50, "state": "ok"},
                                   "review": {"open": 60, "floor": 50, "state": "ok"},
                                   "no_description": ["foot_licking"]}, lambda x: str(x))
    assert "no_description" in html and "foot_licking" in html
