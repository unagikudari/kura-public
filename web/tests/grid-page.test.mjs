import assert from 'node:assert/strict';
import test from 'node:test';
import { assertCompletePage, chunkCurrent, holdRows, pageShifted, placePage } from '../src/lib/gridPage.ts';

test('complete pages and a shrinking tail are accepted without estimated counts', () => {
  assertCompletePage({total:5,results:[{id:3},{id:4}]},3,40);
  assertCompletePage({total:2,results:[]},40,40);
  assertCompletePage({total:0,results:[]},0,40);
});
test('short, oversized, duplicate and invalid results never enter the sparse cache', () => {
  for (const page of [{total:5,results:[{id:1}]},{total:1,results:[{id:1},{id:2}]},
    {total:2,results:[{id:1},{id:1}]},{total:1,results:[{id:0}]},{total:-1,results:[]},{total:NaN,results:[]}]) {
    assert.throws(() => assertCompletePage(page,0,40));
  }
});

const rows = ids => ids.map(id => id == null ? null : {id});
const ids = arr => Array.from(arr, r => r?.id ?? null);
test('a page that moved against the held rows of its listing state is a shift', () => {
  const held = holdRows(rows([1,2,3,4]), 1);
  assert.equal(pageShifted(held, 1, 8, {total:8,results:rows([3,4])}, 2), false);
  assert.equal(pageShifted(held, 1, 8, {total:8,results:rows([5,6])}, 4), false);
  // an edit moved post 9 to the top: the page at 4 now starts with 4, held at 3
  assert.equal(pageShifted(held, 1, 8, {total:8,results:rows([4,5])}, 4), true);
  assert.equal(pageShifted(held, 1, 8, {total:7,results:rows([5,6])}, 4), true, 'total moved');
  assert.equal(pageShifted(held, 2, 8, {total:8,results:rows([4,5])}, 4), false, 'older rows do not count');
});
test('placing a page keeps one index per post and older rows refetch', () => {
  const arr = rows([1,2,3,4,null,null]); const held = holdRows(arr, 1);
  placePage(arr, held, 2, rows([4,5]), 4);              // 4 moved from 3 to 4
  assert.deepEqual(ids(arr), [1,2,3,null,4,5]);
  assert.equal(chunkCurrent(arr, held, 2, 4, 2, 6), true);
  assert.equal(chunkCurrent(arr, held, 2, 0, 2, 6), false, 'rows of the old state are refetched');
  placePage(arr, held, 2, rows([9,1]), 0);              // 9 at the top, 1 moved to 1
  assert.deepEqual(ids(arr), [9,1,3,null,4,5]);
  placePage(arr, held, 2, rows([2,3]), 2);
  assert.deepEqual(ids(arr), [9,1,2,3,4,5]);
  assert.equal(new Set(ids(arr)).size, 6);
});
test('a row replaced in place stops being held there', () => {
  const arr = rows([1,2]); const held = holdRows(arr, 1);
  placePage(arr, held, 2, rows([3]), 1);                // 2 left the listing
  placePage(arr, held, 2, rows([2]), 0);                // and came back at 0: 1 must not be cleared twice
  assert.deepEqual(ids(arr), [2,3]);
  assert.equal(held.has(1), false);
});
