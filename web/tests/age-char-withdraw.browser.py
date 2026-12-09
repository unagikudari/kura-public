"""#334: on the age check's character view the owner withdraws a question whose tag is not a character
(「キャラでない — 取り下げ」); the row leaves the list. Built markup, synthetic rows, the one POST captured."""
import importlib.util,json
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
CHARS=[dict(key='multiple_views',label='multiple_views',state='unrecorded',reason=None,question_id=153,evidence={},asked_by='migration',asked_at='2026-12-05T00:00:00',evidence_minor=False),
       dict(key='synthetic_character',label='synthetic character',state='unrecorded',reason=None,question_id=None,evidence={},asked_by=None,asked_at=None,evidence_minor=False)]
def exercise(context,base,width,phone,evidence):
 context.set_extra_http_headers({'Accept-Language':'ja-JP,ja;q=0.9'})
 p=context.new_page();posts=[];errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.route('**/age/queue?**',lambda q:q.fulfill(json=dict(rows=[],total=0,facets={'reason':{}},can_answer=True)))
 p.route('**/api/characters?**',lambda q:q.fulfill(json=dict(rows=CHARS,total=2,facets={'state':{}},can_answer=True)))
 def wd(q):posts.append(('/'.join(q.request.url.split('/')[-4:]),json.loads(q.request.post_data)));q.fulfill(json={'withdrawn':153})
 p.route('**/characters/questions/*/withdraw',wd)
 p.goto(base+'/dashboards/age',wait_until='networkidle')
 p.locator('[data-age-view="chars"]').click()
 expect(p.locator('[data-char-withdraw]')).to_have_count(1)            # only a row with an open question
 b=p.locator('[data-char-withdraw="153"]')
 if phone:assert b.bounding_box()['height']>=44
 b.click()
 expect(p.locator('[data-char="multiple_views"]')).to_have_count(0)
 assert posts==[('characters/questions/153/withdraw',{'reason':'キャラでない (owner)'})],posts
 assert not errors,errors;p.close()
 return dict(width=width,posted=len(posts))
f.WIDTHS=(360,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
