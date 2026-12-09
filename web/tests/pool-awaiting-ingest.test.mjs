// An empty pool card says it is waiting for ingest (patrol registers pools before the
// a download brings anything; 2026-11-29 ingest-flow item 5).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const page = readFileSync(new URL('../src/routes/+page.svelte', import.meta.url), 'utf8');
const home = readFileSync(new URL('../src/lib/i18n/parts/home.ts', import.meta.url), 'utf8');

test('an empty pool card shows the awaiting-ingest label, not a blank card', () => {
  assert.match(page, /\{:else if obs === 0\}[\s\S]{0,400}m\.home\.grid\.poolAwaitingIngest\}/);
});

test('both languages name the state', () => {
  assert.equal((home.match(/poolAwaitingIngest:/g) || []).length, 2);
  assert.match(home, /poolAwaitingIngest: '取り込み待ち'/);
});
