"""Kura's library on the MCP (/mcp): search posts, read a post, tags, pools — and make a pool or add to one (#178,
docs/notes/kura-mcp-tools.md).

Each tool is a thin layer over the Kura API (never around it): it calls the local API with the caller's own token —
the one /mcp already required (api/mcp_auth.py) — so what an agent may see and what it writes are its own, recorded
under its name. No machine key. Answers are summarised JSON, one call ≤ 20 KB."""
from __future__ import annotations

import json
import os
from typing import Annotated, Any

from mcp.server.fastmcp import Context
from pydantic import Field

API = os.environ.get("KURA_MCP_API", "http://127.0.0.1:8001")
MAX_TAGS_PER_CATEGORY = 8

Page40 = Annotated[int, Field(ge=1, le=40)]
Offset = Annotated[int, Field(ge=0)]


class ToolRefused(Exception):
    pass


def _auth(ctx) -> str:
    try:
        value = ctx.request_context.request.headers.get("authorization")
    except Exception:  # noqa: BLE001 - no HTTP request behind this call
        value = None
    if not value:
        raise ToolRefused("this tool acts with the caller's Kura token; call it through /mcp with Authorization")
    return value


async def _call(ctx, method: str, path: str, *, params: dict | None = None, body: dict | None = None,
                client=None) -> Any:
    import httpx
    headers = {"Authorization": _auth(ctx), "Accept": "application/json"}
    own = client is None
    client = client or httpx.AsyncClient(base_url=API, timeout=30)
    try:
        r = await client.request(method, path, params=params, json=body, headers=headers)
    finally:
        if own:
            await client.aclose()
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:300]
        return {"error": r.status_code, "detail": detail}
    return r.json()


async def call(ctx, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Any:
    """For extensions' MCP tools: the Kura API with the caller's own token (an error answers {"error": status, "detail"})."""
    return await _call(ctx, method, path, params=params, body=body)


def _tags(tags: list[dict]) -> dict[str, list[str]]:
    by: dict[str, list[str]] = {}
    for t in sorted(tags or [], key=lambda t: -(t.get("usages") or 0)):
        names = t.get("names") or []
        if names:
            by.setdefault(t.get("category") or "default", []).append(names[0])
    return {c: v[:MAX_TAGS_PER_CATEGORY] for c, v in by.items()}


def _post_row(p: dict) -> dict:
    return {"id": p.get("id"), "type": p.get("type"), "mime": p.get("mimeType"),
            "size": [p.get("canvasWidth"), p.get("canvasHeight")], "tags": _tags(p.get("tags") or []),
            "pools": [{"id": x.get("id"), "name": (x.get("names") or [x.get("name")])[0]} for x in (p.get("pools") or [])][:5],
            "thumbnail": p.get("thumbnailUrl")}


def _ids(posts) -> list:
    """A pool's posts: plain ids from /api/pool, or post objects."""
    return [p.get("id") if isinstance(p, dict) else p for p in posts or []]


def _dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)


# the calls, without the MCP decorator, so tests drive them with a fake API
async def search_posts(ctx, query: str = "", limit: int = 20, offset: int = 0, client=None) -> dict:
    d = await _call(ctx, "GET", "/api/posts", params={"query": query, "limit": limit, "offset": offset}, client=client)
    if "error" in d:
        return d
    return {"total": d.get("total"), "offset": offset, "posts": [_post_row(p) for p in d.get("results", [])]}


async def post(ctx, post_id: int, client=None) -> dict:
    d = await _call(ctx, "GET", f"/api/post/{post_id}", client=client)
    if "error" in d:
        return d
    tags: dict[str, list[dict]] = {}
    for t in d.get("tags") or []:
        tags.setdefault(t.get("category") or "default", []).append(
            {"name": (t.get("names") or ["?"])[0], **({"origin": t["origin"]} if t.get("origin") else {})})
    return {**_post_row(d), "tags": tags, "source": d.get("source"), "created": d.get("creationTime")}


async def tags(ctx, query: str = "", category: str = "", limit: int = 30, client=None) -> dict:
    d = await _call(ctx, "GET", "/api/tags", params={"query": query, "category": category, "limit": max(limit, 51),
                                                    "thumbnails": "false"}, client=client)
    if isinstance(d, dict) and "error" in d:
        return d
    rows = d.get("results", d) if isinstance(d, dict) else d
    return {"total": d.get("total") if isinstance(d, dict) else len(rows),
            "tags": [{"name": (t.get("names") or ["?"])[0], "aliases": (t.get("names") or [])[1:],
                      "category": t.get("category"), "usages": t.get("usages")} for t in rows[:limit]]}


