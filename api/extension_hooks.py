"""Optional, separately versioned source extensions installed by compose_extensions.

No implementation is imported by core at module load. An absent extension is a
normal core-only configuration; a present but broken extension fails startup.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
# an extension's id is its own; core knows none of them by name
EXTENSION_ID = re.compile(r'[a-z][a-z0-9_]{0,31}')


class ExtensionIntegrityError(RuntimeError):
    """The installed source overlay differs from its recorded composition."""


@lru_cache(maxsize=1)
def installed() -> dict[str, dict]:
    state_path = _ROOT / '.kura-extensions.json'
    if not state_path.exists():
        return {}
    state = json.loads(state_path.read_text())
    if state.get('schema') != 1:
        raise ExtensionIntegrityError('unsupported extension installation state')
    result = {}
    for ext in state['extensions']:
        name = ext['id']
        if not EXTENSION_ID.fullmatch(name) or name in result:
            raise ExtensionIntegrityError('invalid extension installation state')
        for relative, expected in ext['files'].items():
            target = _ROOT / relative
            if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(_ROOT):
                raise ExtensionIntegrityError(f'invalid installed extension file: {relative}')
            if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                raise ExtensionIntegrityError(f'extension file changed; compose from its source repository: {relative}')
        result[name] = ext
    return result


@lru_cache(maxsize=2)
def load(name: str):
    if name not in installed():
        return None
    # A broken installed extension must not silently disappear. Only absence is optional.
    return importlib.import_module(f'api.optional.{name}')


def include_routers(app, *, machine_gate) -> list[str]:
    loaded = []
    for name in installed():
        module = load(name)
        module.include_routers(app, machine_gate=machine_gate)
        loaded.append(name)
    return loaded


def assert_composed_as_pinned() -> None:
    """Refuse when the installed extensions are not the set this core release pins.

    The pin file is this deployment's own (the public tree has none): without it there is
    nothing to compare, and whatever is installed, possibly nothing, is the install. With it,
    a checkout pulled but not yet recomposed is the stale case this refuses.
    """
    pins_path = _ROOT / 'release/extension_sources.json'
    have = {name: ext['commit'] for name, ext in installed().items()}
    if not pins_path.exists():
        return
    want = {name: pin['commit'] for name, pin in json.loads(pins_path.read_text())['extensions'].items()}
    if have != want:
        raise ExtensionIntegrityError(f'installed extensions {have} are not the pinned set {want}; compose')


def require(name: str):
    from fastapi import HTTPException  # this module also serves the tagger, which has no fastapi

    module = load(name)
    if module is None:
        raise HTTPException(501, detail=f'{name} extension is not installed')
    return module


async def annotate_pools(db, pool_ids) -> dict[int, dict[str, dict]]:
    """What the installed extensions know about these pools: {pool_id: {extension id: data}}.

    An extension contributes by defining `annotate_pools(db, pool_ids) -> {pool_id: dict}`
    in its module. A `domain` in its data names the site a pool came from, for an
    extension that knows it better than the pool's own source URL does.
    """
    out: dict[int, dict[str, dict]] = {}
    if not pool_ids:
        return out
    for name in installed():
        hook = getattr(load(name), 'annotate_pools', None)
        if hook is None:
            continue
        for pool_id, data in (await hook(db, list(pool_ids))).items():
            if data:
                out.setdefault(pool_id, {})[name] = data
    return out


async def annotate_tag_links(db, links) -> dict[int, dict[str, dict]]:
    """What the installed extensions know about these artist links: {link_id: {extension id: data}}.

    `links` are {id, pool_id, url} dicts; an extension contributes by defining
    `annotate_tag_links(db, links) -> {link_id: dict}`.
    """
    out: dict[int, dict[str, dict]] = {}
    if not links:
        return out
    for name in installed():
        hook = getattr(load(name), 'annotate_tag_links', None)
        if hook is None:
            continue
        for link_id, data in (await hook(db, list(links))).items():
            if data:
                out.setdefault(link_id, {})[name] = data
    return out


class ExtensionMcpError(RuntimeError):
    """An installed extension's MCP tools failed to register (the server does not start without them)."""


def mcp_tools(mcp) -> list[str]:
    """Let installed extensions add tools to Kura's MCP server (/mcp).

    An extension contributes by defining `mcp_tools(mcp)` in api/optional/<name>.py, which registers its tools with
    `@mcp.tool()`; the tools are a thin layer over the extension's API (the MCP never goes around the API). With no
    extension installed /mcp offers exactly the core tools. A failure names the extension and stops the start-up
    (kura-cc-tagger 2026-11-30: never skipped silently), like a broken router does.
    """
    added = []
    for name in installed():
        hook = getattr(load(name), 'mcp_tools', None)
        if hook is None:
            continue
        try:
            hook(mcp)
        except Exception as exc:
            raise ExtensionMcpError(f'{name}: its MCP tools failed to register: {type(exc).__name__}: {exc}') from exc
        added.append(name)
    return added


async def status_cards(db) -> list[dict]:
    """The cards installed extensions add to the pipeline status page.

    Each is {title, stats: [{label, value, color?}]}, from an extension's
    `status_cards(db)`; core renders them without knowing what they count.
    """
    cards: list[dict] = []
    for name in installed():
        hook = getattr(load(name), 'status_cards', None)
        if hook is not None:
            cards += [{**card, 'extension': name} for card in await hook(db)]
    return cards


def dashboard_summaries() -> dict:
    """The /dashboards index cards installed extensions answer (docs/notes/dashboards-unification.md (1): core asks,
    the extension answers). An extension defines `dashboard_summary()` — async, opening its own session, returning
    {state, line, alarms} like core's summaries — and its card is keyed `ext:<name>`, the key the web's catalogue gives
    the extension's page. No hook, no card.
    """
    out = {}
    for name in installed():
        hook = getattr(load(name), 'dashboard_summary', None)
        if hook is not None:
            out[f"ext:{name}"] = hook
    return out


_LEVELS = {"info", "error"}


async def activity(db, since, now) -> list[dict]:
    """Events installed extensions report for (since, now], for the web's notifications.

    An extension contributes by defining `activity(db, since, now)` returning dicts with
    `key` (stable, so a repeated window is not shown twice), `level` (info|error), `text`
    and optionally `href`; core shows them without knowing what they are about.
    """
    events: list[dict] = []
    for name in installed():
        hook = getattr(load(name), 'activity', None)
        if hook is None:
            continue
        for event in await hook(db, since, now):
            if event.get('level') not in _LEVELS or not event.get('key') or not event.get('text'):
                raise RuntimeError(f'{name}: an activity event needs key, text and level info|error')
            events.append({'href': None, **event, 'kind': 'extension', 'extension': name,
                           'key': f"{name}:{event['key']}"})
    return events


def annotated_domain(annotations: dict[str, dict]) -> str | None:
    """The domain an extension named for a pool, if one did."""
    return next((data['domain'] for data in annotations.values() if data.get('domain')), None)


def versions() -> dict[str, dict]:
    return {name: {key: ext[key] for key in ('version', 'commit')}
            for name, ext in installed().items()}
