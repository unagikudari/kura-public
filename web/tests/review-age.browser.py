#!/usr/bin/env python3
"""Age on the tagger review screen (owner 12-06, iPhone: 『判定ボタンの近くに子供か判定するボタンがあり誤タップしそうで危ない。
蓋然性があるものだけ』): 「年齢を問う」 appears only where the post is askable (an age tag or a judge flag, not answered
not_child), behind a confirmation, and only asks — no child is recorded here; the review's keys still answer the tag.
On a phone the review is one card (picture ≥ 80% of the screen, the question one line above the answers, swipe right =
present). Synthetic API only; the age
answer and the tag judgment are fulfilled inside the browser route. Ports 5195 (Vite) and 5196 (synthetic API).
Run from the repository root with Playwright: python web/tests/review-age.browser.py [evidence_dir]"""
import base64, hashlib, hmac, json, os, subprocess, sys, threading, time, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT = Path(__file__).resolve().parents[2]; ORIGIN = 'http://127.0.0.1:5195'; SECRET = 'synthetic-browser-audit-session-only'
DESCRIPTION = ('A synthetic description, long enough to need more than three lines on a phone: one person presses a foot '
               'onto another. Not a kick, not standing near — the foot rests on the body. ' * 3)
REF = 'a' * 64; IDS = [21, 22, 23]; DECISIONS = {}
AGE = {22: 'pending'}
ASKABLE = {22}
svg = lambda pid, w, h: (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"><rect width="{w}" height="{h}" fill="#{pid*9%10}5{pid%10}"/>'
                         f'<text x="20" y="80" font-size="60" fill="#fff">{pid}</text></svg>').encode()
def review_set():
    return dict(purpose='candidate_evaluation', tag='stepped_on', tag_description=DESCRIPTION, post_ids=IDS, decisions={str(k): v for k, v in DECISIONS.items()},
                remaining=sum(1 for i in IDS if i not in DECISIONS))
def post(pid):
    return dict(content_url=f'/api/post/{pid}/content', context_sha256='c' * 64, previous_judgment=None,
                context=dict(display_sha256=hashlib.sha256(svg(pid, 2400, 3600)).hexdigest(), tag_id=7, tag_present=False))
def age(pid):
    st = AGE.get(pid)
    qs = [dict(id=900 + pid, post_id=pid, reason='age_doubt', evidence={'kind': 'face'}, note='', asked_at='2026-12-05T10:00:00Z',
               asked_by='worker', withdrawn_at=None, withdrawn_reason=None)] if st == 'pending' else []
    return dict(post_id=pid, state=st, reasons=['age_doubt'] if st else [], answered_on=pid if st else None, questions=qs,
                answers=[], can_answer=True, askable=pid in ASKABLE)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, body, ct):
        self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        p = urlparse(self.path).path.split('/')
        if p[1:3] == ['api', 'tagger-review'] and p[3] == REF:
            return self.send(json.dumps(review_set() if len(p) == 4 else post(int(p[5]))).encode(), 'application/json')
        if p[1:3] == ['api', 'posts']: return self.send(json.dumps(dict(results=[], total=0)).encode(), 'application/json')
        if p[1:4] == ['api', 'age', 'posts']: return self.send(json.dumps(age(int(p[4]))).encode(), 'application/json')
        if p[1:3] == ['api', 'post'] and p[4] == 'content': return self.send(svg(int(p[3]), 2400, 3600), 'image/svg+xml')
        if p[1:3] == ['api', 'post'] and p[4] == 'thumbnail': return self.send(svg(int(p[3]), 200, 300), 'image/svg+xml')
        self.send(b'{}', 'application/json')
    def do_POST(self): self.send_error(405)
    do_PUT = do_PATCH = do_DELETE = do_POST
