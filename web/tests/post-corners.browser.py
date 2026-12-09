"""#385 (docs/notes/ui-layout-scroll.md §3): the marks over a picture in the post viewer — annotate, #id, favourite and
the pool links — are laid out by the Corners part: each stays inside its picture and no two sit on each other (the
pool links and the reconstruction mark shared the top right). Widths 390 and 1440. Built markup, synthetic API."""
import importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
GRID=f.f.f
GRID.POSTS[0].update(pools=[dict(id=7,names=['a_synthetic_pool_with_a_long_name'],postCount=3),dict(id=8,names=['second_pool'],postCount=2)])
MARKS='.ov-annot,.ov-id,.ov-fav,.ov-pool,.ov-cz,.ov-recon,.v-mark'
def exercise(context,base,width,phone,evidence):
 p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 pid=GRID.POSTS[0]['id']
 p.goto(base+f'/post/{pid}?idx=0&mode=manga',wait_until='networkidle');p.wait_for_selector('.item .ov-fav')
 found=p.evaluate("""(sel)=>{const item=document.querySelector('.item');const b=item.getBoundingClientRect();
   const marks=[...item.querySelectorAll(sel)].filter(m=>getComputedStyle(m).display!=='none'&&m.getBoundingClientRect().width>0)
     .map(m=>{const r=m.getBoundingClientRect();return {cls:m.className.split(' ')[0],l:r.left,t:r.top,r:r.right,b:r.bottom}});
   return {box:{l:b.left,t:b.top,r:b.right,b:b.bottom},marks}}""",MARKS)
 b=found['box'];ms=found['marks']
 kinds={m['cls'] for m in ms}
 assert {'ov-annot','ov-id','ov-fav','ov-pool'}<=kinds,kinds
 for m in ms:assert m['l']>=b['l']-1 and m['t']>=b['t']-1 and m['r']<=b['r']+1 and m['b']<=b['b']+1,('a mark leaves its picture',width,m,b)
 for i in range(len(ms)):
  for j in range(i+1,len(ms)):
   x,y=ms[i],ms[j]
   assert not(min(x['r'],y['r'])-max(x['l'],y['l'])>1 and min(x['b'],y['b'])-max(x['t'],y['t'])>1),('two marks on each other',width,x,y)
 if evidence:p.screenshot(path=str(evidence/f'post-corners-{width}.png'))
 assert not errors,errors;p.close()
 return dict(width=width,marks=sorted(kinds))
f.WIDTHS=(390,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
