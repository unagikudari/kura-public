"""/mcp without extensions offers exactly the core tools (kura-cc-tagger 11-30: an extension hook must not change a
core-only installation). The server module is reloaded with no extension installed, so this holds on a composed node too."""
import asyncio
import importlib

CORE = {'tagger_lifecycle', 'tagger_fleet', 'tagger_releases', 'kura_whats_happening',
        'kura_search_posts', 'kura_post', 'kura_tags', 'kura_pools', 'kura_pool', 'kura_pool_create', 'kura_pool_add',
        # dashboard information, read-only (land acceptance 2026-12-10, api/mcp_dashboard.py)
        'kura_dashboards', 'kura_slow_queries', 'kura_tasks', 'kura_task', 'kura_grab_sources', 'kura_grab_needs_fix'}


def test_core_only_mcp_tools(monkeypatch):
    from api import extension_hooks
    from api.routers import mcp_server
    monkeypatch.setattr(extension_hooks, 'installed', lambda: {})
    try:
        m = importlib.reload(mcp_server)
        assert {t.name for t in asyncio.run(m.mcp.list_tools())} == CORE and m.EXTENSION_TOOLS == []
    finally:
        monkeypatch.undo()
        importlib.reload(mcp_server)
