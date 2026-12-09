"""Agent tokens are confined by note class at the shared command boundary.

Synthetic handlers only: a refused command must never reach its body. The
stubbed get_current_user mirrors the real contract in api/auth.py — it sets
request.state.kura_authenticated_token_note from the token row it validated.
"""
import types
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import access

AGENT_NOTE = "agent nodeb-muse (kuralead 2026-12-09) kura-api"
NOTES = {
    "Token agent-ok": AGENT_NOTE,
    "Token agent-unknown": "agent x (kuralead 2026-12-09) mystery",
    "Token agent-malformed": "agent broken",
    "Token agent-legacy": "agent kuralead (kuralead 2026-11-28)",
    "Token human": "local human login",
    "Token plain": "some old token",
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("KURA_API_KEY", "synthetic-machine-key")
    monkeypatch.setenv("KURA_API_KEY_ENFORCE", "enforce")

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(access, "async_session", session)

    async def user(request, db):
        header = request.headers.get("authorization")
        if header not in NOTES:
            raise HTTPException(401, "invalid token")
        request.state.kura_authenticated_token_note = NOTES[header]
        return types.SimpleNamespace(name="seat", user_id=7)

    monkeypatch.setattr(access, "get_current_user", user)
    app = FastAPI()
    app.add_middleware(access.CommandAuthMiddleware)
    events = []

    def handler(name):
        async def h():
            events.append(name)
            return {"ok": True}
        return h

    app.add_api_route("/api/pools/{pool_id}", handler("pool-put"), methods=["PUT"])
    app.add_api_route("/api/pools", handler("pool-post"), methods=["POST"])
    app.add_api_route("/api/posts/tag-remove-bulk", handler("tag-remove-bulk"), methods=["PUT"])
    app.add_api_route("/api/post/{post_id}", handler("post-patch"), methods=["PATCH"])
    app.add_api_route("/api/tag/{tag_name}", handler("tag-patch"), methods=["PATCH"])
    app.add_api_route("/api/age/answers", handler("age-answer"), methods=["POST"])
    app.add_api_route("/api/lora/approvals/use", handler("lora-approve"), methods=["POST"])
    app.add_api_route("/api/tasks/dispatch", handler("tasks"), methods=["POST"])
    app.add_api_route("/api/pools/{pool_id}", handler("pool-delete"), methods=["DELETE"])
    app.add_api_route("/api/auth/whoami", handler("whoami"), methods=["GET"])
    return TestClient(app), events


def test_agent_kura_api_purpose_reaches_its_allowlist(client):
    c, events = client
    h = {"authorization": "Token agent-ok"}
    assert c.put("/api/pools/12424", headers=h, json={}).status_code == 200
    assert c.post("/api/pools", headers=h, json={}).status_code == 200
    assert c.put("/api/posts/tag-remove-bulk", headers=h, json={}).status_code == 200
    assert c.patch("/api/post/42", headers=h, json={}).status_code == 200
    assert c.patch("/api/tag/pig", headers=h, json={}).status_code == 200
    assert events == ["pool-put", "pool-post", "tag-remove-bulk", "post-patch", "tag-patch"]


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/age/answers"),
    ("POST", "/api/lora/approvals/use"),
    ("POST", "/api/tasks/dispatch"),
    ("DELETE", "/api/pools/12424"),
])
def test_agent_token_is_refused_outside_its_purpose(client, method, path):
    c, events = client
    r = c.request(method, path, headers={"authorization": "Token agent-ok"}, json={})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "agent_scope_denied"
    assert events == []


@pytest.mark.parametrize("header", ["Token agent-unknown", "Token agent-malformed"])
def test_unknown_or_malformed_purpose_has_no_mutations(client, header):
    c, events = client
    assert c.put("/api/pools/1", headers={"authorization": header}, json={}).status_code == 403
    assert events == []


def test_agent_reads_and_whoami_stay_open(client):
    c, _ = client
    # Reads never reach the middleware's auth branch; whoami is how the web
    # ingress verifies the token, so it must answer for agent tokens too.
    assert c.get("/api/auth/whoami", headers={"authorization": "Token agent-ok"}).status_code == 200


def test_human_and_plain_tokens_are_not_confined(client):
    c, events = client
    for header in ("Token human", "Token plain"):
        assert c.post("/api/age/answers", headers={"authorization": header}, json={}).status_code == 200
    assert events == ["age-answer", "age-answer"]


def test_legacy_purpose_less_agent_keeps_previous_rights(client):
    # Tokens issued before scoped purposes existed pass this boundary as before;
    # the real human-only surfaces still refuse them by their own note checks.
    c, events = client
    h = {"authorization": "Token agent-legacy"}
    assert c.put("/api/pools/1", headers=h, json={}).status_code == 200
    assert c.post("/api/age/answers", headers=h, json={}).status_code == 200
    assert events == ["pool-put", "age-answer"]
    assert access.is_legacy_agent("agent kuralead (kuralead 2026-11-28)")
    assert not access.is_legacy_agent(AGENT_NOTE)
    assert not access.is_legacy_agent("agent broken")


def test_machine_key_path_is_unchanged(client):
    c, events = client
    assert c.post("/api/age/answers", headers={"x-api-key": "synthetic-machine-key"}, json={}).status_code == 200
    assert events == ["age-answer"]


@pytest.mark.parametrize("note,expected", [
    (AGENT_NOTE, "kura-api"),
    ("agent broken", None),
    ("agent x (y 2026-01-01) UPPERCASE", None),
    ("agent x (y 2026-01-01) two words", None),
    ("local human login", None),
    (None, None),
])
def test_parse_purpose(note, expected):
    assert access.parse_purpose(note) == expected


def test_agent_allowed_pure_rules():
    assert access.agent_allowed(AGENT_NOTE, "GET", "/api/anything")
    assert access.agent_allowed(AGENT_NOTE, "PUT", "/api/pools/1/order")
    assert not access.agent_allowed(AGENT_NOTE, "PUT", "/api/pools-archive/1")
    assert not access.agent_allowed(AGENT_NOTE, "DELETE", "/api/tag/pig")
    assert access.agent_allowed("local human login", "DELETE", "/api/tag/pig")
    assert access.agent_allowed(None, "DELETE", "/api/tag/pig")


def test_script_note_roundtrips_through_the_gate():
    from scripts import agent_token as s
    note = s.build_note("nodeb-muse", "kuralead", "kura-api", "2026-12-09")
    assert note == AGENT_NOTE
    assert access.parse_purpose(note) == "kura-api"
    assert s._purpose_of(note) == "kura-api"
    assert s._purpose_of("agent kuralead (kuralead 2026-11-28)") == "legacy"
