/**
 * One edit of a post at a time from this page.
 *
 * Owner 2026-11-29: the same tag edit reached the API twice in one second (a second click,
 * Enter and the button, two effects); both read the same version and the later one failed.
 * Every PATCH of a post goes through here, so no screen has to guard it on its own:
 * - the same edit asked again while it is in flight gets the first one's answer, never a
 *   second request;
 * - a different edit of the same post waits for the one in flight, then goes with the
 *   version it was given (the API answers 409 if that version is no longer current).
 */
const inFlight = new Map<number, { key: string; done: Promise<unknown> }>();

export function onePostWrite<T>(id: number, key: string, send: () => Promise<T>): Promise<T> {
  const current = inFlight.get(id);
  if (current && current.key === key) return current.done as Promise<T>;
  const before = current ? current.done.then(() => undefined, () => undefined) : Promise.resolve();
  const done = before.then(send);
  inFlight.set(id, { key, done });
  const settle = () => { if (inFlight.get(id)?.done === done) inFlight.delete(id); };
  done.then(settle, settle);
  return done;
}
