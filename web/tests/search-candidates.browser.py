"""#403 (docs/notes/search-character-candidates.md; owner 12-06 『Include, mark them』): the image grid asks the API for
character candidates by default; a post matched only as a candidate carries a 候 mark in its top-left corner, inside
its picture and clear of the other marks; the filter menu's 「キャラ候補も含める」 is on by default, and turning it off
is kept (cookie) and makes the grid ask for confirmed tags only. Built markup, synthetic API; widths 390 and 1440."""
import importlib.util
from pathlib import Path
from urllib.parse import urlparse, parse_qs
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
GRID=f.f.f
GRID.POSTS[0].update(candidateMatch=[dict(tag='synthetic_character',score=0.72)],age='pending')
ASKED=[]
_response=GRID.response
def response(url):
 u=urlparse(url)
 if u.path=='/api/posts':ASKED.append(parse_qs(u.query).get('candidates',['0'])[0])
 return _response(url)
GRID.response=response
MARKS='.cand-mark,.age-badge,.post-id-label,.media-ind,.badge,.fav-star,.state-mark,.tag-dot'
def exercise(context,base,width,phone,evidence):
 context.add_cookies([dict(name='kura_cand',value='1',url=base)]);ASKED.clear()   # each width starts with the default
 p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.goto(base+'/',wait_until='networkidle');p.wait_for_selector('.thumb-cell .thumb img')
 assert ASKED and ASKED[-1]=='1',ASKED                               # on by default
 cell=p.locator('.thumb-cell').first
 mark=cell.locator('[data-candidate-match]')
 assert mark.inner_text()=='候' and 'synthetic_character 0.72' in mark.get_attribute('title')
 geo=cell.evaluate("""(c,sel)=>{const b=c.getBoundingClientRect();const ms=[...c.querySelectorAll(sel)].filter(m=>m.getBoundingClientRect().width>0).map(m=>m.getBoundingClientRect());
   let out=0,over=0;for(const m of ms){if(m.left<b.left-1||m.top<b.top-1||m.right>b.right+1||m.bottom>b.bottom+1)out++}
   for(let i=0;i<ms.length;i++)for(let j=i+1;j<ms.length;j++){const x=ms[i],y=ms[j];if(Math.min(x.right,y.right)-Math.max(x.left,y.left)>1&&Math.min(x.bottom,y.bottom)-Math.max(x.top,y.top)>1)over++}
   return {n:ms.length,out,over}}""",MARKS)
 assert geo['n']>=2 and geo['out']==0 and geo['over']==0,(width,geo)
 assert p.locator('.thumb-cell').nth(1).locator('[data-candidate-match]').count()==0   # a confirmed match: no mark
 p.locator('.filter-btn').click()
 box=p.locator('[data-include-candidates]');assert box.is_checked()
 ASKED.clear();box.click();p.wait_for_load_state('networkidle')
 for _ in range(50):                                                 # the server load's request lands on another thread
  if ASKED:break
  p.wait_for_timeout(100)
 assert ASKED and ASKED[-1]=='0',ASKED                               # off: confirmed tags only
 assert any(c['name']=='kura_cand' and c['value']=='0' for c in context.cookies())
 p.reload(wait_until='networkidle');p.locator('.filter-btn').click()
 assert not p.locator('[data-include-candidates]').is_checked()      # kept
 assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
 if evidence:cell.screenshot(path=str(evidence/f'search-candidates-{width}.png'))
 assert not errors,errors;p.close()
 return dict(width=width,asked=ASKED[-3:],geo=geo)
f.WIDTHS=(390,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
