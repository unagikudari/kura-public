"""An edit that reorders or shrinks the listing under the reader never breaks the grid.

Owner 2026-11-29: editing a tag and then scrolling showed SvelteKit's 500 page. The edit
moves a post (last-edit order, or it starts or stops matching the query), so offsets
fetched after it are shifted against the rows already held: a post could sit at two
indexes and the keyed grid threw. Run after `cd web && npm run build`."""
import importlib.util
from pathlib import Path
from urllib.parse import parse_qs,urlparse
spec=importlib.util.spec_from_file_location('grid_fixture',Path(__file__).with_name('mobile-image-grid.browser.py'))
g=importlib.util.module_from_spec(spec);spec.loader.exec_module(g)

# More rows than the window holds, so pages are fetched after each edit. Served to SSR
# (the fixture's Handler) and to the browser alike; edits change it in place.
live=[g.post(i) for i in range(1500)]
fixture_response=g.response
def response(url):
    parsed=urlparse(url)
    if parsed.path!='/api/posts':return fixture_response(url)
    q=parse_qs(parsed.query);offset=int(q.get('offset',['0'])[0]);limit=int(q.get('limit',['40'])[0])
    return dict(results=live[offset:offset+limit],total=len(live),offset=offset,limit=limit,query=q.get('query',[''])[0])
g.response=response

SHOWN='''() => {
  const s=document.querySelector('.vscroll'),r=s.getBoundingClientRect();
  return [...s.querySelectorAll('.grid .thumb[data-history-id]')].filter(e=>{
    const b=e.getBoundingClientRect();return b.bottom>r.top+1&&b.top<r.bottom-1;}).map(e=>Number(e.dataset.historyId));
}'''
SETTLED='''() => {
  const s=document.querySelector('.vscroll'); if(!s)return false;
  const r=s.getBoundingClientRect();
  const tiles=[...s.querySelectorAll('.grid > *')].filter(e=>{const b=e.getBoundingClientRect();return b.bottom>r.top+1&&b.top<r.bottom-1;});
  return tiles.length>0&&tiles.every(e=>e.querySelector('.thumb[data-history-id]'));
}'''
ALL_IDS="() => [...document.querySelectorAll('.grid .thumb[data-history-id]')].map(e=>Number(e.dataset.historyId))"


def exercise(context,base,width,mobile,evidence):
    live[:]=[g.post(i) for i in range(1500)]
    page=context.new_page();page.on('pageerror',lambda e:g.ERRORS.append(str(e)))
    console=[];page.on('console',lambda m:m.type in('error','warning') and console.append(m.text[:300]))
    page.goto(base+'/?q=fixture_artist',wait_until='networkidle')
    page.wait_for_function(SETTLED)
    scroller=page.locator('.vscroll')
    def scroll_to(fraction):
        scroller.evaluate('(e,f)=>e.scrollTop=e.scrollHeight*f',fraction)
        page.wait_for_timeout(120)
        try:page.wait_for_function(SETTLED,timeout=8000)
        except Exception as e:
            raise AssertionError(dict(fraction=fraction,page_errors=g.ERRORS,console=console[-6:],
                                      title=page.title(),body=page.evaluate("()=>document.body.innerText.slice(0,300)"))) from e
        ids=page.evaluate(ALL_IDS)
        assert len(ids)==len(set(ids)),('a post shown twice',sorted(i for i in ids if ids.count(i)>1))
        assert not g.ERRORS,g.ERRORS
        return page.evaluate(SHOWN)
    def scroll_on(screens):
        # The reader's own scrolling: one screen at a time, so each new page lands next to
        # rows already drawn (where a shifted page used to repeat a post).
        for _ in range(screens):
            scroller.evaluate('e=>e.scrollTop+=e.clientHeight')
            scroll_to(scroller.evaluate('e=>e.scrollTop/e.scrollHeight'))
    scroll_to(.02)
    # 1. an edit moves a post the reader has not reached yet to the top (last-edit order,
    #    or a tag added makes it match): every later offset is shifted by one.
    live.insert(0,live.pop(900))
    scroll_on(12)
    for f in (.35,.6,.95,.5,0):
        scroll_to(f)
    # 2. an edit removes posts the reader already passed (a tag taken off): total shrinks.
    scroll_to(.45)
    anchor=scroller.evaluate('e=>e.scrollTop')
    del live[3:9]
    scroll_on(12)
    for f in (.7,1,.2):
        scroll_to(f)
    # 3. both at once, seen by a page fetched elsewhere (rows not held yet): the rows held from
    #    before are refetched when the reader returns to them, at the same position.
    scroller.evaluate('(e,t)=>e.scrollTop=t',anchor);page.wait_for_function(SETTLED)
    live.insert(0,live.pop(200));del live[10:12]
    shown=scroll_to(.27);scroll_to(anchor/scroller.evaluate('e=>e.scrollHeight'))
    assert abs(scroller.evaluate('e=>e.scrollTop')-anchor)<2
    # The rows in view match the server's current order once refilled.
    page.evaluate("()=>document.querySelector('.vscroll').dispatchEvent(new Event('scroll'))")
    page.wait_for_timeout(300);page.wait_for_function(SETTLED)
    ids=page.evaluate(ALL_IDS)
    assert len(ids)==len(set(ids)),ids
    # The rows in view show the server's current order once refetched, at their indexes.
    page.wait_for_function('''order => {
      const s=document.querySelector('.vscroll'),r=s.getBoundingClientRect();
      const tiles=[...s.querySelectorAll('.grid .thumb[data-history-id]')].filter(e=>{const b=e.getBoundingClientRect();return b.bottom>r.top+1&&b.top<r.bottom-1;});
      return tiles.length>0&&tiles.every(e=>order[Number(e.dataset.historyIndex)]===Number(e.dataset.historyId));
    }''',arg=[p['id'] for p in live],timeout=8000)
    if evidence:page.screenshot(path=str(evidence/f'grid-list-shift-{width}.png'))
    page.close()
    return dict(width=width,shown_after_edits=len(shown),no_duplicates=True,page_errors=0)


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
                    context.add_cookies([dict(name='kura_session',value=g.session_cookie(),url=base),dict(name='kura_cachefix1',value='1',url=base)])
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
