"""The read-only mcp-read purpose (lead 2026-12-10): an agent token noted ``agent <seat> (...) mcp-read`` may
send initialize / tools/list / tools/call of the four read-only dashboard tools — and nothing else. The
command boundary (api/access.py) admits the purpose to POST /mcp only (the shared kura-api purpose gains no
/mcp entry); api/mcp_auth.py refuses every other JSON-RPC call before the app runs, so a refused call never
executes. The mount's slash redirect (308) executes nothing and grants nothing: the gate decides again at
the final hop. Tokens of other classes keep their previous behaviour.

The app is assembled the way api/main.py assembles it — CommandAuthMiddleware outside, TokenAuthMiddleware
inside the /mcp mount — with the token rows stubbed at the same seams tests/test_agent_token_access.py and
tests/test_collector_mcp.py use. Calls go over real HTTP (httpx ASGI transport) and, for the last test, over
the official MCP SDK client.
"""
from __future__ import annotations

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from api import access, mcp_auth
from api import mcp_dashboard as dash
from api.routers import client_timing, dashboards_index
from test_mcp_dashboard_tools import FakeFetch, event_row, slow_doc, summary_row, task_row, wait_row

MCPREAD_NOTE = "agent mcp-seat (lead 2026-12-10) mcp-read"
KURAAPI_NOTE = "agent api-seat (lead 2026-12-10) kura-api"
HUMAN_NOTE = "local human login"
TOKENS = {   # bare token -> (user, note, user_id)
    "sekrit-read": ("mcp-seat", MCPREAD_NOTE, 7),
    "sekrit-api": ("api-seat", KURAAPI_NOTE, 8),
    "sekrit-human": ("alice", HUMAN_NOTE, 9),
}
ALLOWED = {"kura_dashboards", "kura_slow_queries", "kura_tasks", "kura_task", "kura_grab_sources",
           "kura_grab_needs_fix"}


def header_for(token: str) -> str:
    return "Token " + base64.b64encode(f"{TOKENS[token][0]}:{token}".encode()).decode()


def make_app(monkeypatch, tmp_path):
    """The main.py-shaped stack with stubbed token rows and dashboard fakes. Returns (app, mcp, executed):
    executed records the forbidden fake tool and the REST probes — a refused call must leave it empty."""
    executed: list = []
    dash_calls: list = []

    async def fake_cards(deadline=0.15):
        dash_calls.append("compute_cards")
        return {"slow_sql": {"state": "ok", "line": "200ms 超 0・追跡 0", "alarms": [], "ms": 1.0}}
    monkeypatch.setattr(dashboards_index, "compute_cards", fake_cards)
    state = tmp_path / "slow-query.json"
    state.write_text(json.dumps(slow_doc()), encoding="utf-8")
    monkeypatch.setattr(client_timing, "SLOW_QUERY_STATE", state)
    monkeypatch.setenv("KURA_DB_ROLE", "canonical")
    monkeypatch.setattr(dash, "_fetch_all", FakeFetch(
        total=1, rows=[summary_row()], row=task_row(), waits=[wait_row()], events_total=1,
        events_desc=[event_row(1)]))

    m = FastMCP("t", streamable_http_path="/", stateless_http=True, json_response=True,
                transport_security=TransportSecuritySettings(
                    allowed_hosts=["127.0.0.1", "127.0.0.1:*"], allowed_origins=["http://127.0.0.1"]))
    dash.register(m)

    @m.tool()
    async def kura_pool_create(names: list[str]) -> str:
        """A write-shaped tool the mcp-read purpose must never reach (test double)."""
        executed.append(list(names))
        return '{"id": 99}'

    # token rows, at the seams both middlewares already expose
    monkeypatch.setattr(mcp_auth, "_usable_token", lambda tok: tok)

    @asynccontextmanager
    async def fake_session():
        class DB:
            async def execute(self, key):
                user, note, uid = TOKENS[key]
                row = SimpleNamespace(user=SimpleNamespace(user_id=uid, name=user), note=note)
                return SimpleNamespace(scalar_one_or_none=lambda: row)
        yield DB()
    monkeypatch.setattr(mcp_auth, "async_session", fake_session)
    monkeypatch.setattr(access, "async_session", fake_session)

    async def fake_user(request, db):
        header = request.headers.get("authorization")
        for tok in TOKENS:
            if header == header_for(tok):
                user, note, uid = TOKENS[tok]
                request.state.kura_authenticated_token_note = note
                return SimpleNamespace(name=user, user_id=uid)
        raise HTTPException(401, "invalid token")
    monkeypatch.setattr(access, "get_current_user", fake_user)
    monkeypatch.setenv("KURA_API_KEY", "synthetic-machine-key")
    monkeypatch.setenv("KURA_API_KEY_ENFORCE", "enforce")

    app = FastAPI()
    app.add_middleware(access.CommandAuthMiddleware)

    @app.put("/api/pools/{pool_id}")
    async def pool_put(pool_id: int):
        executed.append(("pool-put", pool_id))
        return {"ok": True}

    @app.post("/api/pools")
    async def pool_post():
        executed.append(("pool-post",))
        return {"ok": True}

    app.mount("/mcp", mcp_auth.TokenAuthMiddleware(m.streamable_http_app()))
    return app, m, executed, dash_calls


