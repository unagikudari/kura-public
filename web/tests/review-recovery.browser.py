"""The review screen keeps going through a long set without a reload (owner 2026-12-03: 「画像判定時、読み込みがつまり、
再読込しないと作業ができなくなることがある」). A 120-image set is answered to the end while the fake API, along the way:
answers 503 to a set read, moves an image's context under the answer (a tagger edit: same picture, new version → the same answer is resent once,
silently), lets someone else answer an image meanwhile (resent, and one line tells the owner), replaces a picture
(no resend; the new picture is shown with one line), refuses an image that left the set (next image), answers 503 and
times out on reads, the image bytes and an answer (retried with the same request id), and finally retires the next set
while it is open (the screen moves on to the set after it). Every recovery is reported to client-timing (kind review).
Synthetic data only; no writes leave the browser."""
import importlib.util, json, hashlib, base64, time
from pathlib import Path
from playwright.sync_api import expect

spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name('compact-tag-filter.browser.py'))
f = importlib.util.module_from_spec(spec); spec.loader.exec_module(f)
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9WQAAAAASUVORK5CYII=')
PNG2 = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
SHA, SHA2 = hashlib.sha256(PNG).hexdigest(), hashlib.sha256(PNG2).hexdigest()
A, B, C, D = 'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64
N = 120
IDS = list(range(1001, 1001 + N))


