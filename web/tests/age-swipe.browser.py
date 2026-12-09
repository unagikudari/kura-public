"""Owner 12-06: the phone's age card answers by swiping — right = not a child, left = a child, up = don't know — only
past 30% of the width; a short drag answers nothing; 取り消し brings the last card back for 10 s. Built markup,
synthetic pictures, the answer POSTs captured (nothing reaches a database)."""
import importlib.util,json
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
spec=importlib.util.spec_from_file_location('review',Path(__file__).with_name('candidate-review-mobile.browser.py'));r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
PNG=r.png(600,900)
def row(i):return dict(post_id=i,reasons=['tagger_youth_tag'],question_id=i,asked_at='2026-12-06T09:00:00',asked_by='tagger',
                       evidence={'tags':"['synthetic_tag']"},note='',thumbnail_url='')
def exercise(context,base,width,phone,evidence):
 context.set_extra_http_headers({'Accept-Language':'ja-JP,ja;q=0.9'})
 p=context.new_page();answers=[];errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.route('**/age/queue?**',lambda q:q.fulfill(json=dict(rows=[row(i) for i in (101,102,103,104)],total=4,facets={'reason':{'tagger_youth_tag':4}},can_answer=True)))
 p.route('**/api/characters?**',lambda q:q.fulfill(json=dict(rows=[],total=0,facets={},can_answer=True)))
 p.route('**/post/*/content',lambda q:q.fulfill(body=PNG,content_type='image/png'))
 def ans(q):
  b=json.loads(q.request.post_data);answers.append((b.get('post_id'),b.get('verdict') or b.get('answer')))
  q.fulfill(json={'post_id':b.get('post_id'),'answers':[{'id':1000+len(answers)}]})
 retracts=[]
 def rt(q):retracts.append(int(q.request.url.rstrip('/').split('/')[-2]));q.fulfill(json={'retracted':retracts[-1],'state':'pending','answers':[]})
 p.route('**/age/answers',ans);p.route('**/age/answers/*/retract',rt)
 p.goto(base+'/dashboards/age',wait_until='networkidle')
 expect(p.locator('[data-age-card="101"]')).to_be_visible()
 box=p.locator('[data-age-swipe]').last.bounding_box();cx=box['x']+box['width']/2;cy=box['y']+box['height']/2
 def drag(ddx,ddy,shot=None):
  p.mouse.move(cx,cy);p.mouse.down();steps=8
  for k in range(1,steps+1):p.mouse.move(cx+ddx*k/steps,cy+ddy*k/steps)
  if shot and evidence:p.screenshot(path=str(evidence/f'age-swipe-{shot}-{width}.png'))
  p.mouse.up();p.wait_for_timeout(450)
 drag(width*0.12,0)                                         # short: brought back, no answer
 expect(p.locator('[data-age-card="101"]')).to_be_visible();assert answers==[],answers
 drag(width*0.45,0,'right')                                 # right: not a child
 expect(p.locator('[data-age-card="102"]')).to_be_visible()
 drag(-width*0.45,0,'left')                                 # left: a child
 expect(p.locator('[data-age-card="103"]')).to_be_visible()
 p.locator('[data-age-undo]').click()                        # 取り消し: 102 comes back
 expect(p.locator('[data-age-card="102"]')).to_be_visible()
 drag(0,-width*0.45,'up')                                   # up: don't know (a correction of 102)
 expect(p.locator('[data-age-card="103"]')).to_be_visible()
 assert answers==[(101,'not_child'),(102,'child'),(102,'unknown')],answers
 assert retracts==[1002],retracts                            # 取り消し took the answer back (pending again)
 assert not errors,errors;p.close()
 return dict(width=width,answers=len(answers))
f.WIDTHS=(390,430)
f.exercise=exercise
if __name__=='__main__':f.main()
