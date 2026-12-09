"""The list APIs and their budgets (#172, docs/notes/list-api-budget.md).

A list is a GET route taking `limit` (or page_size / per_page). `list_routes(app)` finds every one, walking into
included routers; `load_budgets()` reads schema/list_budgets.json, where each is declared. tests/test_list_budget.py
checks the declarations in CI; scripts/list_budget_probe.py measures the lists in production."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

PAGE_BYTES = 100 * 1024          # one page of a list (owner rule, 12-05)
TARGET_MS, INCIDENT_MS = 40, 200
DETAIL_FIELD_BYTES = 4096        # one field of one row larger than this is a detail column in a list
LIMIT_NAMES = ("limit", "page_size", "per_page")
BUDGETS = Path(__file__).resolve().parents[1] / "schema" / "list_budgets.json"


def list_routes(app) -> dict[str, dict]:
    """{path: {param, default, le, module}} for every GET route that pages."""
    from fastapi.routing import APIRoute

    found: dict[str, dict] = {}

    def walk(routes) -> None:
        for rt in routes:
            included = getattr(rt, "original_router", None)
            sub = getattr(included, "routes", None) if included is not None else None
            if sub is None and type(rt).__name__ not in ("APIRoute", "Route", "WebSocketRoute"):
                sub = getattr(rt, "routes", None)
            if sub:
                walk(sub)
                continue
            if not isinstance(rt, APIRoute) or "GET" not in rt.methods:
                continue
            qs = {p.name: p for p in rt.dependant.query_params}
            name = next((n for n in LIMIT_NAMES if n in qs), None)
            if name is None:
                continue
            info = qs[name].field_info
            le = next((m.le for m in info.metadata if getattr(m, "le", None) is not None), None)
            default = info.default if isinstance(info.default, int) else None
            found[rt.path] = {"param": name, "default": default, "le": le, "module": rt.endpoint.__module__}

    walk(app.routes)
    return found


def _budget_docs(path: Path = BUDGETS) -> list[dict]:
    """The core budget declarations plus composed extension fragments
    (schema/list_budgets.d/*.json, the facts.d/commands.d fragment pattern)."""
    docs = [json.loads(path.read_text(encoding="utf-8"))]
    frag = path.parent / "list_budgets.d"
    if frag.exists():
        docs += [json.loads(f.read_text(encoding="utf-8")) for f in sorted(frag.glob("*.json"))]
    return docs


def outside_budget(path: Path = BUDGETS) -> list[str]:
    """Route templates outside the response-time budget (#304: an original's bytes; owner 12-06)."""
    return [r["path"] for doc in _budget_docs(path) for r in doc.get("outside_budget", {}).get("routes", [])]


def outside_matcher(path: Path = BUDGETS):
    """A function telling whether a request path falls under one of the outside_budget templates."""
    import re
    pats = [re.compile("^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(t)) + "$") for t in outside_budget(path)]
    return lambda p: any(x.match(p) for x in pats)


def load_budgets(path: Path = BUDGETS) -> dict[str, dict]:
    return {b["path"]: b for doc in _budget_docs(path) for b in doc.get("lists", [])}


def composed_extensions() -> set[str]:
    """Ids of the extensions composed into this checkout (.kura-extensions.json); none in the public tree."""
    state = BUDGETS.parents[1] / ".kura-extensions.json"
    if not state.exists():
        return set()
    return {e["id"] for e in json.loads(state.read_text(encoding="utf-8")).get("extensions", []) if e.get("id")}


def debt_open(budget: dict, today: date | None = None) -> bool:
    d = budget.get("debt")
    return bool(d) and date.fromisoformat(d["until"]) >= (today or date.today())
