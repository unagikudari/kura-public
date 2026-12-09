/** One credential boundary for pages, commands and media. Never sent to JS. */
import crypto from 'node:crypto';
import * as env from '$app/env/private';
import { authHeaderFromSession, readSession, SESSION_COOKIE } from './session';
import { RETRY_DELAYS_MS, isConnectionFailure, sleep } from './retry';

export const INTERNAL_API = (env.INTERNAL_API_URL || 'http://127.0.0.1:8001').replace(/\/$/, '');
// session: the credential came from the person's sign-in cookie (not a caller's own Authorization or machine key)
type Credential = { authorization: string | null; machine: boolean; session?: boolean };

/** The API's slow-screen watch (api/inflight.py screen_request) counts the reads that carry this mark: the web is the
 *  only one that knows a request is for a person's screen (it never forwards the browser's cookie). Monitoring only —
 *  it grants nothing. */
export const SCREEN_HEADER = 'x-kura-screen';
/** fetch for a page load's read of the API: the same call with the screen mark. */
export const screenFetch = (input: string, init: RequestInit = {}) => {
  const headers = new Headers(init.headers);
  headers.set(SCREEN_HEADER, '1');
  return fetch(input, { ...init, headers });
};
const identities = new Map<string, number>();
const pending = new Map<string, Promise<boolean>>();
const MAX_IDENTITIES = 512;
const READ_TTL_MS = 5000;
const PENDING_MAX = 128;

/** The KURA_API_KEY the API checks (api/api_key.py), refused like the API refuses it when
 *  it equals a session or filename secret: one value must not be two kinds of key material.
 *  Unset or refused opens nothing. */
function machineKey(value: string | null): boolean {
  const key = env.KURA_API_KEY;
  if (!value || !key) return false;
  if ([env.KURA_SESSION_SECRET, env.KURA_FS_NAME_SALT, env.KURA_SECRET].some(other => other && other === key)) return false;
  const a = Buffer.from(value), b = Buffer.from(key);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// The API answers these while it starts (a gateway in front, or a worker not ready): not an answer about the token.
const STARTING = new Set([502, 503, 504]);

/** Ask the API whether the token is valid. While the API reloads (refused or dropped connections, or a starting
 *  answer) the check waits it out with the proxy's backoff (server/retry.ts), so a reload is not an error page
 *  (12-05: the sign-in check failed at once during each migration reload and took images and lists down with it).
 *  The browser leaving stops the wait. */
async function verify(authorization: string, signal?: AbortSignal): Promise<boolean> {
  for (let attempt = 0; ; attempt++) {
    let retryable: boolean;
    try {
      const response = await fetch(`${INTERNAL_API}/api/auth/whoami`, {
        headers: { authorization }, signal: AbortSignal.timeout(5000), redirect: 'error',
      });
      await response.body?.cancel();
      if (response.status === 401 || response.status === 403) return false;
      if (response.ok) return true;
      retryable = STARTING.has(response.status);
    } catch (err) {
      retryable = isConnectionFailure(err);
    }
    if (!retryable || attempt >= RETRY_DELAYS_MS.length || signal?.aborted) throw new Error('authentication_unavailable');
    await sleep(RETRY_DELAYS_MS[attempt], signal);
    if (signal?.aborted) throw new Error('authentication_unavailable');
  }
}

export async function credential(request: Request, cookie: string | undefined): Promise<Credential | null> {
  const explicit = request.headers.get('authorization');
  const machine = machineKey(request.headers.get('x-api-key'));
  const authorization = explicit || authHeaderFromSession(readSession(cookie));
  const safe = request.method === 'GET' || request.method === 'HEAD';
  // Browser cookie authority must never be lent to a cross-site request. Machine
  // callers carry explicit credentials and do not depend on browser cookies.
  if (!safe && !explicit && !machine && request.headers.get('origin') !== new URL(request.url).origin) return null;
  if (machine) return { authorization: explicit, machine: true };
  if (!authorization || !authorization.startsWith('Token ')) return null;
  const digest = crypto.createHash('sha256').update(authorization).digest('hex');
  const session = !explicit;
  if (safe && (identities.get(digest) ?? 0) > Date.now()) return { authorization, machine: false, session };
  let check = safe ? pending.get(digest) : undefined;
  if (!check) {
    // distinct tokens with a check in flight; a reload holds each for up to 12 s (server/retry.ts) and the fleet's
    // agents and tagger nodes are some 30 tokens, so the bound leaves room for them
    if (safe && pending.size >= PENDING_MAX) throw new Error('authentication_busy');
    check = verify(authorization, safe ? undefined : request.signal);
    if (safe) pending.set(digest, check);
  }
  let valid;
  try { valid = await check; }
  finally { if (safe && pending.get(digest) === check) pending.delete(digest); }
  if (!valid) { identities.delete(digest); return null; }
  if (identities.size >= MAX_IDENTITIES) identities.delete(identities.keys().next().value!);
  identities.set(digest, Date.now() + READ_TTL_MS);
  return { authorization, machine: false, session };
}

export { SESSION_COOKIE };
