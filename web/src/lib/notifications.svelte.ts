/** The notifications shown in the bottom-right corner (components/Toasts.svelte), and the
 *  quiet count of imports elsewhere on the header's menu button (components/Header.svelte).
 *  What goes where comes from lib/activityFeed.ts. Successes fade after 6 s; errors stay
 *  until dismissed. A success with the same key as one still shown adds to it in place. */
import type { Toast } from './activityFeed.ts';

const INFO_MS = 6_000;
const MAX_SHOWN = 5;  // successes at once; errors are not capped

export const toasts = $state<Toast[]>([]);
/** Posts imported in the background since the reader last looked (not the pool in view), and
 *  what extensions reported about that work (an extension's needs_fix), with where to read it. */
export const background = $state({ count: 0, problems: 0, problemsHref: '/' });
export function quietAdded(count: number, problems?: { count: number; href: string }) {
  background.count += count;
  if (problems) { background.problems += problems.count; background.problemsHref = problems.href; }
}
export function clearBackground() { background.count = 0; }
export function clearProblems() { background.problems = 0; }
const timers = new Map<string, ReturnType<typeof setTimeout>>();

export function dismiss(key: string) {
  clearTimeout(timers.get(key)); timers.delete(key);
  const i = toasts.findIndex(t => t.key === key);
  if (i >= 0) toasts.splice(i, 1);
}

export function notify(toast: Toast) {
  const shown = toasts.find(t => t.key === toast.key);
  if (shown && shown.count && toast.count && toast.textFor) {
    // The same pool again: one notification with the sum, its 6 s start again.
    const count = shown.count + toast.count;
    Object.assign(shown, { ...toast, count, text: toast.textFor(count) });
    clearTimeout(timers.get(toast.key));
    timers.set(toast.key, setTimeout(() => dismiss(toast.key), INFO_MS));
    return;
  }
  dismiss(toast.key);
  toasts.push(toast);
  // Over the limit the oldest success goes; an error stays until it is dismissed.
  const infos = () => toasts.filter(t => t.level === 'info');
  while (infos().length > MAX_SHOWN) dismiss(infos()[0].key);
  if (toast.level === 'info') timers.set(toast.key, setTimeout(() => dismiss(toast.key), INFO_MS));
}

