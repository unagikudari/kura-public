"""#289: the review screen at the representative widths (360 430 820 932 1440) — the page never scrolls sideways and
nothing on the top bar or the answer bar is cut off; a tag name, the post link and the notes wrap onto a second line.
Built markup with a synthetic PNG; no archive media or live judgment writes."""
import importlib.util,hashlib
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
spec=importlib.util.spec_from_file_location('review',Path(__file__).with_name('candidate-review-mobile.browser.py'));r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
PNG=r.png(600,900);SHA=hashlib.sha256(PNG).hexdigest()
TAG='a_rather_long_synthetic_tag_name_for_width'
CUT="""sel=>[...document.querySelectorAll(sel)].filter(e=>{const b=e.getBoundingClientRect();return b.width>0&&b.height>0&&(b.right>innerWidth+1||b.left<-1)}).map(e=>e.tagName+'.'+(typeof e.className==='string'?e.className:''))"""
def exercise(context,base,width,phone,evidence):
 p=context.new_page();errors=[];ref='c'*64
 p.on('pageerror',lambda e:errors.append(str(e)));p.route('**/m/client-timing',lambda q:q.fulfill(status=204))
 def route(q):
  parts=q.request.url.split('/tagger-review/')[1].split('?')[0].split('/')
  if q.request.method!='GET':return q.fulfill(status=405,json={})
  if len(parts)==1:return q.fulfill(json=dict(queue_sha256=ref,tag=TAG,purpose='candidate_evaluation',post_ids=[101,102,103],decisions={},remaining=3,excluded_count=2,quality_granted=False))
  pid=int(parts[2]);return q.fulfill(json=dict(context=dict(queue_sha256=ref,post_id=pid,tag_present=True,tag_id=1,pin={'state':'present'},display_sha256=SHA),context_sha256='b'*64,previous_judgment=None,content_url=f'/api/post/{pid}/content'))
 p.route('**/m/tagger-review/**',route);p.route('**/m/post/*/content',lambda q:q.fulfill(body=PNG,content_type='image/png'))
 p.goto(base+'/tagger-review/'+ref,wait_until='networkidle')
 expect(p.locator('.image-stage img[alt="判定対象の画像"]')).to_be_visible();expect(p.locator('.tag-name')).to_have_text(TAG)
 overflow=p.evaluate('document.documentElement.scrollWidth-document.documentElement.clientWidth')
 assert overflow<=0,(width,overflow)
 cut=p.evaluate(CUT,'.topbar *, .decision-bar *')
 assert not cut,(width,cut[:6])
 if evidence:p.screenshot(path=str(evidence/f'review-width-{width}.png'))
 assert not errors,errors;p.close();return dict(width=width,page_overflow=overflow,cut=0)
f.WIDTHS=(360,430,820,932,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
