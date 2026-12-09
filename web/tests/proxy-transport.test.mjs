import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import test from 'node:test';
import ts from 'typescript';

// Execute the production route. Only SvelteKit's environment and session imports
// are replaced; upstream fetch, request streams and socket failures are real.
// server/retry.ts (the backoff the sign-in check shares) is inlined with it: it has no imports of its own
const retrySource = (await readFile(new URL('../src/lib/server/retry.ts', import.meta.url), 'utf8')).replace(/^export /gm, '');
const source = await readFile(new URL('../src/lib/server/proxy.ts', import.meta.url), 'utf8');
async function fixture(t, respond, envExtra = {}, identity = { authorization: 'Token synthetic-test', machine: false },
                       { drain = true } = {}) {
  const requests = [];
  const headersSeen = [];
  const server = http.createServer(async (req, res) => {
    let bytes = 0;
    // A gate that refuses answers before reading the body (drain: false); a handler that
    // ran has read it all.
    if (drain) for await (const chunk of req) bytes += chunk.length;
    requests.push({ method: req.method, bytes });
    headersSeen.push(req.headers);
    respond(req, res, requests.length);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(async () => {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  });
  const prelude = `const env={INTERNAL_API_URL:'http://127.0.0.1:${server.address().port}'${Object.entries(envExtra).map(([k, v]) => `,${k}:${JSON.stringify(v)}`).join('')}};
    const SESSION_COOKIE='session'; const SCREEN_HEADER='x-kura-screen'; const credential=async()=>(${JSON.stringify(identity)});
    import { ja as pagesJa } from ${JSON.stringify(new URL('../src/lib/i18n/parts/pages.ts', import.meta.url).href)};
    const UI_LOCALE_COOKIE='kura_ui_locale'; const resolveUiLocale=()=>'ja'; const messagesFor=()=>({ pages: pagesJa });`;
  const javascript = ts.transpileModule(prelude + retrySource + source.replace(/^import .*;\r?\n/gm, ''), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const route = await import('data:text/javascript;base64,' + Buffer.from(javascript).toString('base64'));
  return {
    server,
    requests,
    headersSeen,
    async call(method, body, declaredLength = true, pathname = '/m/action', path = 'action', signal) {
      const url = new URL('http://synthetic.invalid' + pathname);
      const request = new Request(url, {
        method, body, signal,
        headers: body !== undefined && declaredLength ? { 'content-length': String(Buffer.byteLength(body)) } : {},
      });
      // Mutation bodies must remain streamed, regardless of size or length header.
      request.arrayBuffer = () => { throw new Error('proxy buffered a mutation'); };
      return (route[method] ?? route.GET)({ params: { path }, request, url, cookies: { get: () => 'synthetic' } });
    },
  };
}

for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) {
  for (const body of [undefined, '{}']) {
    test(`${method} ${body === undefined ? 'without' : 'with'} body: lost response never repeats the effect`, { timeout: 5000 }, async t => {
      const f = await fixture(t, (req, res, count) => {
        if (count === 1) req.socket.destroy(); // the effect already happened
        else res.end('duplicate effect');
      });
      const response = await f.call(method, body);
      assert.equal(response.status, 502);
      const { detail } = await response.json();
      assert.equal(detail.error, 'upstream_result_unknown');
      assert.equal(detail.context.retried, false);
      assert.match(detail.fix, /処理状況を確認/);
      assert.equal(f.requests.length, 1);
    });
  }
}

for (const method of ['GET', 'HEAD']) {
  test(`${method}: retries one lost response`, { timeout: 5000 }, async t => {
    const f = await fixture(t, (req, res, count) => {
      if (count === 1) req.socket.destroy();
      else { res.setHeader('etag', 'synthetic'); res.end(method === 'HEAD' ? undefined : 'read result'); }
    });
    const response = await f.call(method);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('etag'), 'synthetic');
    assert.equal(await response.text(), method === 'HEAD' ? '' : 'read result');
    assert.equal(f.requests.length, 2);
  });
}

test('GET gives up after its backoff (seven attempts, under 12 s — longer than a migration restart)', { timeout: 20000 }, async t => {
  const f = await fixture(t, req => req.socket.destroy());
  const started = Date.now();
  const response = await f.call('GET');
  assert.equal(response.status, 502);
  const { detail } = await response.json();
  assert.equal(detail.error, 'upstream_response_unavailable');
  assert.equal(detail.context.retried, true);
  assert.equal(f.requests.length, 7);
  assert.ok(Date.now() - started < 13000);
});

// kuralead 2026-11-29: while kura-api restarts it refuses connections for seconds; a read
// waits that out instead of showing the owner an error page.
async function downThenUp(t, method, body, downMs = 900) {
  const f = await fixture(t, (req, res) => res.end('ok'));
  const server = f.server;
  const port = server.address().port;
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  const up = new Promise(resolve => setTimeout(() => server.listen(port, '127.0.0.1', resolve), downMs));
  const response = await f.call(method, body);
  await up;
  return { f, response };
}

test('a read refused while the API restarts is answered once it is back', { timeout: 15000 }, async t => {
  const { f, response } = await downThenUp(t, 'GET');
  assert.equal(response.status, 200);
  assert.equal(await response.text(), 'ok');
  assert.equal(f.requests.length, 1);
});

test('a body-less write refused at connect never arrived, so it is sent once the API is back', { timeout: 15000 }, async t => {
  const { f, response } = await downThenUp(t, 'DELETE');
  assert.equal(response.status, 200);
  assert.equal(f.requests.length, 1);
});

test('a write with a body is not replayed, even when refused', { timeout: 15000 }, async t => {
  const { f, response } = await downThenUp(t, 'POST', '{}', 300);
  assert.equal(response.status, 502);
  assert.equal(f.requests.length, 0);
});

test('a disconnected browser cancels an outstanding library read without a retry', { timeout: 5000 }, async t => {
  const controller = new AbortController();
  const f = await fixture(t, (_req, res) => {
    const finish = setTimeout(() => res.end('late response'), 100);
    res.once('close', () => clearTimeout(finish));
    controller.abort();
  });
  const path = 'collector-next/collections';
  const response = await f.call('GET', undefined, true, '/m/' + path, path, controller.signal);
  assert.equal(response.status, 502);
  const { detail } = await response.json();
  assert.equal(detail.error, 'upstream_response_unavailable');
  assert.equal(detail.context.retried, false);
  assert.equal(f.requests.length, 1);
});

test('an upstream HTTP error is preserved without retry', { timeout: 5000 }, async t => {
  const f = await fixture(t, (_req, res) => {
    res.writeHead(403, { 'content-type': 'application/json' });
    res.end('{"detail":"refused"}');
  });
  const response = await f.call('POST', '{}');
  assert.equal(response.status, 403);
  assert.deepEqual(await response.json(), { detail: 'refused' });
  assert.equal(f.requests.length, 1);
});

for (const declaredLength of [true, false]) {
  test(`large upload stays streamed, declared length=${declaredLength}`, { timeout: 5000 }, async t => {
    const f = await fixture(t, (_req, res) => res.end('stored'));
    const body = 'x'.repeat(2 * 1024 * 1024);
    const response = await f.call('POST', body, declaredLength);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), 'stored');
    assert.deepEqual(f.requests, [{ method: 'POST', bytes: body.length }]);
  });
}


