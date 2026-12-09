import * as env from '$app/env/private';
import { credential, SCREEN_HEADER, SESSION_COOKIE } from './access';
import { RETRY_DELAYS_MS, isConnectionFailure, isRefusedConnect, sleep } from './retry';
import type { RequestHandler } from '@sveltejs/kit';
import { messagesFor, resolveUiLocale, UI_LOCALE_COOKIE, type Messages } from '#lib/i18n/index.ts';

// Server-side auth proxy.
//
// The browser calls /m/<path> (same-origin, NO credentials in the page). This
// Shared by /api, /m and /data. Every read and command requires a verified
// session or explicit service credential, except the exact public updater GET.
// Secrets stay in server-side headers.
const INTERNAL = (env.INTERNAL_API_URL || 'http://127.0.0.1:8001').replace(/\/$/, '');
// Thumbnails go to workers of their own (#432, docs/notes/thumbnail-serving.md): a grid's 40–80 at once queued in
// front of every other request in the API's four. Only after the sign-in check below — that server is never
// published. When it is not listening (a node without it, a stop) the read goes to the API, and is not tried there
// again for THUMB_RETRY_MS.
const THUMB = (env.THUMB_API_URL || '').replace(/\/$/, '');
const THUMB_PATH = /^post\/\d+\/thumbnail$/;
const THUMB_RETRY_MS = 30_000;
let thumbDownUntil = 0;
// Every caller but a person's screen — tagger nodes, extension workers, agents' tokens, machine keys — goes to API workers of its
// own (#579, docs/notes/machine-workers.md): 12-07 19:18–21:18 the tagger fleet's 5 writes a second shared the four
// workers with the owner's screens, and every screen read waited. Not listening: the API serves it, and the proxy says
// so in its log (scripts/http_errors.py counts it; the health panel turns red), never mixing them silently.
const MACHINE = (env.MACHINE_API_URL || '').replace(/\/$/, '');
const MACHINE_RETRY_MS = 30_000;
let machineDownUntil = 0;

// kura-api gates the machine-gated extension routes behind a machine key (api/main.py
// `_MACHINE_GATE` -> api/auth.py require_api_key, enforce mode). It is attached HERE,
// server-side, for exactly the reason the session token is: the browser must never hold it.
// Measured 2026-09-16 — without it EVERY write to those routes through this proxy is a 401 that
// no amount of signing in can clear, because that gate is a router-level dependency
// and runs before token auth. The gate shipped in observe mode (kura d6dc51f), so
// the break only appeared when enforce was switched on.
const API_KEY = env.KURA_API_KEY || '';

// Request headers worth forwarding upstream (besides content-type/authorization).
// `range`/`if-*` let media GETs and conditional requests work through the proxy.
const FWD_REQ_HEADERS = ['range', 'accept', 'if-none-match', 'if-modified-since'];
// Response headers worth forwarding back so ranged/streamed media and downloads
// behave (the proxy used to drop everything but content-type).
const FWD_RESP_HEADERS = [
  'content-type', 'content-length', 'accept-ranges', 'content-range',
  'cache-control', 'content-disposition', 'etag', 'last-modified',
  'x-kura-head-inventory', 'x-kura-head-excluded-non-bundles',
];

// A rejected fetch does not establish whether the upstream applied a write.
// Only safe reads may be retried without an end-to-end idempotency contract.
// undici re-sends a request when the upstream answers an authentication challenge.
// Measured 2026-09-16 against a real server: 401 and 407 are the ONLY statuses that
// do this — 200/301/302/400/403/405/409/422/429/500/503 all pass a streamed body
// through untouched. A streamed body cannot be replayed, so that re-send fails with
// this exact cause and the real status never surfaces: the caller was told
// `upstream_result_unknown` ("it may have been submitted") for a request the upstream
// had in fact refused. Bodies stay streamed — replayability is what makes a lost
// write repeatable, and that is the property this proxy must not have — so the
// challenge is REPORTED, never retried.
//
// The string is undici's, not ours. An unrecognised failure falls through to the
// unchanged `transportFailure` path, so if undici rewords it the behaviour degrades
// to today's, never to a wrong claim; `tests/proxy-transport.test.mjs` drives a real
// 401 through this route so the reword shows up as a failing test.
function isUnreplayableAuthChallenge(err: unknown): boolean {
  const cause = (err as { cause?: { message?: string } } | undefined)?.cause;
  return cause?.message === 'expected non-null body source';
}

