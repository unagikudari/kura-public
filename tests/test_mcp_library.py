"""The library tools on /mcp (#178): each calls the Kura API with the caller's own Authorization — never without one,
never a machine key — and answers compact JSON; pool_add appends only the new posts under the pool's version."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from api import mcp_library as lib

TOKEN = "Token YWdlbnQ6c2VjcmV0"


def ctx(auth=TOKEN):
    headers = {"authorization": auth} if auth else {}
    return SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers=headers)))


def fake_api(seen):
    pool = {"id": 7, "names": ["work"], "version": 3, "posts": [1, 2]}       # /api/pool answers plain ids

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, req.headers.get("authorization"), req.headers.get("x-kura-key"),
                     json.loads(req.content) if req.content else None))
        if req.url.path == "/api/posts":
            return httpx.Response(200, json={"total": 1, "results": [{"id": 5, "type": "image", "mimeType": "image/png",
                "canvasWidth": 10, "canvasHeight": 20, "thumbnailUrl": "/t/5", "pools": [{"id": 7, "names": ["work"]}],
                "tags": [{"names": ["1girl"], "category": "general", "usages": 9},
                         {"names": ["smile"], "category": "general", "usages": 3}]}]})
        if req.url.path == "/api/pool/7" and req.method == "GET":
            return httpx.Response(200, json=pool)
        if req.url.path == "/api/pool/7" and req.method == "PUT":
            body = json.loads(req.content)
            if body["version"] != pool["version"]:
                return httpx.Response(409, json={"detail": {"name": "OptimisticLockError"}})
            pool.update(version=pool["version"] + 1, posts=list(body["posts"]))
            return httpx.Response(200, json=pool)
        return httpx.Response(404, json={"detail": "nope"})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://kura")


def test_tools_carry_the_callers_token_and_answer_compact():
    seen = []

    async def go():
        async with fake_api(seen) as c:
            found = await lib.search_posts(ctx(), "1girl", 20, 0, client=c)
            assert found == {"total": 1, "offset": 0, "posts": [{"id": 5, "type": "image", "mime": "image/png",
                "size": [10, 20], "tags": {"general": ["1girl", "smile"]}, "pools": [{"id": 7, "name": "work"}],
                "thumbnail": "/t/5"}]}
            out = await lib.pool_add(ctx(), "7", [2, 3, 3, 4], client=c)
            assert out == {"id": 7, "added": 2, "already": 2, "version": 4}
            assert (await lib.pool_read(ctx(), "7", 2, client=c))["post_ids"] == [1, 2]
            missing = await lib.pool_read(ctx(), "99", client=c)
            assert missing["error"] == 404
    asyncio.run(go())
    assert all(auth == TOKEN and key is None for _, _, auth, key, _ in seen), seen
    put = [b for m, p, _, _, b in seen if m == "PUT"][0]
    assert put == {"version": 3, "posts": [1, 2, 3, 4]}


def test_no_token_no_call():
    with pytest.raises(lib.ToolRefused):
        asyncio.run(lib.search_posts(ctx(None), "x"))


def test_every_tool_runs_through_the_mcp_server():
    """A tool's parameter must not shadow the function it calls (kura_pool's `pool` did, 1.511.0)."""
    from mcp.server.fastmcp import FastMCP
    m = FastMCP("t")
    lib.register(m)
    seen = []
    calls = {"kura_pool": {"pool": "7", "posts_limit": 2}, "kura_pool_add": {"pool": "7", "post_ids": [9]},
             "kura_search_posts": {"query": "x"}, "kura_tags": {"query": "x"}, "kura_pools": {},
             "kura_post": {"post_id": 5}, "kura_pool_create": {"names": ["n"]}}

    async def go():
        import api.mcp_library as L
        async with fake_api(seen) as c:
            orig = L._call
            async def via_fake(ctx_, method, path, **kw):
                kw["client"] = c
                return await orig(ctx_, method, path, **kw)
            L._call = via_fake
            try:
                from unittest.mock import patch
                with patch.object(L, "_auth", lambda ctx_: TOKEN):
                    for name, args in calls.items():
                        out = await m.call_tool(name, args)
                        text = out[0][0].text if isinstance(out, tuple) else out[0].text
                        assert "Error executing" not in text and not text.startswith("Error"), (name, text)
            finally:
                L._call = orig
    asyncio.run(go())
