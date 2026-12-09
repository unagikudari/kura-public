import assert from 'node:assert/strict';
import test from 'node:test';
import { HttpStatus, answerMayChange, planFor, refusalOf, samePicture, transient, withRetry } from '../src/lib/tagger/reviewRecovery.ts';

const ctx = (over = {}) => ({ context: { display_sha256: 'd'.repeat(64), post_version: 3, previous_event_id: null, pin: null, ...over } });

test('a refusal is read from the API body and mapped to what the screen does', () => {
  assert.equal(refusalOf({ detail: { error: 'human_review_context_stale' } }), 'human_review_context_stale');
  assert.equal(refusalOf({}), '');
  assert.equal(refusalOf(null), '');
  assert.equal(planFor('human_review_context_stale'), 'refresh_resend');
  assert.equal(planFor('human_review_queue_retired'), 'next_set');
  assert.equal(planFor('human_review_post_unavailable'), 'next_image');
  assert.equal(planFor('human_review_disagreement_resolved'), 'next_image');
  assert.equal(planFor(''), 'refresh');                 // an unknown 409 still re-reads, never a dead end
  assert.equal(planFor('human_review_request_reused'), 'refresh');
});

test('the same answer is resent only for the same picture; another answer or lock meanwhile is reported', () => {
  assert.ok(samePicture(ctx(), ctx({ post_version: 4 })));            // a tagger edit: same picture
  assert.ok(!samePicture(ctx(), ctx({ display_sha256: 'e'.repeat(64) })));
  assert.ok(!samePicture({}, ctx()));
  assert.ok(!answerMayChange(ctx(), ctx({ post_version: 9 })));
  assert.ok(answerMayChange(ctx(), ctx({ previous_event_id: 77 })));   // someone answered this image meanwhile
  assert.ok(answerMayChange(ctx(), ctx({ pin: { state: 'absent' } })));
});

test('transient failures are retried with waits; a refusal or a stop is not', async () => {
  assert.ok(transient(new TypeError('fetch failed')));
  assert.ok(transient(new DOMException('t', 'TimeoutError')));
  assert.ok(transient(null, 503) && transient(null, 429) && !transient(null, 409) && !transient(null, 404));
  const waits = [], retries = [];
  let n = 0;
  const value = await withRetry(async () => { if (n++ < 2) throw new HttpStatus(503, null); return 'ok'; },
    (k) => retries.push(k), () => false, [10, 20, 30], async ms => { waits.push(ms); });
  assert.equal(value, 'ok'); assert.deepEqual(retries, [1, 2]); assert.deepEqual(waits, [10, 20]);
  await assert.rejects(withRetry(async () => { throw new HttpStatus(409, null); }, () => {}, () => false, [1], async () => {}),
    e => e instanceof HttpStatus && e.status === 409);
  let tries = 0;
  await assert.rejects(withRetry(async () => { tries++; throw new TypeError('x'); }, () => {}, () => false, [1, 1], async () => {}));
  assert.equal(tries, 3);                                              // the first try and two retries, then it gives up
  tries = 0;
  await assert.rejects(withRetry(async () => { tries++; throw new TypeError('x'); }, () => {}, () => true, [1, 1], async () => {}));
  assert.equal(tries, 1);                                              // a newer screen took over
});
