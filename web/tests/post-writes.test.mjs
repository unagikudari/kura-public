import assert from 'node:assert/strict';
import test from 'node:test';
import { onePostWrite } from '../src/lib/postWrites.ts';

// A request the test answers by hand, so both sends overlap for certain.
function pending() {
  const sent = [];
  const send = label => () => new Promise((resolve, reject) => sent.push({ label, resolve, reject }));
  return { sent, send };
}
const tick = () => new Promise(r => setTimeout(r, 0));

test('the same edit sent twice while in flight is one request with one answer', async () => {
  const { sent, send } = pending();
  const a = onePostWrite(1, '{"version":3,"tags":["x"]}', send('first'));
  const b = onePostWrite(1, '{"version":3,"tags":["x"]}', send('second'));
  await tick();
  assert.deepEqual(sent.map(s => s.label), ['first']);
  sent[0].resolve({ id: 1, version: 4 });
  assert.deepEqual(await a, { id: 1, version: 4 });
  assert.equal(await b, await a);
});
test('a different edit of the same post waits for the one in flight', async () => {
  const { sent, send } = pending();
  const a = onePostWrite(2, 'add x', send('add'));
  const b = onePostWrite(2, 'add y', send('then'));
  await tick();
  assert.deepEqual(sent.map(s => s.label), ['add']);
  sent[0].reject(Object.assign(new Error('boom'), { status: 500 }));
  await assert.rejects(a);
  await tick();
  assert.deepEqual(sent.map(s => s.label), ['add', 'then'], 'a failure of the first does not stop the next');
  sent[1].resolve('ok');
  assert.equal(await b, 'ok');
});
test('other posts are not held, and a finished edit can be sent again', async () => {
  const { sent, send } = pending();
  onePostWrite(3, 'k', send('post 3'));
  onePostWrite(4, 'k', send('post 4'));
  await tick();
  assert.deepEqual(sent.map(s => s.label), ['post 3', 'post 4']);
  sent[0].resolve(1); sent[1].resolve(1);
  await tick();
  onePostWrite(3, 'k', send('again'));
  await tick();
  assert.equal(sent.at(-1).label, 'again');
});
