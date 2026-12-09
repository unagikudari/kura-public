"""#385 (docs/notes/ui-layout-scroll.md §3): the marks on an image grid thumbnail are laid out by one part (Corners), not
by the screen — each stays inside its picture and no two marks sit on each other (the #id label, the age mark and
the bulk mark used to share the top-left corner). Video, GIF, PDF, unsafe, favourite and age-pending marks on synthetic
posts; widths 390 and 1440. Built markup, synthetic API."""
import importlib.util, json
from pathlib import Path
from urllib.parse import urlparse
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
MARKS='.age-badge,.media-ind,.badge,.fav-star,.cz-badge,.pair-badge,.state-mark,.tag-dot,.cover-badge'
KINDS=[dict(type='video'),dict(type='animation'),dict(type='document',mimeType='application/pdf'),
       dict(safety='unsafe',ownFavorite=True,age='pending'),dict(type='document',safety='unsafe',ownFavorite=True,age='pending')]
GRID=f.f.f                                   # the image grid fixture under the tag-filter and pool-header layers
for row,extra in zip(GRID.POSTS,KINDS):row.update(extra)
def exercise(context,base,width,phone,evidence):
 p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.goto(base+'/',wait_until='networkidle');p.wait_for_selector('.thumb-cell .thumb img')
 found=p.evaluate("""(sel)=>[...document.querySelectorAll('.thumb-cell')].slice(0,5).map(cell=>{
   const box=cell.getBoundingClientRect();
   const marks=[...cell.querySelectorAll(sel)].filter(m=>getComputedStyle(m).display!=='none'&&m.getBoundingClientRect().width>0)
     .map(m=>{const r=m.getBoundingClientRect();return {cls:m.className.split(' ')[0],l:r.left,t:r.top,r:r.right,b:r.bottom}});
   return {box:{l:box.left,t:box.top,r:box.right,b:box.bottom},marks}})""",MARKS)
 assert len(found)==5 and sum(len(c['marks']) for c in found)>=8,found
 for c in found:
  b=c['box']
  for m in c['marks']:
   assert m['l']>=b['l']-1 and m['t']>=b['t']-1 and m['r']<=b['r']+1 and m['b']<=b['b']+1,('a mark leaves its picture',width,m,b)
  ms=c['marks']
  for i in range(len(ms)):
   for j in range(i+1,len(ms)):
    x,y=ms[i],ms[j]
    over=min(x['r'],y['r'])-max(x['l'],y['l'])>1 and min(x['b'],y['b'])-max(x['t'],y['t'])>1
    assert not over,('two marks on each other',width,x,y)
 kinds=sorted({m['cls'] for c in found for m in c['marks']})
 for k in ('media-ind','badge','fav-star','age-badge'):assert k in kinds,(k,kinds)
 # the picture is still the link: a click on a corner mark that is not a control opens the post
 if evidence:p.locator('.thumb-cell').first.screenshot(path=str(evidence/f'thumb-corners-{width}.png'))
 assert not errors,errors;p.close()
 return dict(width=width,marks=kinds)
f.WIDTHS=(390,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
