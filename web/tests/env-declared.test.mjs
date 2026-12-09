import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import test from 'node:test';

// SvelteKit 3 reads only the variables src/env.ts declares; an undeclared one is undefined at run time, with no
// error. #432 (12-07): THUMB_API_URL was set by web-release.py and read by the proxy but not declared, so the
// thumbnail workers were silently never used. Every `env.NAME` read under src/ must be declared.
const SRC = new URL('../src/', import.meta.url);

async function files(dir) {
  const out = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const url = new URL(entry.name + (entry.isDirectory() ? '/' : ''), dir);
    if (entry.isDirectory()) out.push(...await files(url));
    else if (/\.(ts|js|svelte)$/.test(entry.name)) out.push(url);
  }
  return out;
}

test('every env variable the code reads is declared in src/env.ts', async () => {
  const declared = new Set([...(await readFile(new URL('env.ts', SRC), 'utf8')).matchAll(/^\t([A-Z][A-Z0-9_]+):/gm)].map(m => m[1]));
  const missing = [];
  for (const url of await files(SRC)) {
    const text = await readFile(url, 'utf8');
    if (!/from '\$app\/env\/(private|public)'/.test(text)) continue;
    for (const [, name] of text.matchAll(/\benv\.([A-Z][A-Z0-9_]+)/g)) {
      if (!declared.has(name)) missing.push(`${url.pathname.split('/src/')[1]}: ${name}`);
    }
  }
  assert.deepEqual(missing, []);
  assert.ok(declared.has('THUMB_API_URL') && declared.has('INTERNAL_API_URL'));
});
