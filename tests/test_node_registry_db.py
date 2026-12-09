"""Node roles and settings in the DB (#197, 0256, api/node_registry.py, api/routers/nodes.py).

Today's declaration loads, and the export equals it; a setting changes only with a task, a valid value and a known
key, and every value stays in the history; a node retires instead of being deleted."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_kura_task_table import _psql, db_url  # noqa: E402,F401  (the migrated database)

ROOT = Path(__file__).resolve().parents[1]
DECL = json.loads((ROOT / "tagger/deploy/nodes.json").read_text())


@pytest.fixture()
def client(db_url, monkeypatch):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from api import api_key, node_registry
    from api.db.session import get_db
    from api.errors import KuraError
    from api.routers import nodes
    engine = create_async_engine(db_url, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _db():
        async with maker() as s:
            yield s

    async def load():
        async with maker() as s:
            if (await s.execute(text("SELECT count(*) FROM kura_node"))).scalar_one():
                return
            task = (await s.execute(text("INSERT INTO kura_task (area, title, owner, requested_by) VALUES "
                                         "('ops', 'nodes in the DB', 'a', 'b') RETURNING id"))).scalar_one()
            for sql, p in node_registry.import_statements(DECL, {"primary": "member"}, by="t", why="first load in test",
                                                          task=task):
                await s.execute(text(sql), p)
            await s.commit()
    asyncio.run(load())
    app = FastAPI()

    @app.middleware("http")
    async def _who(request, call_next):
        if request.headers.get("x-test-user"):
            request.state.kura_authenticated_user = SimpleNamespace(name=request.headers["x-test-user"])
        return await call_next(request)
    app.include_router(nodes.router)
    app.add_exception_handler(KuraError, lambda request, e: JSONResponse({"detail": e.body()}, status_code=e.status))
    app.dependency_overrides[get_db] = _db
    monkeypatch.setattr(api_key, "key_matches", lambda v: False)
    monkeypatch.delenv("KURA_DB_ROLE", raising=False)

    def run(method, path, body=None, user="kura-agent"):
        async def go():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                return await c.request(method, path, json=body, headers={"x-test-user": user} if user else {})
        return asyncio.run(go())
    yield run
    asyncio.run(engine.dispose())


def test_every_value_today_matches_its_schema():
    from api import node_registry
    bad = [(m, k, w) for m, s in DECL["nodes"].items() for k, v in s.items() if (w := node_registry.check_value(k, v))]
    assert not bad


def test_the_export_equals_todays_declaration(client):
    got = client("GET", "/api/nodes/declaration").json()
    assert got == DECL                                       # the content, key for key (jsonb keeps no key order)
    assert list(got["nodes"]) == list(DECL["nodes"])         # node order is kept
    for m in DECL["nodes"]:
        assert list(got["nodes"][m]) == list(DECL["nodes"][m])   # and each node's key order
    one = client("GET", "/api/nodes/primary/declaration").json()
    assert list(one["nodes"]) == ["primary"] and one["canonical"] == DECL["canonical"]
    assert _psql_rel("primary") == "member" and _psql_rel("desk") == "unlisted"


def _psql_rel(m):
    import test_node_registry_db as me
    return _psql(me._url, f"SELECT review_relation FROM kura_node WHERE machine = '{m}'").stdout.strip()


@pytest.fixture(autouse=True)
def _keep_url(db_url):  # noqa: F811
    import test_node_registry_db as me
    me._url = db_url


def test_a_setting_changes_only_with_its_task_a_known_key_and_a_valid_value(client):
    path = "/api/nodes/desk/settings/models_dir"
    tid = _psql(_url, "SELECT max(id) FROM kura_task").stdout.strip()
    r = client("PUT", path, {"value": "/x/models", "why": "moved the models disk"})
    assert r.status_code == 409 and r.json()["detail"]["error"] == "task_required"
    r = client("PUT", path, {"value": "/x/models", "why": "moved the models disk", "task": 999999})
    assert r.json()["detail"]["error"] == "task_unknown"
    r = client("PUT", path, {"value": 5, "why": "moved the models disk", "task": int(tid)})
    assert r.status_code == 422 and r.json()["detail"]["error"] == "value_refused"
    r = client("PUT", "/api/nodes/desk/settings/no_such_key", {"value": 1, "why": "a key with no shape", "task": int(tid)})
    assert r.status_code == 422 and "schema/node_settings.json" in r.json()["detail"]["fix"]
    r = client("PUT", "/api/nodes/nowhere/settings/models_dir", {"value": "/x", "why": "unknown node test", "task": int(tid)})
    assert r.status_code == 404
    r = client("PUT", path, {"value": "/x/models", "why": "moved the models disk", "task": int(tid)})
    assert r.status_code == 200 and r.json() == {"machine": "desk", "key": "models_dir", "revision": 2,
                                                 "changed": True, "set_by": "kura-agent"}
    assert client("PUT", path, {"value": "/x/models", "why": "moved the models disk", "task": int(tid)}).json()["changed"] is False
    h = client("GET", path + "/history").json()["history"]
    assert [x["value"] for x in h] == [DECL["nodes"]["desk"]["models_dir"], "/x/models"]
    assert h[1]["task_id"] == int(tid) and h[1]["set_by"] == "kura-agent"
    got = client("GET", "/api/nodes/declaration").json()["nodes"]["desk"]
    assert got["models_dir"] == "/x/models" and list(got) == list(DECL["nodes"]["desk"])   # same place in the node


def test_history_is_append_only_and_a_node_retires_instead_of_being_deleted(client):
    for sql in ("UPDATE kura_node_setting_history SET why = 'zzzzzzzz'", "DELETE FROM kura_node_setting_history",
                "TRUNCATE kura_node_setting_history"):
        r = _psql(_url, sql, ok=False)
        assert r.returncode != 0 and "append-only" in r.stderr, sql
    r = _psql(_url, "DELETE FROM kura_node WHERE machine = 'p52'", ok=False)
    assert r.returncode != 0 and "retires" in r.stderr
    _psql(_url, "UPDATE kura_node SET retired_at = now() WHERE machine = 'p52'")
    assert "p52" not in client("GET", "/api/nodes/declaration").json()["nodes"]
    tid = _psql(_url, "SELECT max(id) FROM kura_task").stdout.strip()
    r = client("PUT", "/api/nodes/p52/settings/models_dir", {"value": "/y", "why": "a retired node test", "task": int(tid)})
    assert r.status_code == 409 and r.json()["detail"]["error"] == "node_retired"
    _psql(_url, "UPDATE kura_node SET retired_at = NULL WHERE machine = 'p52'")
