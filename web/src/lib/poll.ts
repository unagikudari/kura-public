// A screen's periodic reload. An open tab is read by a person, not by the clock: a tab in the background (or a
// window left open overnight) does not read at all, and coming back reads once if a turn was missed. No screen reads
// more often than once a minute — one dashboard read can take a second of the database (incident review 12-07: at
// 02:00, with nobody looking, open tabs made 213 of 222 slow requests wait behind each other).
export const MIN_POLL_MS = 60_000;

/** Call `run` every `everyMs` (at least MIN_POLL_MS) while the page is visible; returns the stop function. */
export function poll(run: () => unknown, everyMs: number = MIN_POLL_MS): () => void {
  const every = Math.max(everyMs, MIN_POLL_MS);
  let last = Date.now();
  const tick = () => {
    if (document.hidden) return;
    last = Date.now();
    void run();
  };
  const timer = setInterval(tick, every);
  const onVisible = () => { if (!document.hidden && Date.now() - last >= every) tick(); };
  document.addEventListener('visibilitychange', onVisible);
  return () => { clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
}
