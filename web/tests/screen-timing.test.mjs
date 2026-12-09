// What a screen reports for the timing view on /status (owner 2026-11-29: per screen, API answers
// and images against 40 ms / 200 ms): which requests count as API answers the screen waited for,
// and the slowest of them.
import test from 'node:test';
import assert from 'node:assert/strict';
import { apiOf, isApiCall, recordFetches } from '../src/lib/paintTiming.ts';

test('API answers are the fetches to /api and /m, not the feed poll or the timing report itself', () => {
  assert.equal(isApiCall('https://kura.example/api/posts?query=&offset=0', 'fetch'), true);
  assert.equal(isApiCall('/m/post/12?localize=true', 'fetch'), true);
  assert.equal(isApiCall('/api/post/12', 'xmlhttprequest'), true);
  assert.equal(isApiCall('/api/activity?since=x', 'fetch'), false);
  assert.equal(isApiCall('/m/client-timing', 'fetch'), false);
  assert.equal(isApiCall('/api/post/12/content', 'img'), false);   // an image, timed as media
  assert.equal(isApiCall('/_app/immutable/x.js', 'script'), false);
});

test('a screen reports the slowest answer that started while it was being drawn', () => {
  const calls = [{ start: 90, end: 100 }, { start: 105, end: 140 }, { start: 120, end: 300 }, { start: 400, end: 900 }];
  assert.deepEqual(apiOf(calls, 100, 350), { api_ms: 180, api_count: 2 });   // 105→140 and 120→300; 90 began before
  assert.deepEqual(apiOf(calls, 1000, 1100), {});                              // waited for nothing: no API figure
  assert.deepEqual(apiOf([], 0, 50, 37.5), { api_ms: 37.5, api_count: 0 });   // a page load: the document's answer
  assert.deepEqual(apiOf(calls, 0, 130, 20), { api_ms: 180, api_count: 3 });  // started in time, answered later: still waited for
});

test('resource entries feed the API list alongside the image list', () => {
  const { fetches } = recordFetches([
    { initiatorType: 'fetch', name: 'http://x/api/posts', startTime: 10, responseEnd: 52, nextHopProtocol: 'h2' },
    { initiatorType: 'img', name: 'http://x/thumb/1.webp', startTime: 11, responseEnd: 80, nextHopProtocol: 'h2' },
  ]);
  assert.equal(fetches.filter(f => f.url.endsWith('1.webp')).length, 1);
  assert.equal(fetches.some(f => f.url.endsWith('/api/posts')), false);
});
