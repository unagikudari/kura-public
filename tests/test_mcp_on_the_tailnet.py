"""#179 (the lead 12-07): the MCP is published on the tailnet ingress — /mcp/ and nothing else of the API —
behind each agent's existing token (no token: 401), and every call is audited with the agent and the tool."""
import asyncio
import json
import logging
import re
from pathlib import Path

from api import mcp_auth

ROOT = Path(__file__).resolve().parents[1]
EDGE = (ROOT / "web" / "ops" / "edge-nginx.conf").read_text()


def test_the_edge_publishes_the_api_only_at_mcp():
    blocks = re.findall(r"location\s+(\S+)\s*\{([^}]*)\}", EDGE)
    to_api = [path for path, body in blocks if "127.0.0.1:8001" in body]
    assert to_api == ["/mcp/"]
    assert "allow 100.64.0.0/10;" in EDGE and "deny all;" in EDGE          # tailnet only, as every path


def _run(app_mw, headers, body=b"", who=None, monkeypatch=None):
    async def fake_caller(scope):
        return who
    monkeypatch.setattr(mcp_auth, "caller", fake_caller)
    sent, seen = [], {}

    async def app(scope, receive, send):
        m = await receive()
        seen["body"] = m["body"]
        seen["owner"] = scope["state"]["kura_owner_id"]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(m):
        sent.append(m)
    scope = {"type": "http", "path": "/mcp/", "headers": headers, "method": "POST"}
    asyncio.run(mcp_auth.TokenAuthMiddleware(app)(scope, receive, send))
    return sent, seen


def test_no_token_is_401_and_audited(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="kura.mcp.audit")
    monkeypatch.setattr(mcp_auth.AUDIT, "propagate", True)
    sent, seen = _run(None, [], monkeypatch=monkeypatch)
    assert sent[0]["status"] == 401 and not seen
    assert json.loads(caplog.records[-1].getMessage()) == {"agent": None, "path": "/mcp/", "status": 401}


def test_a_tool_call_reaches_the_app_unchanged_and_is_audited_with_agent_and_tool(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="kura.mcp.audit")
    monkeypatch.setattr(mcp_auth.AUDIT, "propagate", True)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "kura_search_posts", "arguments": {"q": "secret-looking query"}}}).encode()
    sent, seen = _run(None, [(b"authorization", b"Token x")], body, who=(7, "agent-a"), monkeypatch=monkeypatch)
    assert seen == {"body": body, "owner": 7} and sent[0]["status"] == 200
    line = json.loads(caplog.records[-1].getMessage())
    assert line["agent"] == "agent-a" and line["method"] == "tools/call" and line["tool"] == "kura_search_posts"
    assert line["status"] == 200 and "secret-looking" not in caplog.records[-1].getMessage()   # never the arguments


def test_calls_reads_a_batch_and_ignores_what_is_not_json_rpc():
    batch = json.dumps([{"method": "initialize"}, {"method": "tools/call", "params": {"name": "kura_tags"}}])
    assert mcp_auth.calls(batch) == [("initialize", None), ("tools/call", "kura_tags")]
    assert mcp_auth.calls(b"not json") == []
