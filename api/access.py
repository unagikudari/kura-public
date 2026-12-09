"""Fail-closed authentication for every HTTP command, including extensions.

Loopback reads are the internal service interface. Published reads must pass
the authenticated web ingress; never publish port 8001 or the static backend.
MCP retains its own per-user identity checks in addition to this command gate.

Agent tokens (user_token rows whose note starts ``agent ``) are additionally
confined to the mutation allowlist of the purpose named at the end of the note,
e.g. ``agent nodeb-muse (kuralead 2026-12-09) kura-api``. Reads stay open to any
authenticated agent (the web ingress verifies tokens through
``GET /api/auth/whoami``); mutations outside the purpose are refused before the
handler runs. Human tokens (including ``local human login`` session tokens) and
the machine key are unaffected — human-only surfaces keep their own note checks
(age answers, LoRA approvals) on top of this boundary.
"""
import re

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from api import api_key
from api.auth import get_current_user
from api.db.session import async_session
from api.errors import KuraError

AGENT_NOTE_PREFIX = "agent "

# Mutation allowlist per agent purpose: (methods, path prefixes). A prefix
# matches the path itself or the path followed by '/'. Anything not listed —
# including every DELETE — is refused for agent tokens.
AGENT_MUTATION_ALLOWLIST: dict[str, tuple[tuple[frozenset[str], str], ...]] = {
    "kura-api": (
        (frozenset({"PUT"}), "/api/pools"),
        (frozenset({"POST"}), "/api/pools"),
        (frozenset({"PUT"}), "/api/posts/tag-remove-bulk"),
        (frozenset({"PUT"}), "/api/posts/tag-pin-bulk"),
        (frozenset({"PUT", "PATCH"}), "/api/post"),
        (frozenset({"PUT", "PATCH"}), "/api/tag"),
        (frozenset({"PATCH"}), "/api/tag-by-id"),
    ),
    # mcp-read (2026-12-10): admission to the MCP endpoint only — this entry
    # alone grants no tool call. api/mcp_auth.py confines the purpose to
    # initialize / tools/list / six read-only tools and refuses the rest.
    # The shared kura-api purpose deliberately gains no /mcp entry here.
    "mcp-read": (
        (frozenset({"POST"}), "/mcp"),
    ),
}

_PURPOSE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_AGENT_SHAPE_RE = re.compile(r"^agent \S+ \([^)]*\)(?: ([a-z0-9][a-z0-9-]*))?$")


def is_legacy_agent(note: str | None) -> bool:
    """Pre-purpose agent notes (``agent <seat> (<issuer> <date>)`` with nothing
    after the parenthesis), issued before this gate existed. They keep their
    previous rights at this boundary until rotated to a scoped token; the
    human-only surfaces still refuse them downstream by their own note checks.
    """
    return bool(note and _AGENT_SHAPE_RE.match(note) and note.rsplit(") ", 1)[-1] == note)


def parse_purpose(note: str | None) -> str | None:
    """The purpose word ending an agent note, or None when the note is malformed.

    Format: ``agent <seat> (<issuer> <date>) <purpose>``. A malformed agent note
    has no purpose and therefore no mutation rights (reads are unaffected).
    """
    if not note or not note.startswith(AGENT_NOTE_PREFIX):
        return None
    tail = note.rsplit(") ", 1)[-1].strip()
    return tail if _PURPOSE_RE.match(tail) else None


def _path_in(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def agent_allowed(note: str | None, method: str, path: str) -> bool:
    """Whether a command may proceed for the presented token's note class."""
    if not note or not note.startswith(AGENT_NOTE_PREFIX):
        return True
    if method in {"GET", "HEAD", "OPTIONS"}:
        return True
    if is_legacy_agent(note):
        return True
    rules = AGENT_MUTATION_ALLOWLIST.get(parse_purpose(note) or "")
    if not rules:
        return False
    return any(method in methods and _path_in(path, prefix)
               for methods, prefix in rules)


class CommandAuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope['type'] != 'http' or scope['method'] in {'GET', 'HEAD', 'OPTIONS'}
                or scope['path'] == '/api/auth/login'):
            return await self.app(scope, receive, send)
        request = Request(scope)
        if not api_key.key_matches(request.headers.get(api_key.HEADER_NAME)):
            try:
                async with async_session() as db:
                    user = await get_current_user(request, db)
                scope.setdefault('state', {})['kura_authenticated_user'] = user
            except (HTTPException, KuraError):
                return await JSONResponse({'detail': {
                    'error': 'authentication_required',
                    'fix': 'サインインするか、利用者トークンまたは機械用APIキーを指定してください。',
                }}, status_code=401)(scope, receive, send)
            note = getattr(request.state, 'kura_authenticated_token_note', None)
            if not agent_allowed(note, scope['method'], scope['path']):
                return await JSONResponse({'detail': {
                    'error': 'agent_scope_denied',
                    'fix': 'このagentトークンの目的の範囲外の操作です。必要な操作は発行者(noteの目的)に含めてください。',
                }}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)