// ── the auth challenge that was reported as an unknown outcome ────────────────
// Measured on primary 2026-09-16: kura-api gates the machine-gated extension routes behind
// X-Api-Key (api/main.py _MACHINE_GATE) in enforce mode, and this proxy did not forward
// one, so every UI write to those routes got a 401. undici re-sends on an auth challenge, a streamed
// body cannot be replayed, the throw was swallowed by a bare `catch {}`, and the user
// was told the write "may have been submitted" — for a request that had been refused
// and never ran. Nothing had been submitted.

test('an upstream 401 is reported as refusal, not as an unknown outcome', { timeout: 5000 }, async t => {
  // kura-api's gate answers 401 before the streamed body is read, which is what makes the
  // body unreplayable; a server that drains first is a handler that ran, a different case.
  const f = await fixture(t, (_req, res) => {
    res.writeHead(401, { 'content-type': 'application/json' });
    res.end('{"detail":"nope"}');
  }, {}, undefined, { drain: false });
  const response = await f.call('POST', '{}');
  assert.equal(response.status, 401);                 // a refusal, never a 502 "unknown outcome"
  const { detail } = await response.json();
  // Node's fetch decides which of two shapes the refusal takes: undici up to Node 24.14
  // threw on a 401 that arrived mid-stream (the proxy then says upstream_auth_rejected);
  // from 24.22 it returns the 401 with the gate's own message. Both are the refusal.
  if (typeof detail === 'object') {
    assert.equal(detail.error, 'upstream_auth_rejected');
    assert.match(detail.fix, /送信は行われていません/);
  } else {
    assert.equal(detail, 'nope');
  }
  // Reported, never retried: the body stayed streamed, so it was sent exactly once.
  assert.equal(f.requests.length, 1);
});

