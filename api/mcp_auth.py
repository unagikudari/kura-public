"""Per-request Kura identity for internal MCP adapters; no caller-owned owner IDs.

The read-only purpose mcp-read (2026-12-10) is confined here, on top of the
command boundary's endpoint admission (api/access.py): initialize (with its
initialized notification), tools/list and tools/call of the four read-only
dashboard tools — nothing else. Every
other JSON-RPC method or tool, a batch containing one, and a body that does
not parse are refused before the app runs, so a refused call never executes.
Tokens of any other class keep the previous behaviour.
"""
import json
import logging
import time
from starlette.requests import Request
from starlette.responses import JSONResponse
from api.access import parse_purpose
from api.auth import _parse_token_header, _usable_token
from api.db.session import async_session


async def identity(scope):
    try:creds=await _parse_token_header(Request(scope))
    except (ValueError,UnicodeError):return None
    if creds is None:return None
    username,token=creds
    async with async_session() as db:
        row=(await db.execute(_usable_token(token))).scalar_one_or_none()
        if row is not None and row.user.name==username:return row.user.user_id,parse_purpose(row.note)
    return None


async def caller(scope):
    """(user_id, name, purpose) of the token's user, or None. The name is the token's own, which identity() just
    verified; purpose is the token note's purpose word (api/access.parse_purpose), or None for a token whose note
    names no purpose."""
    got=await identity(scope)
    if got is None:return None
    owner,purpose=got
    creds=await _parse_token_header(Request(scope))
    return owner,creds[0],purpose


AUDIT=logging.getLogger('kura.mcp.audit')
if not AUDIT.handlers:          # its own line in the journal, whatever the root logger's level (WARNING by default)
    _h=logging.StreamHandler();_h.setFormatter(logging.Formatter('kura.mcp.audit %(message)s'))
    AUDIT.addHandler(_h);AUDIT.setLevel(logging.INFO);AUDIT.propagate=False
AUDIT_BODY_MAX=1<<20      # a JSON-RPC call is small; a larger body is passed through and audited without its tool


def calls(body):
    """[(method, tool or None)] of a JSON-RPC request or batch; [] when it is not JSON-RPC."""
    try:msg=json.loads(body)
    except (ValueError,UnicodeError):return []
    out=[]
    for m in (msg if isinstance(msg,list) else [msg]):
        if isinstance(m,dict) and isinstance(m.get('method'),str):
            params=m.get('params') if isinstance(m.get('params'),dict) else {}
            name=params.get('name') if m['method']=='tools/call' and isinstance(params.get('name'),str) else None
            out.append((m['method'][:60],name[:80] if name else None))
    return out


# The mcp-read purpose (2026-12-10) may send only the handshake and the four
# read-only dashboard tools. The allowlist is deny-by-default: any other
# method or tool, a batch containing one, or an unparseable body is refused.
# notifications/initialized is the one notification admitted (lead ruling
# 2026-12-10): it completes the initialize handshake and executes no tool —
# official SDK clients cannot proceed without it. Every other notification
# stays refused.
MCP_READ_PURPOSE="mcp-read"
MCP_READ_METHODS=frozenset({"initialize","notifications/initialized","tools/list"})
MCP_READ_TOOLS=frozenset({"kura_dashboards","kura_slow_queries","kura_tasks","kura_task","kura_grab_sources","kura_grab_needs_fix"})


def _rpc_allowed(body):
    """True iff every JSON-RPC message in body is one the mcp-read purpose may send."""
    try:msg=json.loads(body)
    except (ValueError,UnicodeError):return False
    msgs=msg if isinstance(msg,list) else [msg]
    if not msgs:return False
    for m in msgs:
        if not isinstance(m,dict):return False
        method=m.get('method')
        if method in MCP_READ_METHODS:continue
        if method=="tools/call":
            params=m.get('params')
            if isinstance(params,dict) and params.get('name') in MCP_READ_TOOLS:continue
        return False
    return True


def audit(**fields):
    """#179 (the lead 12-07): every MCP call says who called which tool — one JSON line, no arguments."""
    AUDIT.info(json.dumps(fields,ensure_ascii=False,separators=(',',':')))


class TokenAuthMiddleware:
    """Internal Token authentication, not an OAuth/public connector implementation."""
    def __init__(self,app):
        self._app=app

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self._app(scope,receive,send)
        try:who=await caller(scope)
        except Exception as exc:
            logging.getLogger(__name__).warning('MCP authentication unavailable: %s',type(exc).__name__)
            return await JSONResponse({'detail':{'error':'authentication_unavailable','fix':'認証サービスの復旧後に再接続してください。'}},status_code=503)(scope,receive,send)
        if who is None:
            audit(agent=None,path=scope.get('path'),status=401)
            response=JSONResponse({'detail':{'error':'missing_or_invalid_authorization','fix':'有効なKura利用者トークンをAuthorizationヘッダーで指定してください。'}},status_code=401)
            return await response(scope,receive,send)
        # Replace caller state with a new per-request mapping; no process-global
        # identity or connection/session owner cache.
        owner,name,purpose=who
        scope={**scope,'state':{**scope.get('state',{}),'kura_owner_id':owner}}
        # read the request once (small JSON-RPC), audit its tool, and hand the same bytes to the app
        t0=time.monotonic()
        chunks,size,more=[],0,True
        while more:
            message=await receive()
            if message['type']!='http.request':
                break
            chunks.append(message.get('body',b''));size+=len(chunks[-1]);more=message.get('more_body',False)
        body=b''.join(chunks)
        if purpose==MCP_READ_PURPOSE and not _rpc_allowed(body):
            # Refused before the app runs: no handler executes. The mount's
            # slash redirect (307/308) is issued by the outer router and grants
            # nothing by itself; this gate decides again at the final hop.
            for method,tool in (calls(body) if size<=AUDIT_BODY_MAX else []) or [(None,None)]:
                audit(agent=name,method=method,tool=tool,status=403,
                      ms=round((time.monotonic()-t0)*1000),path=scope.get('path'))
            return await JSONResponse({'detail':{'error':'mcp_read_scope_denied','fix':'このトークンの目的 (mcp-read) で許可されるのは initialize・tools/list・許可された6本の read-only tool の tools/call だけです。'}},status_code=403)(scope,receive,send)
        sent=False

        async def replay():
            nonlocal sent
            if not sent:
                sent=True
                return {'type':'http.request','body':body,'more_body':False}
            return await receive()
        status={'code':None}

        async def watch(message):
            if message['type']=='http.response.start':status['code']=message['status']
            await send(message)
        try:
            return await self._app(scope,replay,watch)
        finally:
            for method,tool in (calls(body) if size<=AUDIT_BODY_MAX else []) or [(None,None)]:
                audit(agent=name,method=method,tool=tool,status=status['code'],
                      ms=round((time.monotonic()-t0)*1000),path=scope.get('path'))
