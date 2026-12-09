"""Imports running in the background never keep the corner full while the reader browses.

Owner 2026-11-30: "kura で閲覧中、右下の通知がいつまでたっても消えない" — imports ran
without a break and every 20 s poll stacked another "N 件追加". Now only the pool in view is
a notification (one per pool, its count adding up); every other import is a quiet count on
the header's menu button. Run after `cd web && npm run build`."""
import importlib.util
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import parse_qs,urlparse
spec=importlib.util.spec_from_file_location('grid_fixture',Path(__file__).with_name('mobile-image-grid.browser.py'))
g=importlib.util.module_from_spec(spec);spec.loader.exec_module(g)

# Every poll answers with a fresh batch: 3 posts into pool 11 and 2 into pool 4, like an importer
# importing two sources at once.
state=dict(next_id=50_000,calls=0)
fixture_response=g.response
def response(url):
    parsed=urlparse(url)
    if parsed.path=='/api/activity':
        now=(datetime.now(timezone.utc)+timedelta(seconds=state['calls'])).isoformat()
        state['calls']+=1
        if 'since' not in parse_qs(parsed.query):return dict(now=now,events=[],more=False,after_id=None)
        events=[]
        for pool,n,name in ((11,3,'Bleep'),(4,2,'Fixture pool')):
            ids=list(range(state['next_id'],state['next_id']+n));state['next_id']+=n
            events.append(dict(key=f'posts:{pool}:{ids[-1]}',kind='posts_added',level='info',pool_id=pool,pool_name=name,count=n,post_ids=ids))
        # an extension's report about one of its background tasks (an error: it used to never fade)
        events.append(dict(key=f"exta:task:t{state['calls']}:needs_fix:3",kind='extension',extension='exta',level='error',
                           text='exta needs_fix: https://example.invalid/g/1 — retry_hold:manual repair required',href='/exta'))
        return dict(now=now,events=events,more=False,after_id=None)
    return fixture_response(url)
g.response=response

POLL="() => document.dispatchEvent(new Event('visibilitychange'))"  # the feed asks at once on waking
TOASTS="() => [...document.querySelectorAll('.toasts li .text')].map(e=>e.textContent)"
BADGE="() => document.querySelector('.background-count')?.textContent ?? null"


def exercise(context,base,width,mobile,evidence):
    page=context.new_page();page.on('pageerror',lambda e:g.ERRORS.append(str(e)))
    def poll(times):
        for _ in range(times):
            before=state['calls'];page.evaluate(POLL)
            page.wait_for_timeout(150)
            assert state['calls']>before,'the feed did not ask'
    page.goto(base+'/?q=fixture_artist',wait_until='networkidle')
    page.wait_for_selector('.grid .thumb[data-history-id]')
    poll(5)
    page.locator('.vscroll').evaluate('e=>e.scrollTop+=e.clientHeight*2');page.wait_for_timeout(200)
    browsing=dict(toasts=page.evaluate(TOASTS),badge=page.evaluate(BADGE))
    assert browsing['toasts']==[],('a notification while browsing elsewhere',browsing)
    assert browsing['badge']=='!5',('a report shows first on the count',browsing)
    if evidence:page.screenshot(path=str(evidence/f'background-imports-browsing-{width}.png'))
    page.locator('.gear-btn').click()
    item=page.locator('.background-imports')
    assert 'バックグラウンドで 25 件取り込み' in item.last.inner_text(),item.last.inner_text()
    assert '取り込みからの報告 5 件' in item.first.inner_text(),item.first.inner_text()
    assert item.first.get_attribute('href')=='/exta'
    if evidence:page.screenshot(path=str(evidence/f'background-imports-menu-{width}.png'))
    item.last.click();page.wait_for_load_state('networkidle')
    assert page.evaluate(BADGE)=='!5','the report stays until it is read'
    page.goto(base+'/?q=pool:4',wait_until='networkidle')
    poll(4)
    in_pool=dict(toasts=page.evaluate(TOASTS),badge=page.evaluate(BADGE),title=page.locator('.gear-btn').get_attribute('title'))
    assert in_pool['toasts']==['Fixture pool に 8 件追加'],('one notification, adding up',in_pool)
    assert in_pool['badge']=='!4' and in_pool['title']=='バックグラウンドで 12 件取り込み · 取り込みからの報告 4 件',in_pool   # a new page load starts its own count
    if evidence:page.screenshot(path=str(evidence/f'background-imports-pool-{width}.png'))
    page.wait_for_timeout(6500)
    assert page.evaluate(TOASTS)==[],'the notification fades once the batches stop'
    page.close()
    return dict(width=width,browsing=browsing,in_pool=in_pool)


