"""Each screen reports which screen it was and its slowest API answer; 画面の評価 shows them per screen.

Owner 2026-11-29: show, per screen, API answers and the time until images are drawn, measured in the
viewer's browser, against 40 ms and 200 ms. The reports are read off the page's POSTs to
/m/client-timing; the view reads a synthetic /api/client-timing/screens. Run after `npm run build`."""
import importlib.util, json
from pathlib import Path
from urllib.parse import urlparse
spec=importlib.util.spec_from_file_location('grid_fixture',Path(__file__).with_name('mobile-image-grid.browser.py'))
g=importlib.util.module_from_spec(spec);spec.loader.exec_module(g)

SCREENS=dict(days=7,available=True,target_ms=40,issue_ms=200,screens=[
    dict(screen='/',n=412,timed_out=2,api_p50=31.0,api_p95=88.0,media_p50=420.0,media_p95=2600.0,last_at=None),
    dict(screen='/post/[id]',n=133,timed_out=0,api_p50=24.0,api_p95=37.0,media_p50=180.0,media_p95=640.0,last_at=None),
    dict(screen='/tagger-dashboard',n=21,timed_out=0,api_p50=158.0,api_p95=410.0,media_p50=60.0,media_p95=95.0,last_at=None),
])
fixture_response=g.response
def response(url):
    path=urlparse(url).path
    if path=='/api/client-timing/screens':return SCREENS
    if path=='/api/tagger-dashboard/evaluation':
        return dict(criteria=[],reports=[],reviewed_revision='0'*40,scope='',current_revision='0'*40,definition_matches=True,viewer_id=1,canonical_url=None)
    if path=='/api/tagger-dashboard/evaluation/comments':return dict(comments=[],before=None)
    return fixture_response(url)
g.response=response
REPORTS=[]


def exercise(context,base,width,mobile,evidence):
    REPORTS.clear()
    page=context.new_page();page.on('pageerror',lambda e:g.ERRORS.append(str(e)))
    page.goto(base+'/?q=fixture_artist',wait_until='networkidle');page.wait_for_selector('.grid .thumb[data-history-id]')
    page.wait_for_function('()=>true');page.wait_for_timeout(1500)
    load=[r for r in REPORTS if r['kind']=='load']
    assert load and load[0]['screen']=='/' and isinstance(load[0].get('api_ms'),(int,float)) and load[0]['api_ms']>0,REPORTS
    asked=[]
    page.on('request',lambda r:'/api/client-timing/screens' in r.url and asked.append(r.url))
    page.goto(base+'/tagger-dashboard#tags',wait_until='networkidle')   # the pane is mounted but hidden: nothing asked
    page.wait_for_timeout(500)
    assert not asked,('the hidden pane asked for timings',asked)
    page.goto(base+'/tagger-dashboard#evaluation',wait_until='networkidle')   # the owner's 評価ページ
    page.wait_for_selector('.timings .rows li')
    page.wait_for_timeout(800)
    status=[r for r in REPORTS if r.get('screen')=='/tagger-dashboard']
    assert status and status[0]['kind']=='load',REPORTS
    rows=page.locator('.timings .rows li').all_inner_texts()
    assert len(rows)==3 and '/tagger-dashboard' in rows[2] and '200 ms 超' in rows[2] and '課題' in rows[0],rows
    if evidence:page.screenshot(path=str(evidence/f'screen-timings-{width}.png'),full_page=True)
    # A link to another screen is a 'navigate' measurement named by the route it lands on.
    page.locator('a.logo').click();page.wait_for_url('**/');page.wait_for_selector('.grid .thumb[data-history-id]',timeout=10000)
    for _ in range(100):   # the report leaves once every image in view is drawn
        if any(r['kind']=='navigate' for r in REPORTS):break
        page.wait_for_timeout(100)
    nav=[r for r in REPORTS if r['kind']=='navigate']
    assert nav and nav[-1]['screen']=='/' and 'api_count' in nav[-1],[(r['kind'],r.get('screen'),r.get('path'),r.get('filled_ms'),r.get('timed_out')) for r in REPORTS]+[page.url]
    page.close()
    return dict(width=width,load=load[0].get('api_ms'),navigate={k:nav[-1].get(k) for k in ('screen','api_ms','api_count','filled_ms')})


def main():
    import os,socket,subprocess,tempfile,threading,time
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
                        if url.path=='/m/client-timing':
                            REPORTS.append(json.loads(request.request.post_data or '{}'));return request.fulfill(status=204,body='')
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