def rpc(method, params=None, mid=1):
    body = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        body["params"] = params
    return body


async def post_rpc(client, token, payload, path="/mcp/"):
    content = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
    return await client.post(path, content=content, headers={
        "authorization": header_for(token), "content-type": "application/json",
        "accept": "application/json, text/event-stream"})


def test_purpose_rules_at_the_command_boundary():
    assert access.parse_purpose(MCPREAD_NOTE) == "mcp-read"
    assert access.agent_allowed(MCPREAD_NOTE, "POST", "/mcp")
    assert access.agent_allowed(MCPREAD_NOTE, "POST", "/mcp/")
    assert not access.agent_allowed(MCPREAD_NOTE, "POST", "/mcpfoo")
    assert not access.agent_allowed(MCPREAD_NOTE, "PUT", "/api/pools")
    assert not access.agent_allowed(MCPREAD_NOTE, "POST", "/api/pools")
    assert not access.agent_allowed(MCPREAD_NOTE, "DELETE", "/api/pools/1")
    assert access.agent_allowed(MCPREAD_NOTE, "GET", "/api/posts")   # reads stay open at this boundary
    # the shared purpose gains no MCP admission: POST /mcp stays refused for it
    assert not access.agent_allowed(KURAAPI_NOTE, "POST", "/mcp")
    assert access.agent_allowed(HUMAN_NOTE, "POST", "/mcp")


def test_mcp_read_allowed_calls_pass(monkeypatch, tmp_path):
    app, m, executed, dash_calls = make_app(monkeypatch, tmp_path)

    async def go():
        async with m.session_manager.run():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
                r = await post_rpc(c, "sekrit-read", rpc("initialize", {
                    "protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"}}))
                assert r.status_code == 200, r.text
                r = await post_rpc(c, "sekrit-read", rpc("notifications/initialized", {}))
                assert r.status_code in (200, 202), r.text   # the one admitted notification
                r = await post_rpc(c, "sekrit-read", rpc("tools/list"))
                assert r.status_code == 200, r.text
                names = {t["name"] for t in r.json()["result"]["tools"]}
                assert ALLOWED <= names
                for tool, params in [("kura_dashboards", {}), ("kura_slow_queries", {}),
                                     ("kura_tasks", {}), ("kura_task", {"task_id": 7}),
                                     ("kura_grab_sources", {"status": "dead"}),
                                     ("kura_grab_needs_fix", {})]:
                    r = await post_rpc(c, "sekrit-read", rpc("tools/call", {"name": tool, "arguments": params}))
                    assert r.status_code == 200, (tool, r.text)
                    assert "error" not in r.json() or "isError" not in str(r.json())[:200]
                assert "compute_cards" in dash_calls
                assert executed == []   # nothing write-shaped ran
    asyncio.run(go())


def test_mcp_read_denied_calls_never_execute(monkeypatch, tmp_path):
    app, m, executed, dash_calls = make_app(monkeypatch, tmp_path)

    async def go():
        async with m.session_manager.run():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
                denied = [
                    rpc("tools/call", {"name": "kura_pool_create", "arguments": {"names": ["x"]}}),
                    rpc("tools/call", {"name": "no_such_tool", "arguments": {}}),
                    rpc("tools/call", {}),
                    rpc("ping"),
                    rpc("notifications/progress", {"progressToken": "x", "progress": 0}),
                    rpc("notifications/cancelled", {"requestId": 1}),
                    rpc("resources/list"),
                    rpc("prompts/get", {"name": "x"}),
                    "{not json",
                    [rpc("initialize", {}, 1), rpc("tools/call", {"name": "kura_pool_create",
                                                                  "arguments": {"names": ["x"]}}, 2)],
                ]
                for payload in denied:
                    r = await post_rpc(c, "sekrit-read", payload)
                    assert r.status_code == 403, (payload, r.status_code, r.text)
                    assert r.json()["detail"]["error"] == "mcp_read_scope_denied"
                r = await c.get("/mcp/", headers={"authorization": header_for("sekrit-read")})
                assert r.status_code == 403, r.text
                assert executed == [] and dash_calls == []
    asyncio.run(go())