test('the machine key is attached server-side, never asked of the browser', { timeout: 5000 }, async t => {
  const f = await fixture(t, (_req, res) => res.end('ok'), { KURA_API_KEY: 'synthetic-key' });
  const response = await f.call('POST', '{}');
  assert.equal(response.status, 200);
  assert.equal(f.headersSeen[0]['x-api-key'], 'synthetic-key');
});

test('a signed-in person\'s read carries the screen mark; a caller\'s own token or a machine does not (#432)', async t => {
  const person = await fixture(t, (_req, res) => res.end('ok'), {}, { authorization: 'Token synthetic-test', machine: false, session: true });
  await person.call('GET');
  assert.equal(person.headersSeen[0]['x-kura-screen'], '1');
  const caller = await fixture(t, (_req, res) => res.end('ok'), {}, { authorization: 'Token synthetic-test', machine: false, session: false });
  await caller.call('GET');
  assert.equal(caller.headersSeen[0]['x-kura-screen'], undefined);
  const machine = await fixture(t, (_req, res) => res.end('ok'), {}, { authorization: null, machine: true });
  await machine.call('GET');
  assert.equal(machine.headersSeen[0]['x-kura-screen'], undefined);
});

test('no key configured attaches no header, so the gate still speaks for itself', { timeout: 5000 }, async t => {
  const f = await fixture(t, (_req, res) => res.end('ok'));
  await f.call('POST', '{}');
  assert.equal(f.headersSeen[0]['x-api-key'], undefined);
});

for (const method of ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE']) {
  test(`anonymous ${method} never reaches upstream or borrows its key`, async t => {
    const f = await fixture(t, (_req, res) => res.end('must not run'), { KURA_API_KEY: 'synthetic-key' }, null);
    const response = await f.call(method, method === 'GET' || method === 'HEAD' ? undefined : '{}');
    assert.equal(response.status, 401);
    assert.equal(f.requests.length, 0);
  });
}

test('redirects are returned without forwarding credentials to the next server', async t => {
  const f = await fixture(t, (_req, res) => { res.writeHead(307, { location: 'https://outside.invalid/file' }); res.end(); }, { KURA_API_KEY: 'synthetic-key' });
  const response = await f.call('GET');
  assert.equal(response.status, 307);
  assert.equal(response.headers.get('location'), 'https://outside.invalid/file');
  assert.equal(f.requests.length, 1);
});


