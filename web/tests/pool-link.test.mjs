import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';
const source = await readFile(new URL('../src/lib/poolLink.ts', import.meta.url), 'utf8');
const javascript = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.ESNext}}).outputText;
const { poolLinkTarget } = await import('data:text/javascript;base64,' + Buffer.from(javascript).toString('base64'));
test('/pool/<id> forwards to the grid pool query', () => {
  assert.equal(poolLinkTarget('1'), '/?q=pool:1');
  assert.equal(poolLinkTarget('31415'), '/?q=pool:31415');
});
test('anything that is not a pool id is not a pool link', () => {
  for (const id of ['', '0', '012', '-1', '1.5', '1e3', 'abc', '12abc', ' 12', '12 ', '%31', '1234567890123456789'])
    assert.equal(poolLinkTarget(id), null, id);
});
