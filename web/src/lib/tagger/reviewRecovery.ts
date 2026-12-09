/** Keeping the review screen moving (owner 2026-12-03 「画像判定時、読み込みがつまり、再読込しないと作業ができなくなる
 *  ことがある」). A refused answer (409) or a failed read used to leave the buttons disabled until the page was reloaded,
 *  and a set the refill had retired went on serving its last image after every reload while each answer was refused.
 *  These helpers decide what to do instead; the page applies them and reports each step to client-timing. */

/** The refusal code of a 409 body ({detail:{error}}), or '' when the body carries none. */
export function refusalOf(body: unknown): string {
  const detail = (body as any)?.detail;
  return typeof detail?.error === 'string' ? detail.error : '';
}

export type Plan = 'refresh_resend' | 'next_set' | 'next_image' | 'refresh';

/** What a refused answer means for the screen:
 *  - refresh_resend: the context moved under the answer (a tagger edit bumped the post's version, another screen
 *    answered); read it again and, when the picture is the same, send the same answer once more;
 *  - next_set: the set takes no more answers (retired by the refill, gone);
 *  - next_image: this image cannot be answered here any more; the rest of the set can;
 *  - refresh: anything else; read the image again so the buttons work again (never a dead end). */
export function planFor(reason: string): Plan {
  if (reason === 'human_review_context_stale') return 'refresh_resend';
  if (['human_review_queue_retired', 'human_review_queue_unknown'].includes(reason)) return 'next_set';
  if (['human_review_post_unavailable', 'human_review_post_outside_queue', 'human_review_post_hidden',
       'human_review_media_unavailable', 'human_review_disagreement_resolved',
       'human_review_independent_reviewer_required'].includes(reason)) return 'next_image';
  return 'refresh';
}

/** Whether the same answer still answers the same question: the picture shown must be the one judged. */
export function samePicture(before: any, after: any): boolean {
  return !!before?.context?.display_sha256 && before.context.display_sha256 === after?.context?.display_sha256;
}

/** Whether what changed could change the owner's answer, so the resent answer is reported in one line: someone (or
 *  another screen) answered this image meanwhile, or its lock changed. A version bump from a tagger edit is not. */
export function answerMayChange(before: any, after: any): boolean {
  const a = before?.context ?? {}, b = after?.context ?? {};
  return (a.previous_event_id ?? null) !== (b.previous_event_id ?? null) || (a.pin?.state ?? null) !== (b.pin?.state ?? null);
}

/** Failures worth trying again without asking: the network, a timeout, a busy or restarting server. */
export function transient(e: unknown, status?: number): boolean {
  if (status !== undefined) return status === 429 || status === 502 || status === 503 || status === 504 || status === 500;
  if (e instanceof DOMException) return e.name === 'TimeoutError' || e.name === 'AbortError' || e.name === 'NetworkError';
  return e instanceof TypeError;   // fetch's network failure
}

export class HttpStatus extends Error {
  status: number; body: unknown;
  constructor(status: number, body: unknown) { super(`HTTP ${status}`); this.status = status; this.body = body; }
}

export const RETRY_DELAYS_MS = [700, 2000, 5000];

/** Runs `attempt` until it succeeds or fails in a way that is not transient, waiting RETRY_DELAYS_MS between tries.
 *  `stop()` ends early (a newer screen took over). Each retry is reported through `onRetry`. */
export async function withRetry<T>(attempt: (n: number) => Promise<T>, onRetry: (n: number, e: unknown) => void,
                                   stop: () => boolean = () => false, delays = RETRY_DELAYS_MS,
                                   sleep = (ms: number) => new Promise(r => setTimeout(r, ms))): Promise<T> {
  for (let n = 0; ; n++) {
    try { return await attempt(n); }
    catch (e) {
      const status = e instanceof HttpStatus ? e.status : undefined;
      if (n >= delays.length || stop() || !transient(e, status)) throw e;
      onRetry(n + 1, e);
      await sleep(delays[n]);
      if (stop()) throw e;
    }
  }
}

/** One line in client-timing (kind 'review'): conflicts, resends and retries, so a stall is visible in the journal. */
export function reportReview(event: string, fields: { reason?: string; status?: number; attempt?: number; ms?: number; path?: string } = {}) {
  try {
    const body = new Blob([JSON.stringify({ kind: 'review', event, ...fields, path: fields.path ?? location.pathname })], { type: 'application/json' });
    if (!navigator.sendBeacon?.('/m/client-timing', body)) {
      void fetch('/m/client-timing', { method: 'POST', body, keepalive: true, headers: { 'content-type': 'application/json' } }).catch(() => {});
    }
  } catch { /* a report never blocks the review */ }
}