test('explicit review paths traverse the real proxy exactly once and preserve content bytes', async t => {
  const api = await readFile(new URL('../src/lib/api.ts', import.meta.url), 'utf8');
  const root = api.match(/export const MUT = '([^']+)'/)[1];
  const helper = await readFile(new URL('../src/lib/tagger/humanReviewTransport.ts', import.meta.url), 'utf8');
  const js = ts.transpileModule(helper, {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
  const {reviewRequestPath,reviewMediaPath} = await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
  const ref='a'.repeat(64), seen=[];
  const f=await fixture(t,(req,res)=>{seen.push(req.url);res.setHeader('content-type',req.method==='GET'&&req.url.endsWith('/content')?'image/png':'application/json');res.end(req.url.endsWith('/content')?Buffer.from([1,2,3]):'{}');});
  for(const [method,url,expected] of [
    ['GET',reviewRequestPath(root,ref),`/api/tagger-review/${ref}`],
    ['GET',reviewRequestPath(root,ref,'/posts/101'),`/api/tagger-review/${ref}/posts/101`],
    ['POST',reviewRequestPath(root,ref,'/posts/101/judgments'),`/api/tagger-review/${ref}/posts/101/judgments`],
    ['GET',reviewMediaPath(root,'/api/post/101/content',101),'/api/post/101/content'],
  ]) {
    const response=await f.call(method,method==='POST'?'{}':undefined,true,url,url.slice('/m/'.length));
    assert.equal(response.status,200);assert.equal(seen.at(-1),expected);
    if(expected.endsWith('/content'))assert.deepEqual(new Uint8Array(await response.arrayBuffer()),new Uint8Array([1,2,3]));
    else await response.text();
  }
  assert.equal(seen.length,4);assert.ok(f.headersSeen.every(h=>h.authorization==='Token synthetic-test'));
  assert.throws(()=>reviewMediaPath(root,'https://external.invalid/image',101));
  assert.throws(()=>reviewRequestPath(root,ref,'/../other'));
});

test('worker receives the upstream inventory completeness marker', async t => {
  const f = await fixture(t, (req, res) => {
    assert.equal(req.url, '/api/tagger/head-policies?require_complete=true');
    res.writeHead(200, {
      'content-type': 'application/json',
      'x-kura-head-inventory': 'deployable-complete-v1',
      'x-kura-head-excluded-non-bundles': '1',
    });
    res.end('[]');
  });
  const response = await f.call('GET', undefined, true,
    '/api/tagger/head-policies?require_complete=true', 'tagger/head-policies');
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('x-kura-head-inventory'), 'deployable-complete-v1');
  assert.equal(response.headers.get('x-kura-head-excluded-non-bundles'), '1');
  assert.deepEqual(await response.json(), []);
});

// #432: thumbnails go to workers of their own after the sign-in check, and to the API when those are not listening.
async function listener(t, respond) {
  const seen = [];
  const server = http.createServer((req, res) => { seen.push(req.url); respond(req, res); });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(async () => { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); });
  return { url: `http://127.0.0.1:${server.address().port}`, seen };
}

async function closedPort() {
  const server = http.createServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  await new Promise(resolve => server.close(resolve));
  return `http://127.0.0.1:${port}`;
}

test('a thumbnail goes to the thumbnail workers; anything else to the API', { timeout: 5000 }, async t => {
  const thumbs = await listener(t, (req, res) => { res.setHeader('cache-control', 'private, max-age=300'); res.end('thumb'); });
  const f = await fixture(t, (req, res) => res.end('api'), { THUMB_API_URL: thumbs.url });
  const got = await f.call('GET', undefined, true, '/api/post/7/thumbnail', 'post/7/thumbnail');
  assert.equal(got.status, 200);
  assert.equal(await got.text(), 'thumb');
  assert.equal(got.headers.get('cache-control'), 'private, max-age=300');
  assert.deepEqual(thumbs.seen, ['/api/post/7/thumbnail']);
  const list = await f.call('GET', undefined, true, '/api/posts', 'posts');
  assert.equal(await list.text(), 'api');
  const content = await f.call('GET', undefined, true, '/api/post/7/content', 'post/7/content');
  assert.equal(await content.text(), 'api');
  assert.deepEqual(thumbs.seen, ['/api/post/7/thumbnail']);
  assert.equal(f.requests.length, 2);
});