def main():
    """The fixture's isolated web + synthetic API (mobile-image-grid.browser.py), these cases only."""
    import json,os,socket,subprocess,tempfile,threading,time
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen
    from playwright.sync_api import sync_playwright
    api=ThreadingHTTPServer(('127.0.0.1',0),g.Handler);threading.Thread(target=api.serve_forever,daemon=True).start()
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env={**os.environ,'HOST':'127.0.0.1','PORT':str(port),'ORIGIN':base,'INTERNAL_API_URL':f'http://127.0.0.1:{api.server_port}',
         'PUBLIC_API_URL':'','KURA_SESSION_SECRET':g.SECRET}
    evidence=Path(os.environ['EVIDENCE_DIR']) if os.environ.get('EVIDENCE_DIR') else None
    if evidence:evidence.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryFile() as log:
        process=subprocess.Popen(['node','tests/serve-fixture.mjs'],cwd=g.ROOT,env=env,stdout=log,stderr=log)
        try:
            deadline=time.monotonic()+20
            while True:
                try:urlopen(base+'/login',timeout=.3).close();break
                except Exception:
                    if process.poll() is not None or time.monotonic()>=deadline:raise RuntimeError('fixture server not ready')
                    time.sleep(.1)
            with sync_playwright() as playwright:
                browser=playwright.chromium.launch(headless=True,**({'executable_path':os.environ['CHROMIUM']} if os.environ.get('CHROMIUM') else {}))
                results=[]
                for width,mobile in ((390,True),(1280,False)):
                    context=browser.new_context(locale='ja-JP',viewport=dict(width=width,height=844 if mobile else 900),
                                                has_touch=mobile,is_mobile=mobile,reduced_motion='reduce')
                    context.add_cookies([dict(name='kura_session',value=g.session_cookie(),url=base),dict(name='kura_cachefix1',value='1',url=base),
                                         dict(name='kura_ui_locale',value='ja',url=base)])
                    context.add_init_script("localStorage.setItem('kura_cols','5');")
                    def route(request):
                        url=urlparse(request.request.url)
                        if url.hostname!='127.0.0.1' or url.port!=port:return request.abort()
                        if url.path=='/m/client-timing':return request.fulfill(status=204,body='')
                        if request.request.method!='GET':return request.fulfill(status=405,json={'error':'fixture forbids mutations'})
                        if url.path.startswith('/fixture/'):return request.fulfill(body=g.media(int(Path(url.path).stem)),content_type='image/svg+xml')
                        if url.path.startswith('/api/'):return request.fulfill(json=g.response(request.request.url))
                        return request.continue_()
                    context.route('**/*',route)
                    results.append(exercise(context,base,width,mobile,evidence));context.close()
                browser.close()
            assert not g.ERRORS,g.ERRORS
            print(json.dumps(dict(status='PASS',cases=results)))
        except Exception:
            log.seek(0);print(log.read().decode(errors='replace')[-3000:]);raise
        finally:
            process.terminate();process.wait(timeout=10);api.shutdown();api.server_close()


if __name__=='__main__':main()