// An auth challenge is refusal, not an unknown outcome: kura-api's key gate and its
// token auth are both router-level dependencies, so they answer before any handler
// runs and nothing was applied.
function authChallenge(m: Messages): Response {
  return new Response(JSON.stringify({
    detail: {
      error: 'upstream_auth_rejected',
      fix: m.pages.proxy.authRejected,
    },
  }), { status: 401, headers: { 'content-type': 'application/json' } });
}

// The previous `catch {}` bound nothing and printed nothing. Diagnosing the 401
// above therefore took a reproduction from scratch, because the one process that
// had seen the error had thrown it away.
function logProxyFailure(method: string, path: string, err: unknown, retried: boolean): void {
  const e = err as { name?: string; message?: string; cause?: { code?: string; message?: string } } | undefined;
  const cause = e?.cause ? ` | cause: ${e.cause.code ?? e.cause.message ?? ''}` : '';
  console.error(`[m-proxy] ${method} /api/${path} upstream fetch failed`
    + `${retried ? ' (retry)' : ''}: ${e?.name ?? 'Error'}: ${e?.message ?? String(err)}${cause}`);
}

function transportFailure(m: Messages, safeRead: boolean, retried: boolean): Response {
  return new Response(JSON.stringify({
    detail: {
      error: safeRead ? 'upstream_response_unavailable' : 'upstream_result_unknown',
      context: { retried },
      fix: safeRead
        ? m.pages.proxy.responseUnavailable
        : m.pages.proxy.resultUnknown,
    },
  }), { status: 502, headers: { 'content-type': 'application/json' } });
}