async def pools(ctx, query: str = "", limit: int = 20, offset: int = 0, client=None) -> dict:
    d = await _call(ctx, "GET", "/api/pools", params={"query": query, "limit": limit, "offset": offset}, client=client)
    if "error" in d:
        return d
    return {"total": d.get("total"), "offset": offset,
            "pools": [{"id": p.get("id"), "name": p.get("name"), "posts": p.get("postCount"), "domain": p.get("domain")}
                      for p in d.get("results", [])]}


async def pool_read(ctx, pool: str, posts_limit: int = 200, client=None) -> dict:
    d = await _call(ctx, "GET", f"/api/pool/{pool}", client=client)
    if "error" in d:
        return d
    ids = _ids(d.get("posts"))
    return {"id": d.get("id"), "names": d.get("names"), "version": d.get("version"), "post_count": len(ids),
            "post_ids": ids[:posts_limit], "more": max(0, len(ids) - posts_limit)}


async def pool_create(ctx, names: list[str], post_ids: list[int] | None = None, client=None) -> dict:
    d = await _call(ctx, "POST", "/api/pool", body={"names": names, "posts": post_ids or []}, client=client)
    if "error" in d:
        return d
    return {"id": d.get("id"), "version": d.get("version"), "post_count": len(_ids(d.get("posts")))}


async def pool_add(ctx, pool: str, post_ids: list[int], client=None) -> dict:
    cur = await _call(ctx, "GET", f"/api/pool/{pool}", client=client)
    if "error" in cur:
        return cur
    have = _ids(cur.get("posts"))
    new = [i for i in dict.fromkeys(post_ids) if i not in set(have)]
    if not new:
        return {"id": cur.get("id"), "added": 0, "already": len(post_ids), "version": cur.get("version")}
    d = await _call(ctx, "PUT", f"/api/pool/{cur.get('id')}", body={"version": cur.get("version"), "posts": have + new},
                    client=client)
    if "error" in d:
        return d          # 409: someone changed the pool meanwhile — read it again and retry
    return {"id": d.get("id"), "added": len(new), "already": len(post_ids) - len(new), "version": d.get("version")}


def register(mcp) -> None:
    @mcp.tool()
    async def kura_search_posts(ctx: Context, query: str = "", limit: Page40 = 20, offset: Offset = 0) -> str:
        """Kura の画像を検索 (検索欄と同じ書き方: タグ、-除外、pool:ID など)。id・種類・主なタグ (分類ごと)・pool・サムネイル。"""
        return _dumps(await search_posts(ctx, query, limit, offset))

    @mcp.tool()
    async def kura_post(ctx: Context, post_id: int) -> str:
        """1 枚の詳細: 分類ごとのタグと出どころ (人/タガー/作者/不明)・pool・元 URL。"""
        return _dumps(await post(ctx, post_id))

    @mcp.tool()
    async def kura_tags(ctx: Context, query: str = "", category: str = "",
                        limit: Annotated[int, Field(ge=1, le=60)] = 30) -> str:
        """タグを探す (名前の一部、分類で絞る): 名前・別名・分類・使用数。"""
        return _dumps(await tags(ctx, query, category, limit))

    @mcp.tool()
    async def kura_pools(ctx: Context, query: str = "", limit: Page40 = 20, offset: Offset = 0) -> str:
        """pool を探す (名前・タグ): id・名前・枚数・出どころ。"""
        return _dumps(await pools(ctx, query, limit, offset))

    @mcp.tool()
    async def kura_pool(ctx: Context, pool: str, posts_limit: Annotated[int, Field(ge=1, le=200)] = 200) -> str:
        """pool の中身: 名前・version・post id の並び (先頭から posts_limit 枚)。pool は id か名前。"""
        return _dumps(await pool_read(ctx, pool, posts_limit))

    @mcp.tool()
    async def kura_pool_create(ctx: Context, names: Annotated[list[str], Field(min_length=1)],
                               post_ids: list[int] | None = None) -> str:
        """pool を作る (あなたの名前と権限で記録される)。"""
        return _dumps(await pool_create(ctx, names, post_ids))

    @mcp.tool()
    async def kura_pool_add(ctx: Context, pool: str, post_ids: Annotated[list[int], Field(min_length=1, max_length=500)]) -> str:
        """pool の末尾に post を足す (既に居る物は数えるだけ)。409 は他の人が同時に変えた — 読み直して再試行。"""
        return _dumps(await pool_add(ctx, pool, post_ids))