def main():
    evidence = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    api = ThreadingHTTPServer(('127.0.0.1', 5196), H); threading.Thread(target=api.serve_forever, daemon=True).start()
    env = dict(os.environ, INTERNAL_API_URL='http://127.0.0.1:5196', PUBLIC_API_URL='', KURA_SESSION_SECRET=SECRET)
    subprocess.run(['node', 'scripts/gen-build-info.cjs'], cwd=ROOT / 'web', env=env, check=True)
    log = open('/tmp/kura-review-age-vite.log', 'w')
    vite = subprocess.Popen(['node', '--input-type=module', '-e', "import {createServer} from 'vite'; const s=await createServer({server:{host:'127.0.0.1',port:5195,strictPort:true}});await s.listen();"],
                            cwd=ROOT / 'web', env=env, stdout=log, stderr=log)
    ages, judged, other, asks = [], [], [], []
    try:
        for _ in range(150):
            try: urllib.request.urlopen(ORIGIN + '/login', timeout=1); break
            except Exception: time.sleep(.2)
        with sync_playwright() as pw:
            b = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM'), args=['--no-sandbox', '--disable-dev-shm-usage'])
            ctx = b.new_context(viewport={'width': 1280, 'height': 900})
            enc = lambda x: base64.urlsafe_b64encode(x).rstrip(b'=').decode()
            pl = enc(json.dumps({'u': 'synthetic', 't': 'synthetic', 'e': '', 'exp': int(time.time()) + 3600}).encode())
            ctx.add_cookies([dict(name='kura_session', value=pl + '.' + enc(hmac.new(SECRET.encode(), pl.encode(), hashlib.sha256).digest()), url=ORIGIN)])
            def route(r):
                u = urlparse(r.request.url); seg = u.path.split('/')
                if r.request.method == 'POST' and u.path == '/m/age/answers':
                    body = json.loads(r.request.post_data or '{}'); ages.append(body); AGE[body['post_id']] = body['answer']
                    r.fulfill(status=200, content_type='application/json', body=json.dumps(age(body['post_id']))); return
                if r.request.method == 'POST' and u.path == '/m/age/questions':
                    asks.append(json.loads(r.request.post_data or '{}'))
                    r.fulfill(status=200, content_type='application/json', body=json.dumps({'asked': [22], 'already_waiting': []})); return
                if r.request.method == 'POST' and seg[1:3] == ['m', 'tagger-review'] and seg[-1] == 'judgments':
                    body = json.loads(r.request.post_data or '{}'); judged.append((int(seg[5]), body.get('decision')))
                    DECISIONS[int(seg[5])] = body['decision']; r.fulfill(status=200, content_type='application/json', body='{}'); return
                if r.request.method == 'POST' and u.path == '/m/client-timing': r.fulfill(status=204, body=''); return
                if r.request.method not in ('GET', 'HEAD'): other.append(r.request.method + ' ' + u.path); r.abort(); return
                r.continue_()
            ctx.route('**/*', route)
            pg = ctx.new_page(); errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))
            pg.goto(ORIGIN + '/tagger-review/' + REF, wait_until='networkidle')
            pg.wait_for_selector('.actions button:not([disabled])', timeout=20000)
            # image 21: no age tag, no judge flag — nothing about age next to the answers
            pg.wait_for_timeout(600)
            assert pg.locator('[data-review-age-ask-inline]').count() == 0 and pg.locator('[data-age-inline]').count() == 0
            if evidence: pg.screenshot(path=str(evidence / 'review-age-quiet-1280.png'))
            pg.keyboard.press('2')
            pg.wait_for_selector('[data-review-age-ask-inline]', timeout=10000)
            assert judged[-1] == (21, 'absent'), judged
            # image 22: askable — 「年齢を問う」, a confirmation, and it only asks
            pg.locator('[data-review-age-ask-inline]').click()
            pg.get_by_role('button', name='回す').click()
            pg.wait_for_selector('text=年齢の問いに回しました', timeout=10000)
            assert [a['post_ids'] for a in asks] == [[22]] and asks[0]['reason'] == 'age_doubt', asks
            assert ages == [], 'no age answer is recorded on the review screen'
            pg.keyboard.press('1')
            pg.wait_for_function("() => !document.querySelector('[data-review-age-ask-inline]')", timeout=10000)
            assert judged[-1] == (22, 'present'), judged
            # a phone: one card — the picture fills the screen, the question one line, swipe right = present
            ph = b.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
            ph.add_cookies([dict(name='kura_session', value=pl + '.' + enc(hmac.new(SECRET.encode(), pl.encode(), hashlib.sha256).digest()), url=ORIGIN)])
            ph.route('**/*', route)
            pp = ph.new_page(); pp.on('pageerror', lambda e: errors.append(str(e)))
            pp.goto(ORIGIN + '/tagger-review/' + REF, wait_until='networkidle')
            pp.wait_for_selector('[data-review-card]', timeout=20000)
            pp.wait_for_selector('[data-review-answer]:not([disabled])', timeout=20000)
            stack = pp.locator('.card-stack').bounding_box()
            # the tag and its description above the card, never folded (owner 12-06: 『知らないタグを判定できない』): up to
            # three lines, ▾ for the rest; the picture takes what is left (it was ≥ 80% before the description came)
            d = pp.locator('[data-tag-definition="stepped_on"]'); db = d.bounding_box()
            assert db['y'] + db['height'] <= stack['y'] + 1, (db, stack)
            assert 'A synthetic description' in d.inner_text()
            lines = pp.evaluate("() => { const p = document.querySelector('[data-tag-definition] .desc'); return Math.round(p.clientHeight / parseFloat(getComputedStyle(p).lineHeight)) }")
            assert 1 <= lines <= 3, lines
            d.locator('button.more').click(); assert pp.locator('[data-tag-definition] .desc.open').count() == 1
            d.locator('button.more').click()
            share = stack['height'] / 844
            assert share >= 0.65, share
            q = pp.locator('[data-review-question]').bounding_box(); assert q['height'] < 30, q          # one line
            for bt in pp.locator('[data-review-answer]').all():
                bb = bt.bounding_box(); assert bb['height'] >= 44 and bb['y'] + bb['height'] <= 844, bb
            if evidence: pp.screenshot(path=str(evidence / 'review-card-390.png'))
            pid = int(pp.locator('[data-review-card]').get_attribute('data-review-card'))
            cx = stack['x'] + stack['width'] / 2; cy = stack['y'] + stack['height'] / 2
            pp.mouse.move(cx, cy); pp.mouse.down()
            for k in range(1, 9): pp.mouse.move(cx + 390 * 0.45 * k / 8, cy)
            if evidence: pp.screenshot(path=str(evidence / 'review-card-swipe-390.png'))
            pp.mouse.up(); pp.wait_for_timeout(600)
            assert judged[-1] == (pid, 'present'), (pid, judged)
            ph.close()
            assert not other and not errors, (other, errors)
            b.close()
        print(json.dumps(dict(status='PASS', ages=ages, asks=asks, judged=judged)))
    finally:
        vite.terminate(); api.shutdown()
if __name__ == '__main__':
    main()
