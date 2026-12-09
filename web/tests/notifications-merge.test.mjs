// The corner shows one notification per pool in view however many batches arrive, and
// counts imports elsewhere quietly (owner 2026-11-30: "通知がいつまでたっても消えない");
// see src/lib/notifications.svelte.ts. The runes module is compiled the way Vite does.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, writeFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { compileModule } from 'svelte/compiler';

const source = stripTypeScriptTypes(readFileSync(new URL('../src/lib/notifications.svelte.ts', import.meta.url), 'utf8'));
const { js } = compileModule(source, { generate: 'client', filename: 'notifications.svelte.js' });
const dir = mkdtempSync(join(tmpdir(), 'kura-notify-'));
writeFileSync(join(dir, 'notifications.mjs'), js.code.replace(/from 'svelte\/internal\/client'/,
  `from ${JSON.stringify(import.meta.resolve('svelte/internal/client'))}`));
const n = await import(pathToFileURL(join(dir, 'notifications.mjs')).href);

const batch = (count) => ({ key: 'posts:4', level: 'info', text: `${count}@P`, count, textFor: c => `${c}@P`, href: '/?q=pool:4' });

test('batches into one pool add up in one notification, and its 6 s start again', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  n.notify(batch(2));
  t.mock.timers.tick(5_000);
  n.notify(batch(1));
  assert.deepEqual(n.toasts.map(s => s.text), ['3@P']);
  t.mock.timers.tick(5_000);
  assert.equal(n.toasts.length, 1, 'the second batch restarted the fade');
  t.mock.timers.tick(1_000);
  assert.equal(n.toasts.length, 0);
});

test('a notification without a count still replaces one with its key', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  n.notify({ key: 'ext:a', level: 'error', text: 'one' });
  n.notify({ key: 'ext:a', level: 'error', text: 'two' });
  assert.deepEqual(n.toasts.map(s => s.text), ['two']);
  n.dismiss('ext:a');
});

test('imports elsewhere are a quiet count until the reader looks', () => {
  n.quietAdded(3); n.quietAdded(1);
  assert.equal(n.background.count, 4);
  n.clearBackground();
  assert.equal(n.background.count, 0);
  n.quietAdded(0, { count: 2, href: '/exta' });
  assert.deepEqual([n.background.problems, n.background.problemsHref], [2, '/exta']);
  n.clearProblems();
  assert.equal(n.background.problems, 0);
});
