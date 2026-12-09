"""The raw tagger dashboard's frame fills itself from its parts (#152).

/api/tagger-dashboard?raw=1&part=frame answers without the tag table and the lifecycle panel and
fetches them after it is shown (owner: "googlemap だって時間がかかるがユーザーはストレスを感じない、
非同期だから"). This runs the real loader (api/routers/pools.py _PARTS_LOADER) and the tag table's
real script and controls in Chromium, inside an embedding page like /tagger-dashboard, against parts
served here: the placeholders are replaced, the rows are filtered and counted, the parent is told,
and a part that fails says so. Run: python web/tests/tagger-dashboard-parts.browser.py"""
import json, os, subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[2]
API_PY = os.environ.get('KURA_API_PYTHON') or str(Path.home() / '.local/share/kura-api/venv/bin/python')
code = ("import json;from api.routers.pools import _PARTS_LOADER as L;from api.tagger_core import dashboard_visual as v;"
        "print(json.dumps({'loader':L,'js':v.JS,'controls':v.controls()}))")
pieces = json.loads(subprocess.run([API_PY, '-c', code], cwd=REPO, check=True, capture_output=True, text=True).stdout)

FRAME = f"""<!doctype html><html><head><meta charset=utf-8></head><body>
<div class=panel data-tagger-category=overview data-tagger-part=lifecycle aria-busy=true><h1>ライフサイクルの健康状態</h1><p>読み込み中…</p></div>
<section class=panel data-tagger-category=overview data-tagger-part=overview aria-busy=true><p>タガーの状況を読み込み中…</p></section>
<div id=experiment-observation data-tagger-category=overview></div>
<div class=panel data-tagger-category=tags><h1>タグ状況 (<span id=tag-count>…</span> タグ)</h1>
<input id=tf>{pieces['controls']}
<table id=tt><tbody id=tb><tr data-tagger-loading><td colspan=13>タグ状況を読み込み中…</td></tr></tbody></table></div>
<script>{pieces['js']}</script>
{pieces['loader']}
</body></html>"""
ROW = "<tr data-tag='{t}' data-group='{g}' data-serving='' data-st='' data-violations='{v}'><td>{t}</td></tr>"
TAGS = ("<template data-part=overview><section class=panel data-tagger-category=overview aria-label='タガーの状況'><p>overview from rows</p></section></template>"
        "<template data-part=rows>" + ROW.format(t='anal', g='serving', v=3) + ROW.format(t='bikini', g='serving', v=9) + "</template>"
        "<template data-part=count>2</template>")
LIFECYCLE = "<div class=panel data-tagger-category=overview><h1>ライフサイクルの健康状態</h1><p>lifecycle ok</p></div>"
PARENT = """<!doctype html><html><head><meta charset=utf-8></head><body><iframe id=f src='/api/tagger-dashboard?raw=1&include_nodes=false&part=frame'></iframe>
<script>window.parts=0;addEventListener('message',e=>{if(e.origin===location.origin&&e.data&&e.data.kind==='tagger-dashboard-part')window.parts++;});</script></body></html>"""


def run(fail_tags=False):
    seen = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({'executable_path': os.environ['CHROMIUM']} if os.environ.get('CHROMIUM') else {}))
        page = browser.new_page()
        errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
        def route(r):
            url = r.request.url; seen.append(url)
            if url.endswith('/parent'): return r.fulfill(body=PARENT, content_type='text/html')
            if 'part=frame' in url: return r.fulfill(body=FRAME, content_type='text/html')
            if 'part=tags' in url:
                assert 'include_nodes=false' in url, url   # the frame's own query goes with each part
                return r.fulfill(status=500, body='boom') if fail_tags else r.fulfill(body=TAGS, content_type='text/html')
            if 'part=lifecycle' in url: return r.fulfill(body=LIFECYCLE, content_type='text/html')
            return r.fulfill(status=404, body='')
        page.route('http://kura.test/**', route)
        page.goto('http://kura.test/parent')
        if not fail_tags:   # before any part arrives: loading, not "nothing matched"
            page.wait_for_function("document.getElementById('f').contentDocument?.getElementById('visible-count')", timeout=5000)
        frame = page.frame_locator('#f')
        if fail_tags:
            # While the rows are on their way the table does not claim that nothing matched.
            frame.locator('text=タグ状況を読み込めませんでした').wait_for(timeout=5000)
            assert page.frames[1].evaluate("document.getElementById('no-matches').hidden"), 'no "no match" for a table that failed to load'
            frame.locator('text=タグ状況を読み込めませんでした').wait_for(timeout=5000)
            frame.locator('[data-tagger-part=overview] .perf-bad').wait_for(timeout=5000)
            result = dict(tags='failed shown')
        else:
            frame.locator('#tb tr[data-tag]').first.wait_for(timeout=5000)
            page.wait_for_function('window.parts >= 2', timeout=5000)
            f = page.frames[1]
            result = dict(
                rows=f.evaluate("[...document.querySelectorAll('#tb tr[data-tag]')].map(r=>r.dataset.tag)"),
                count=f.evaluate("document.getElementById('tag-count').textContent"),
                visible=f.evaluate("document.getElementById('visible-count').textContent"),
                placeholders=f.evaluate("document.querySelectorAll('[data-tagger-part]').length"),
                overview=f.evaluate("document.querySelector('[aria-label=\"タガーの状況\"]')?.textContent"),
                lifecycle='lifecycle ok' in f.evaluate("document.body.textContent"),
                parts=page.evaluate('window.parts'))
            assert result['rows'] == ['bikini', 'anal'], result      # ftag ran: sorted by violations, desc
            assert result['count'] == '2' and result['visible'].startswith('2 / 2') and result['placeholders'] == 0, result
            assert result['overview'] == 'overview from rows' and result['lifecycle'] and result['parts'] == 2, result
        assert not errors, errors
        browser.close()
    return result


if __name__ == '__main__':
    print(json.dumps(dict(status='PASS', loaded=run(), failure=run(fail_tags=True)), ensure_ascii=False))
