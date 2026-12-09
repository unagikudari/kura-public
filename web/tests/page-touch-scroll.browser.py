"""Owner 12-06: 『上下左右のスクロールが効かない』. Six screens wrote :global(html, body) { overflow: hidden }; Svelte keeps a
screen's CSS once loaded, so after the image grid every page froze. A screen holds the page still only through
ViewportLock: while the grid is open <html> is locked, and after a client-side move to another page a finger moves
that page again — vertically, and a wide table sideways inside its own box. Touch events through CDP (a real drag;
synthesizeScrollGesture does nothing in headless). Built markup, synthetic API."""
import importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)

MOVED="()=>scrollY+[...document.querySelectorAll('*')].reduce((s,e)=>s+e.scrollTop,0)"   # the window or the screen's own box

def drag(cdp,x,y,dx,dy):
 cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
 for i in range(1,16):cdp.send('Input.dispatchTouchEvent',{'type':'touchMove','touchPoints':[{'x':x+dx*i/15,'y':y+dy*i/15}]})
 cdp.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})

def exercise(context,base,width,phone,evidence):
 p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)));cdp=context.new_cdp_session(p)
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.goto(base+'/',wait_until='networkidle')
 locked=p.evaluate("()=>[document.documentElement.dataset.viewportLock,getComputedStyle(document.documentElement).overflowY]")
 assert locked==['1','hidden'],locked                                  # the grid scrolls inside itself, the page holds still
 # a client-side move to an ordinary page (SvelteKit intercepts the click): the grid unmounts, its CSS stays loaded
 p.evaluate("()=>{const a=document.createElement('a');a.href='/settings';a.id='go';document.body.append(a);a.click()}")
 p.wait_for_url('**/settings');p.wait_for_load_state('networkidle')
 assert p.evaluate("()=>document.documentElement.dataset.viewportLock")is None
 assert p.evaluate("()=>getComputedStyle(document.documentElement).overflowY")!='hidden'
 p.evaluate("""()=>{const m=document.querySelector('main')||document.body;
   const tall=document.createElement('div');tall.style.height='3000px';tall.id='tall';m.append(tall);
   const box=document.createElement('div');box.id='wide';box.style.overflowX='auto';box.style.maxWidth='100%';
   box.innerHTML='<table><tr><td style="min-width:1600px;height:80px">wide</td></tr></table>';m.prepend(box);}""")
 p.evaluate("scrollTo(0,0)");p.wait_for_timeout(100);before=p.evaluate(MOVED)
 drag(cdp,width/2,600,0,-300);p.wait_for_timeout(300)
 assert p.evaluate(MOVED)-before>100,('the page did not move under a finger',p.evaluate(MOVED)-before)
 p.locator('#wide').scroll_into_view_if_needed();p.wait_for_timeout(100)
 b=p.locator('#wide').bounding_box()
 drag(cdp,width/2,b['y']+b['height']/2,-150,0);p.wait_for_timeout(300)
 assert p.evaluate("document.getElementById('wide').scrollLeft")>50,'the wide table did not move inside its box'
 assert p.evaluate('document.documentElement.scrollWidth<=innerWidth+1')   # and the page itself does not run sideways
 if evidence:p.screenshot(path=str(evidence/f'page-touch-scroll-{width}.png'))
 assert not errors,errors;p.close()
 return dict(width=width,locked_on_grid=True,page_moves=True,table_moves=True)
f.WIDTHS=(390,)
f.exercise=exercise
if __name__=='__main__':f.main()