const handler: RequestHandler = async ({ params, request, url, cookies }) => {
  const m = messagesFor(resolveUiLocale(cookies.get(UI_LOCALE_COOKIE), request.headers.get('accept-language')));
  const path = params.path ?? '';
  // Path-traversal guard: params.path is percent-decoded, and fetch() would
  // normalize `..` segments, letting `/m/%2e%2e/<route>` escape the `/api/`
  // prefix while still carrying the token. Reject any `..` segment.
  if (path.includes('..') || /[\\\x00-\x1f]/.test(path)) {
    return new Response('bad path', { status: 400 });
  }
  const media = url.pathname.startsWith('/data/');
  const rest = `/${media ? 'data' : 'api'}/${path.split('/').map(encodeURIComponent).join('/')}${url.search}`;
  const thumb = Boolean(THUMB) && !media && (request.method === 'GET' || request.method === 'HEAD') && THUMB_PATH.test(path)
    && Date.now() >= thumbDownUntil;
  let base = thumb ? THUMB : INTERNAL;
  let target = base + rest;

  const method = request.method;
  const login = !media && path === 'auth/login' && method === 'POST';
  // Credential-free updater artifact only. No wildcard, media alias, query,
  // mutation or service credential forwarding. Ingress remains tailnet-only.
  let updater = false;
  let identity;
  try { identity = (login || updater) ? null : await credential(request, cookies.get(SESSION_COOKIE)); }
  catch { return new Response(JSON.stringify({ detail: { error: 'authentication_unavailable', fix: m.pages.proxy.authUnavailable } }), { status: 503, headers: { 'content-type': 'application/json', 'cache-control': 'no-store' } }); }
  const machine = !thumb && Boolean(MACHINE) && Boolean(identity) && !identity?.session;
  if (machine && Date.now() >= machineDownUntil) { base = MACHINE; target = base + rest; }
  else if (machine) console.error(`[m-proxy] machine workers down: ${request.method} /api/${path} served by the API`);
  if (!login && !updater && !identity) {
    return new Response(JSON.stringify({ detail: m.pages.proxy.signInRequired }), {
      status: 401,
      headers: { 'content-type': 'application/json' },
    });
  }

  const headers = new Headers();
  const ct = request.headers.get('content-type');
  if (ct) headers.set('content-type', ct);
  if (identity?.authorization) headers.set('authorization', identity.authorization);
  if (identity && API_KEY) headers.set('x-api-key', API_KEY);
  if (identity?.session) headers.set(SCREEN_HEADER, '1');   // a signed-in person's screen (the slow-screen watch)
  // Collector reads are authenticated too; preserve the browser's safety gate.
  // Forward only this preference, never the session cookie to upstream adapters.
  if (path.startsWith('collector-next/') && cookies.get('kura_safe') === '1') {
    headers.set('cookie', 'kura_safe=1');
  }
  for (const h of FWD_REQ_HEADERS) {
    const v = request.headers.get(h);
    if (v) headers.set(h, v);
  }

  // Stream the request body straight through instead of buffering it with
  // arrayBuffer(): large uploads (video) would otherwise sit fully in memory
  // (this process is capped at MemoryMax=1G) and anything over BODY_SIZE_LIMIT
  // threw on the buffer read → 500. Streaming keeps memory flat; kura-api
  // spools the multipart to disk on its side.
  const safeRead = method === 'GET' || method === 'HEAD';
  const init: RequestInit = { method, headers, redirect: 'manual' };
  // Release an outstanding upstream read when the browser leaves or times out.
  if (safeRead) init.signal = request.signal;
  if (!safeRead && request.body !== null) {
    init.body = request.body;
    // `duplex: 'half'` is required by the fetch spec when sending a stream body.
    (init as unknown as { duplex: 'half' }).duplex = 'half';
  }
  let upstream!: Response;
  // kuralead 2026-11-29 (owner: 「500 が頻繁でまともに閲覧できない」): while kura-api
  // restarts or swaps workers it refuses or drops connections for seconds, and every image and
  // list read became an error page. A read waits it out: retried on a connection-level failure
  // with backoff (server/retry.ts: 0.25 s doubling, under 12 s in all), never past the browser leaving. A write is
  // retried only when it provably never arrived — refused at connect and carrying no body (a
  // streamed body cannot be replayed, and a dropped write's outcome is unknown).
  const bodyless = request.body === null;
  let upstreamOk = false;
  let retried = false;
  for (let attempt = 0; ; attempt++) {
    retried = attempt > 0;
    try {
      upstream = await fetch(target, init);
      upstreamOk = true;
      break;
    } catch (err) {
      if (safeRead && request.signal.aborted) return transportFailure(m, true, attempt > 0);
      if (base === THUMB && thumb && isRefusedConnect(err)) {   // not listening: the API serves it, at once
        thumbDownUntil = Date.now() + THUMB_RETRY_MS;
        base = INTERNAL;
        target = base + rest;
        attempt--;
        continue;
      }
      if (base === MACHINE && machine && isRefusedConnect(err)) {   // said, then served by the API at once
        machineDownUntil = Date.now() + MACHINE_RETRY_MS;
        console.error(`[m-proxy] machine workers down: ${method} /api/${path} served by the API`);
        base = INTERNAL;
        target = base + rest;
        attempt--;
        continue;
      }
      logProxyFailure(method, path, err, attempt > 0);
      if (isUnreplayableAuthChallenge(err)) return authChallenge(m);
      const retryable = safeRead ? isConnectionFailure(err) : (bodyless && isRefusedConnect(err));
      if (!retryable || attempt >= RETRY_DELAYS_MS.length) break;
      await sleep(RETRY_DELAYS_MS[attempt], safeRead ? request.signal : undefined);
      if (safeRead && request.signal.aborted) return transportFailure(m, true, true);
    }
  }
  if (!upstreamOk) return transportFailure(m, safeRead, retried);

  // Stream the response body through instead of buffering it with
  // arrayBuffer(): buffering pins large media (video/original) in the
  // 1G-capped web process and breaks range requests. Forward the headers
  // that make ranged/streamed media and downloads work.
  const respHeaders = new Headers();
  for (const h of FWD_RESP_HEADERS) {
    const v = upstream.headers.get(h);
    if (v) respHeaders.set(h, v);
  }
  // Authentication runs before conditional/range responses too. Private permits
  // the browser's existing thumbnail cache without sharing library content in
  // a public intermediary cache.
  const cache = respHeaders.get('cache-control');
  respHeaders.set('cache-control', cache ? cache.replace(/\bpublic\b/g, 'private') : 'private, no-cache');
  const location = upstream.headers.get('location');
  if (location) {
    const redirect = new URL(location, target);
    respHeaders.set('location', redirect.origin === new URL(base).origin ? redirect.pathname + redirect.search : redirect.href);
  }
  return new Response(upstream.body, {
    status: upstream.status,
    headers: respHeaders,
  });
};

export const GET = handler;
export const POST = handler;
export const PUT = handler;
export const PATCH = handler;
export const DELETE = handler;
