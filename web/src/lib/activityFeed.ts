/** What finished elsewhere — posts added by an extension or another upload, an extension's
 *  failures — polled from /api/activity every 20 s while the tab is visible, each heard
 *  once (api/routers/activity.py).
 *
 *  Only what the reader is looking at becomes a notification (owner 2026-11-30: "閲覧中、
 *  右下の通知がいつまでたっても消えない" while imports ran without a break): posts added
 *  to the pool this tab shows. Every other import, and what an extension reports about its
 *  own background work (an extension's needs_fix, which as an error never faded), is counted
 *  quietly on the header (notifications.svelte.ts `background`). What this tab uploads
 *  itself is reported by its import panel (DropImport), not here. */
import type { Messages } from './i18n/index.ts';

/** `count` and `textFor` let a later toast with the same key add to this one instead of
 *  stacking a second (posts added to one pool, one batch after another). */
export type Toast = { key: string; level: 'info' | 'error'; text: string; href?: string | null;
  count?: number; textFor?: (count: number) => string };
/** What one event means for this tab: a notification, a quiet count, or nothing new. */
export type Notice = { toast: Toast } | { background: number } | { problem: string } | null;
/** Where the reader is: the pool its grid shows, if any. */
export type Listener = { show: (toast: Toast) => void; viewingPool: () => number | null;
  /** Posts added elsewhere, and extension reports (with where to read them), counted per answer. */
  quiet: (count: number, problems?: { count: number; href: string }) => void };
export type ActivityEvent = { key: string; kind: string; level: 'info' | 'error'; text?: string; href?: string | null;
  pool_id?: number | null; pool_name?: string | null; post_ids?: number[] };

const POLL_MS = 20_000;
const OVERLAP_MS = 120_000; // ask a little further back: a post committed late still shows once
// What was shown is remembered for as long as an answer can still repeat it (the API's
// 15 min window plus the overlap), by time rather than by count: a busy window of
// thousands of posts must not push out ids the next overlapping answer brings back.
const REMEMBER_MS = 17 * 60_000;

const shownKeys = new Map<string, number>();
const seenPosts = new Map<number, number>();

function remember<T>(seen: Map<T, number>, value: T) {
  const now = Date.now();
  seen.set(value, now);
  for (const [key, at] of seen) { if (now - at <= REMEMBER_MS) break; seen.delete(key); }
}

/** Posts this tab added itself are reported where they were added, not again here. */
export function ownPosts(ids: number[]) { for (const id of ids) { seenPosts.delete(id); remember(seenPosts, id); } }

/** What one event means while the reader looks at `viewingPool`, or null when nothing in it is new. */
export function noticeFor(event: ActivityEvent, m: Messages, viewingPool: number | null): Notice {
  if (shownKeys.has(event.key)) { shownKeys.delete(event.key); remember(shownKeys, event.key); return null; }
  if (event.kind === 'posts_added') {
    const fresh = (event.post_ids ?? []).filter(id => !seenPosts.has(id));
    ownPosts(event.post_ids ?? []);
    if (!fresh.length) return null;
    if (!event.pool_id || event.pool_id !== viewingPool) return { background: fresh.length };
    const pool = event.pool_name || `#${event.pool_id}`;
    const textFor = (n: number) => m.common.notify.postsAdded(n, pool);
    // One key per pool: the next batch adds to this notification (notify) rather than stacking.
    return { toast: { key: `posts:${event.pool_id}`, level: 'info', text: textFor(fresh.length),
      count: fresh.length, textFor, href: `/?q=pool:${event.pool_id}` } };
  }
  remember(shownKeys, event.key);
  // An extension's report is about work in the background: read where it points, not in the corner.
  return event.text ? { problem: event.href || '/' } : null;
}

/** Start polling once per tab, from the root layout; returns the stop function. */
export function installActivityFeed(base: string, m: Messages, listener: Listener, fetchFn: typeof fetch = fetch) {
  let start: number | null = null;   // the first answer's time: nothing before it is news
  let since: string | null = null;
  let more = false;
  let afterId: number | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;
  let asking: AbortController | null = null;
  function from(): string | null {
    if (since === null || start === null) return null;
    // A continued answer goes on from exactly where it stopped; otherwise ask a little
    // further back, so a post committed late still shows (once: seen ids are skipped).
    return more ? since : new Date(Math.max(Date.parse(since) - OVERLAP_MS, start)).toISOString();
  }
  function question(): string {
    const after = from();
    if (!after) return '';
    // A continuation names the last post it got: posts sharing that instant go on from it.
    return `?since=${encodeURIComponent(after)}${more && afterId ? `&after_id=${afterId}` : ''}`;
  }
  async function poll() {
    timer = null;
    if (stopped || asking || document.visibilityState !== 'visible') return;
    const controller = asking = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15_000);
    try {
      const res = await fetchFn(`${base}/api/activity${question()}`, { signal: controller.signal });
      if (!res.ok) throw new Error(`activity: ${res.status}`);
      const body = await res.json() as { now: string; events: ActivityEvent[]; more?: boolean; after_id?: number | null };
      const at = Date.parse(body.now);
      if (Number.isNaN(at)) throw new Error('activity: now is not a time');
      if (stopped) return;               // signed out or torn down while asking
      if (start === null) start = at;   // the first answer (no since) has no events
      const viewing = listener.viewingPool();
      let quiet = 0, problems = 0, problemHref = '/';
      for (const event of body.events) {
        const notice = noticeFor(event, m, viewing);
        if (!notice) continue;
        if ('toast' in notice) listener.show(notice.toast);
        else if ('background' in notice) quiet += notice.background;
        else { if (!problems) problemHref = notice.problem; problems++; }
      }
      if (quiet || problems) listener.quiet(quiet, problems ? { count: problems, href: problemHref } : undefined);
      // A continuation that did not move on would ask again at once forever.
      const moved = body.now !== since || body.after_id !== afterId;
      more = Boolean(body.more) && Boolean(body.after_id) && moved;
      afterId = more ? body.after_id ?? null : null;
      since = body.now;
    } catch { more = false; afterId = null; /* offline, restarting or aborted: try again on the next tick */ }
    finally { clearTimeout(timeout); if (asking === controller) asking = null; }
    if (!stopped && !timer) timer = setTimeout(poll, more ? 0 : POLL_MS);
  }
  const wake = () => { if (document.visibilityState === 'visible' && !timer) poll(); };
  // Waking from the background asks at once instead of waiting out the interval.
  const visibility = () => { if (timer) { clearTimeout(timer); timer = null; } wake(); };
  document.addEventListener('visibilitychange', visibility);
  void poll();
  return () => {
    stopped = true;
    asking?.abort();
    if (timer) clearTimeout(timer);
    document.removeEventListener('visibilitychange', visibility);
  };
}
