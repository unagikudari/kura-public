import test from 'node:test';
import assert from 'node:assert/strict';
import { keyRows } from '../src/lib/rowKeys.ts';

test('unique keys render as themselves and report nothing', () => {
  const { items, duplicates } = keyRows([{ h: 'a' }, { h: 'b' }], r => r.h);
  assert.deepEqual(duplicates, []);
  assert.equal(new Set(items.map(i => i.renderKey)).size, 2);
});

test('a repeated key is named once and every row still gets its own render key', () => {
  const rows = [{ h: 'primary' }, { h: 'primary' }, { h: 'primary' }, { h: 'nodeb' }];
  const { items, duplicates } = keyRows(rows, r => r.h);
  assert.deepEqual(duplicates, ['primary']);
  assert.equal(new Set(items.map(i => i.renderKey)).size, 4);
  assert.deepEqual(items.map(i => i.row), rows);           // order and rows unchanged
});

test('1 and "1" are different keys', () => {
  assert.deepEqual(keyRows([1, '1'], r => r).duplicates, []);
});