test('the thumbnail workers not listening: the API serves the thumbnail, at once', { timeout: 5000 }, async t => {
  const f = await fixture(t, (req, res) => res.end('api'), { THUMB_API_URL: await closedPort() });
  const started = Date.now();
  const got = await f.call('GET', undefined, true, '/api/post/7/thumbnail', 'post/7/thumbnail');
  assert.equal(got.status, 200);
  assert.equal(await got.text(), 'api');
  assert.ok(Date.now() - started < 200, 'no backoff before the API');
  assert.equal(f.requests.length, 1);
});

test('a thumbnail without a session is refused before either server', { timeout: 5000 }, async t => {
  const thumbs = await listener(t, (req, res) => res.end('thumb'));
  const f = await fixture(t, (req, res) => res.end('api'), { THUMB_API_URL: thumbs.url }, null);
  const got = await f.call('GET', undefined, true, '/api/post/7/thumbnail', 'post/7/thumbnail');
  assert.equal(got.status, 401);
  assert.deepEqual(thumbs.seen, []);
  assert.equal(f.requests.length, 0);
});

// #579: every caller but a person's screen goes to the machine workers; not listening is said, then the API serves it.
test('a person\'s screen goes to the API, any other caller to the machine workers', { timeout: 5000 }, async t => {
  const machines = await listener(t, (req, res) => res.end('machine'));
  const thumbs = await listener(t, (req, res) => res.end('thumb'));
  const person = await fixture(t, (req, res) => res.end('api'), { MACHINE_API_URL: machines.url, THUMB_API_URL: thumbs.url },
    { authorization: 'Token synthetic-person', machine: false, session: true });
  assert.equal(await (await person.call('GET', undefined, true, '/api/posts', 'posts')).text(), 'api');
  const tagger = await fixture(t, (req, res) => res.end('api'), { MACHINE_API_URL: machines.url, THUMB_API_URL: thumbs.url },
    { authorization: null, machine: true });
  assert.equal(await (await tagger.call('POST', '{}', true, '/api/internal/tagging/complete', 'internal/tagging/complete')).text(), 'machine');
  const agent = await fixture(t, (req, res) => res.end('api'), { MACHINE_API_URL: machines.url, THUMB_API_URL: thumbs.url });
  assert.equal(await (await agent.call('GET', undefined, true, '/api/posts', 'posts')).text(), 'machine');
  assert.equal(await (await agent.call('GET', undefined, true, '/api/post/7/thumbnail', 'post/7/thumbnail')).text(), 'thumb');
  assert.deepEqual(machines.seen, ['/api/internal/tagging/complete', '/api/posts']);
  assert.equal(person.requests.length, 1);
});

test('the machine workers not listening: said in the log, then the API serves it', { timeout: 5000 }, async t => {
  const said = [];
  const original = console.error;
  console.error = (line) => said.push(String(line));
  t.after(() => { console.error = original; });
  const f = await fixture(t, (req, res) => res.end('api'), { MACHINE_API_URL: await closedPort() },
    { authorization: null, machine: true });
  const got = await f.call('POST', undefined, true, '/api/internal/tagging/complete', 'internal/tagging/complete');
  assert.equal(got.status, 200);
  assert.equal(await got.text(), 'api');
  assert.ok(said.some(l => l === '[m-proxy] machine workers down: POST /api/internal/tagging/complete served by the API'), said);
  const again = await f.call('POST', undefined, true, '/api/internal/tagging/complete', 'internal/tagging/complete');
  assert.equal(await again.text(), 'api');
  assert.equal(said.filter(l => l.startsWith('[m-proxy] machine workers down')).length, 2, 'every request the API serves instead is said');
});
