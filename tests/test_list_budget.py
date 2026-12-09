"""Every list API is declared with a budget, caps its limit, and one page at the cap fits 100KB (#172,
docs/notes/list-api-budget.md). A list over budget today is a dated debt with its cause; past its date it fails here.
Size and time on production-shaped data are measured by scripts/list_budget_probe.py, not here."""
from __future__ import annotations

from datetime import date

import pytest

from api.list_budget import PAGE_BYTES, composed_extensions, debt_open, list_routes, load_budgets


@pytest.fixture(scope="module")
def routes():
    from api.main import app
    return list_routes(app)


def test_the_walk_finds_the_lists(routes):
    assert "/api/posts" in routes and "/api/characters" in routes and len(routes) >= 20, sorted(routes)


def test_every_list_is_declared(routes):
    budgets = load_budgets()
    missing = sorted(set(routes) - set(budgets))
    assert not missing, (f"declare these lists in schema/list_budgets.json with max_row_bytes (one row at most), "
                         f"and cap their limit so cap × row ≤ {PAGE_BYTES // 1024}KB: {missing}")
    composed = composed_extensions()
    present_elsewhere = {p for p, b in budgets.items() if p not in routes and b.get("extension", "core") in composed | {"core"}}
    assert not present_elsewhere, f"stale entries (no such list now): {sorted(present_elsewhere)}"


def test_one_page_at_the_cap_fits_the_budget(routes):
    budgets = load_budgets()
    over = []
    for path, r in sorted(routes.items()):
        b = budgets.get(path)
        if b is None or debt_open(b):
            continue
        if r["le"] is None:
            over.append(f"{path}: limit has no cap (le) — one request can return everything")
        elif r["le"] * b["max_row_bytes"] > PAGE_BYTES:
            over.append(f"{path}: cap {r['le']} × {b['max_row_bytes']}B = {r['le'] * b['max_row_bytes'] // 1024}KB")
    assert not over, "over the page budget (lower the cap, slim the row — a detail column belongs to the detail API):\n" + "\n".join(over)


def test_debts_name_a_cause_an_owner_and_a_date():
    for b in load_budgets().values():
        d = b.get("debt")
        if d:
            assert d.get("cause") and d.get("owner_lane") and d.get("task"), b
            date.fromisoformat(d["until"])


def test_an_expired_debt_fails():
    b = {"path": "/x", "max_row_bytes": 1, "debt": {"cause": "c", "until": "2026-12-01", "task": "#1", "owner_lane": "x"}}
    assert not debt_open(b, date(2026, 12, 5)) and debt_open(b, date(2026, 11, 30))


def _probe():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("probe", Path(__file__).resolve().parents[1] / "scripts" / "list_budget_probe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_probe_judges_time_size_and_detail_columns():
    p = _probe()
    page = lambda **k: {"status": 200, "bytes": 1000, "ms": 10.0, "field_bytes": 100, **k}  # noqa: E731
    assert p.judge([page()]) == "ok"
    assert p.judge([page(ms=41)]) == "warn" and p.judge([page(bytes=200_000)]) == "warn"
    assert p.judge([page(ms=201)]) == "error"
    assert p.judge([page(field_bytes=5000)]) == "error", "a detail column in a list"
    assert p.heaviest_field(b'{"rows":[{"a":"x","b":"' + b"y" * 50 + b'"}],"total":1}') == ("b", 52)
    assert p.signal_name({"path": "/api/tasks", "extension": "exta"}) == "lists:exta:/api/tasks"
    assert p.signal_name({"path": "/api/pools"}) == "lists:pools:/api/pools"
    owners = {"lists:": "web", "lists:exta:": "ops"}
    assert p.owner_of("lists:exta:/api/tasks", owners) == "ops" and p.owner_of("lists:pools:/api/pools", owners) == "web"
    doc = p.status_doc([{"budget": {"path": "/api/pools"}, "pages": [page(ms=1200)], "state": "error"}], owners, "primary", "t")
    assert doc["state"] == "error" and doc["rows"][0] == {"host": "primary", "kind": "list_budget", "name": "lists:pools:/api/pools",
                                                          "declared": 40, "observed": 1200, "state": "error", "bytes": 1000,
                                                          "owner_lane": "web"}


def test_the_routes_outside_the_budget_are_real_and_not_counted():
    """#304 (owner 12-06): an original's bytes carry no speed promise — each declared route exists, and the slow
    screen-request record leaves it out while a page-data route is still counted."""
    from api import inflight
    from api.list_budget import outside_budget
    from api.main import app
    paths = set()

    def walk(rs):
        for r in rs:
            sub = getattr(getattr(r, "original_router", None), "routes", None)
            if sub:
                walk(sub)
            elif getattr(r, "path", None):
                paths.add(r.path)
    walk(app.routes)
    declared = outside_budget()
    assert declared and not set(declared) - paths, sorted(set(declared) - paths)
    cookie = [(b"cookie", b"kura_session=x")]
    assert not inflight.screen_request({"method": "GET", "path": "/api/pools/7/png.zip", "headers": cookie})
    assert inflight.screen_request({"method": "GET", "path": "/api/pools/7", "headers": cookie})