def exercise(context, base, width, phone, evidence):
    if phone and width != 390:
        return {'width': width, 'skipped': 'one phone width is enough for a 120-image run'}
    p = context.new_page(); errors = []; p.on('pageerror', lambda e: errors.append(str(e)))
    reports = []; p.route('**/m/client-timing', lambda r: (reports.append(json.loads(r.request.post_data or '{}')), r.fulfill(status=204)))
    decisions = {A: {}, B: {}, C: {}, D: {}}; posts = []
    version = {pid: 1 for pid in IDS}; previous = {}; picture = {}
    plan = {'stale_at': IDS[10], 'answered_elsewhere': IDS[30], 'picture_changed': IDS[50], 'left_set': IDS[70],
            'read_503': IDS[80], 'media_503': IDS[90], 'post_503': IDS[100], 'read_timeout': IDS[110]}
    fired = set(); retired = set()

    def ctx(ref, pid):
        c = dict(queue_sha256=ref, post_id=pid, tag_id=1, tag='fixture', post_version=version[pid],
                 display_sha256=SHA2 if picture.get(pid) else SHA, tag_present=False, pin=None, previous_event_id=previous.get(pid))
        return dict(context=c, context_sha256=hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest(),
                    previous_judgment=None, content_url=f'/api/post/{pid}/content')

    def once(name):
        if name in fired: return False
        fired.add(name); return True

    def review(r):
        path = r.request.url.split('/tagger-review/')[1].split('?')[0]; parts = path.split('/'); ref = parts[0]
        ids = IDS if ref == A else [5001, 5002] if ref == B else [7001, 7002] if ref == D else [6001, 6002]
        for pid in ids: version.setdefault(pid, 1)
        if r.request.method == 'POST':
            body = r.request.post_data_json; pid = int(parts[2]); posts.append((pid, body))
            if pid == plan['post_503'] and once('post_503'): return r.fulfill(status=503, json={})
            if ref in retired: return r.fulfill(status=409, json={'detail': {'error': 'human_review_queue_retired'}})
            if pid == plan['left_set'] and once('left_set'):
                return r.fulfill(status=409, json={'detail': {'error': 'human_review_post_unavailable'}})
            # what the server would see now: a tagger edit, someone else's answer, a new picture — each just before the answer
            if pid == plan['stale_at'] and once('stale'): version[pid] += 1
            if pid == plan['answered_elsewhere'] and once('elsewhere'): previous[pid] = 777
            if pid == plan['picture_changed'] and once('picture'): picture[pid] = True
            if body['expected_context_sha256'] != ctx(ref, pid)['context_sha256']:
                return r.fulfill(status=409, json={'detail': {'error': 'human_review_context_stale'}})
            decisions[ref][str(pid)] = body['decision']
            return r.fulfill(json=dict(outcome='succeeded', event_id=len(posts), decision=body['decision']))
        if len(parts) == 1:
            if ref == A and len(decisions[A]) >= N - 2 and once('set_503'): return r.fulfill(status=503, json={})   # a busy set read (the end-of-set one)
            if ref == B and decisions[A] and len(decisions[A]) >= N - 1: retired.add(B)
            left = [i for i in ids if str(i) not in decisions[ref] and not (ref == A and i == plan['left_set'] and 'left_set' in fired)]
            purpose, prov = ('candidate_evaluation', {'kind': 'dedicated_candidate'}) if ref == D else ('historical_label_recheck', {})
            return r.fulfill(json=dict(queue_sha256=ref, tag='fixture', purpose=purpose, source_provenance=prov,
                                       post_ids=ids, decisions=decisions[ref], remaining=len(left), excluded_count=0,
                                       retired=ref in retired, quality_granted=False, counts={}, adjudication=False))
        pid = int(parts[2])
        if pid == plan['read_503'] and once('read_503'): return r.fulfill(status=503, json={})
        if pid == plan['read_timeout'] and once('read_timeout'):
            return r.abort('timedout')                                   # the network gives up on the read
        return r.fulfill(json=ctx(ref, pid))

    def media(r):
        pid = int(r.request.url.split('/post/')[1].split('/')[0])
        if pid == plan['media_503'] and once('media_503'): return r.fulfill(status=503, body=b'')
        return r.fulfill(body=PNG2 if picture.get(pid) else PNG, content_type='image/png')
    p.route('**/m/tagger-review/**', review); p.route('**/m/post/*/content', media)
    p.route('**/api/tagger-dashboard/review-queues/compact*', lambda r: r.fulfill(json={'queues': [
        q for q in [{'href': '/tagger-review/' + B, 'remaining': 2}, {'href': '/tagger-review/' + C, 'remaining': 2}]
        if q['href'][-64:] not in retired], 'needed_images': 0, 'optional_images': 4}))
    p.goto(base + '/tagger-review/' + A, wait_until='networkidle')
    # answers are confirmed in the background now: collect every notice the moment it appears
    WATCH = """() => { window.__notices = []; new MutationObserver(() => { for (const n of document.querySelectorAll('.bar-notice,.bar-unsaved p')) { const t = n.textContent.trim(); if (t && !window.__notices.includes(t)) window.__notices.push(t); } }).observe(document.body, { subtree: true, childList: true, characterData: true }); }"""
    p.evaluate(WATCH)
    earlier = []                                       # notices seen before the mid-set reload
    notices_now = lambda: earlier + (p.evaluate('window.__notices') or [])
    present = p.get_by_role('button', name='有る — タグを付けて確定'); absent = p.get_by_role('button', name='無い — タグを外して確定')
    unsure = p.get_by_role('button', name='判別できない — 今回は未確定')
    reloaded = None
    notices = {}
    started = time.time()
    for step in range(N + 10):
        if p.url.endswith(C): break
        expect(present).to_be_enabled(timeout=40000)
        pid = int(p.locator('.decision-bar').evaluate("() => document.querySelector('a[href^=\"/post/\"]')?.textContent?.slice(1) ?? '0'") or 0)
        if step == 60:                                         # mid-set: once everything is saved, a reload shows the same counts
            expect(p.locator('.sending')).to_have_count(0, timeout=40000)
            earlier += p.evaluate('window.__notices') or []
            p.reload(wait_until='networkidle'); p.evaluate(WATCH); expect(present).to_be_enabled(timeout=40000)
            counts = p.locator('.review-response-count').inner_text()
            n_unsure = sum(v == 'uncertain' for v in decisions[A].values())
            reloaded = (counts, len(decisions[A]), n_unsure)
            assert f'回答 {len(decisions[A])}/{N}' in counts and f'判別不能 {n_unsure}' in counts, reloaded
        (present, absent, unsure)[step % 3].click()
        p.wait_for_timeout(30)
        back = p.locator('.bar-unsaved button')
        if back.count():                                       # an answer that could not be saved: go back and answer again
            back.first.click(); expect(present).to_be_enabled(timeout=40000); present.click(); p.wait_for_timeout(30)
    assert p.url.endswith('/tagger-review/' + C), p.url                    # A finished, B was retired, C is open
    assert reloaded and reloaded[2] > 0, reloaded
    assert all(set(b) == {'decision', 'request_id', 'expected_context_sha256'} for _, b in posts)   # nothing else is sent
    assert {b['decision'] for _, b in posts} == {'present', 'absent', 'uncertain'}
    # a candidate evaluation (blind): its own heading, no tag tools on the tiles, answers recorded, then the next set
    p.goto(base + '/tagger-review/' + D, wait_until='networkidle')
    expect(p.locator('h1', has_text='候補モデルの固定画像を確認')).to_have_count(1)   # hidden on narrow screens, present everywhere
    expect(unsure).to_be_enabled(timeout=40000)
    assert p.locator('.review-tile-tools').count() == 0
    p.get_by_role('button', name='判別できない — 今回は未確定').click(); expect(p.get_by_role('button', name='有る — 評価用の回答を保存')).to_be_enabled(timeout=40000)
    p.get_by_role('button', name='有る — 評価用の回答を保存').click()
    p.wait_for_url(lambda u: D not in u, timeout=40000)
    assert decisions[D] == {'7001': 'uncertain', '7002': 'present'}, decisions[D]
    expect(present).to_be_enabled()
    answered = decisions[A]
    assert len(answered) == N - 1 and str(plan['left_set']) not in answered, len(answered)
    # the tagger edit: the same answer resent once with the new context, no line
    stale = [b for pid, b in posts if pid == plan['stale_at']]
    assert len(stale) == 2 and stale[0]['decision'] == stale[1]['decision'] and stale[0]['expected_context_sha256'] != stale[1]['expected_context_sha256']
    assert not any(f"#{plan['stale_at']}" in t for t in notices_now())
    # someone else answered meanwhile: resent, and the owner is told
    seen = notices_now()
    assert len([1 for pid, _ in posts if pid == plan['answered_elsewhere']]) == 2 and any(f"#{plan['answered_elsewhere']}" in t and '別の場所で変わっていました' in t for t in seen), seen
    assert any(f"#{plan['picture_changed']}" in t and '画像が差し替わっていました' in t for t in seen), seen
    expect(p.locator('.bar-unsaved')).to_have_count(0)                          # everything ended up saved
    # a new picture: not resent; answered again on the new picture
    pics = [b for pid, b in posts if pid == plan['picture_changed']]
    assert len(pics) == 2 and pics[0]['request_id'] != pics[1]['request_id']
    # the busy answer: retried with the same request id
    busy = [b for pid, b in posts if pid == plan['post_503']]
    assert len(busy) == 2 and busy[0] == busy[1]
    events = [r.get('event') for r in reports if r.get('kind') == 'review']
    for e in ('answer_conflict', 'answer_resent', 'answer_picture_changed', 'read_retry', 'answer_retry', 'set_retired', 'answer_rtt', 'next_ready'):
        assert e in events, (e, sorted(set(events)))
    assert 'image_retry' in events or 'prefetch_failed' in events, sorted(set(events))   # a failed read was retried or refetched
    ready = sorted(r.get('ms', 0) for r in reports if r.get('event') == 'next_ready')
    assert ready and ready[len(ready) // 2] < 150, ready[:5]                              # the next image was ready at once (prefetched)
    assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
    if evidence: p.screenshot(path=str(evidence / f'review-recovery-{width}.png'))
    assert not errors, errors
    p.close()
    return {'width': width, 'answered': len(answered), 'posts': len(posts), 'seconds': round(time.time() - started, 1),
            'events': {e: events.count(e) for e in sorted(set(events))}, 'next_ready_p50_ms': ready[len(ready) // 2], 'next_ready_p95_ms': ready[int(len(ready) * .95)]}


f.exercise = exercise
if __name__ == '__main__':
    f.main()
