import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const js = ts.transpileModule(await readFile(new URL('../src/lib/poll.ts', import.meta.url), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;

// a document and clock the test drives
function world() {
  const listeners = new Set();
  const timers = [];
  let now = 0;
  globalThis.document = { hidden: false, addEventListener: (_, f) => listeners.add(f), removeEventListener: (_, f) => listeners.delete(f) };
  globalThis.setInterval = (f, ms) => { timers.push({ f, ms }); return timers.length; };
  globalThis.clearInterval = id => { timers[id - 1] = null; };
  Date.now = () => now;
  return {
    timers, listeners,
    advance(ms) { now += ms; for (const t of timers) if (t) t.f(); },
    show(hidden) { document.hidden = hidden; for (const f of listeners) f(); },
  };
}

test('no screen polls more often than once a minute; a background tab does not read', async () => {
  const w = world();
  const { poll } = await import('data:text/javascript,' + encodeURIComponent(js) + '#1');
  let reads = 0;
  const stop = poll(() => reads++, 15_000);
  assert.equal(w.timers[0].ms, 60_000);
  w.advance(60_000); assert.equal(reads, 1);
  w.show(true); w.advance(60_000); w.advance(60_000); assert.equal(reads, 1, 'hidden: no reads');
  w.show(false); assert.equal(reads, 2, 'back after a missed turn: one read at once');
  w.show(true); w.show(false); assert.equal(reads, 2, 'back within the minute: no extra read');
  stop(); assert.equal(w.listeners.size, 0); assert.equal(w.timers[0], null);
});
test('a longer interval is kept as asked', async () => {
  const w = world();
  const { poll } = await import('data:text/javascript,' + encodeURIComponent(js) + '#2');
  poll(() => {}, 300_000);
  assert.equal(w.timers[0].ms, 300_000);
});
