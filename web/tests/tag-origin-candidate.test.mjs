import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';

// The module's only import is the API base (SvelteKit's $app behind it): replaced, the rest runs as written.
const source = (await readFile(new URL('../src/lib/tagProvenance.ts', import.meta.url), 'utf8'))
  .replace(/^import \{ BASE \} from '#lib\/api\.ts';$/m, "const BASE = '';");
assert.ok(!/^import /m.test(source), 'tagProvenance.ts gained an import: stub it here');
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { originText } = await import('data:text/javascript,' + encodeURIComponent(js));

const p = (extra = {}) => ({ post_id: 1, origins: { reze: { origin: 'tagger', unit: null } },
  disagreements: { available: true, events: 0, tags: [] }, ...extra });

test('a tag the post carries keeps its own origin, even when it is also a candidate', () => {
  const got = originText(p({ candidates: [{ tag: 'reze', score: 0.9, release_id: 13 }] }), 'reze');
  assert.equal(got.tone, 'tagger');
});
test('a tag the post does not carry is marked as the tagger candidate, with score and release', () => {
  const got = originText(p({ candidates: [{ tag: 'makima', score: 0.72, release_id: 14 }] }), 'makima');
  assert.equal(got.mark, '候');
  assert.equal(got.tone, 'candidate');
  assert.match(got.label, /score 0\.72、rel14/);
});
test('an unknown score or release is left out; no candidate and no origin is no mark', () => {
  assert.equal(originText(p({ candidates: [{ tag: 'makima', score: null, release_id: null }] }), 'makima').label,
    'キャラ候補 — タガーの推定・確定ではない');
  assert.equal(originText(p(), 'makima'), null);
  assert.equal(originText(p({ candidates: undefined }), 'makima'), null);
});