def test_redirect_grants_nothing(monkeypatch, tmp_path):
    app, m, executed, dash_calls = make_app(monkeypatch, tmp_path)
    allowed = rpc("tools/call", {"name": "kura_dashboards", "arguments": {}})
    denied = rpc("tools/call", {"name": "kura_pool_create", "arguments": {"names": ["x"]}})

    async def go():
        async with m.session_manager.run():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1",
                                   follow_redirects=False) as c:
                r = await post_rpc(c, "sekrit-read", allowed, path="/mcp")
                assert r.status_code in (307, 308), r.text
                assert dash_calls == []          # the redirect hop executes nothing
                r = await post_rpc(c, "sekrit-read", denied, path="/mcp")
                assert r.status_code in (307, 308), r.text
                assert executed == []
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1",
                                   follow_redirects=True) as c:
                r = await post_rpc(c, "sekrit-read", allowed, path="/mcp")
                assert r.status_code == 200, r.text
                assert dash_calls == ["compute_cards"]
                r = await post_rpc(c, "sekrit-read", denied, path="/mcp")
                assert r.status_code == 403, r.text   # decided again at the final hop
                assert executed == []
    asyncio.run(go())


def test_other_purposes_and_rest_mutations_unchanged(monkeypatch, tmp_path):
    app, m, executed, dash_calls = make_app(monkeypatch, tmp_path)

    async def go():
        async with m.session_manager.run():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
                # a human token reaches even the write-shaped tool: not this gate's business
                r = await post_rpc(c, "sekrit-human",
                                   rpc("tools/call", {"name": "kura_pool_create", "arguments": {"names": ["x"]}}))
                assert r.status_code == 200, r.text
                assert executed == [["x"]]
                executed.clear()
                # the shared purpose is refused at /mcp by the command boundary — no bulk admission
                r = await post_rpc(c, "sekrit-api", rpc("initialize", {
                    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}))
                assert r.status_code == 403 and r.json()["detail"]["error"] == "agent_scope_denied", r.text
                # its previous REST rights stay intact
                r = await c.put("/api/pools/5", headers={"authorization": header_for("sekrit-api")}, json={})
                assert r.status_code == 200 and executed == [("pool-put", 5)], r.text
                executed.clear()
                # mcp-read holds no REST mutation rights
                for method, path in [("PUT", "/api/pools/5"), ("POST", "/api/pools")]:
                    r = await c.request(method, path, headers={"authorization": header_for("sekrit-read")}, json={})
                    assert r.status_code == 403 and r.json()["detail"]["error"] == "agent_scope_denied", r.text
                assert executed == []
                # no token at all: refused before anything runs
                r = await c.post("/mcp/", content=json.dumps(rpc("initialize", {})))
                assert r.status_code == 401, r.text
    asyncio.run(go())


def test_official_sdk_client_reaches_tools_call(monkeypatch, tmp_path):
    """Real calls through the official SDK client (lead ruling 2026-12-10 admitting exactly
    notifications/initialized): initialize completes, tools/list answers, an allowed tool call reaches
    its handler, and the refused write-shaped tool never executes behind the client."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    app, m, executed, dash_calls = make_app(monkeypatch, tmp_path)

    async def go():
        async with m.session_manager.run():
            headers = {"authorization": header_for("sekrit-read")}
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1",
                                   headers=headers, timeout=10) as http:
                async with streamable_http_client("http://127.0.0.1/mcp/", http_client=http) as (read, write, _sid):
                    async with ClientSession(read, write) as s:
                        await s.initialize()
                        names = {t.name for t in (await s.list_tools()).tools}
                        assert ALLOWED <= names
                        res = await s.call_tool("kura_dashboards", {})
                        assert not res.isError, res
                        assert "compute_cards" in dash_calls
                        try:
                            res = await s.call_tool("kura_pool_create", {"names": ["x"]})
                            assert res.isError, res
                        except Exception as exc:   # an HTTP 403 surfaces as a client error
                            assert "403" in str(exc) or "Forbidden" in str(exc), exc
                        assert executed == []
    try:
        asyncio.run(go())
    except BaseException:   # the denied call kills the SDK post_writer; it surfaces at session exit
        pass
    assert "compute_cards" in dash_calls and executed == []
