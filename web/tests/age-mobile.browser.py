"""Owner 12-06: the age check on a phone — one picture at a time with the answers in a bar fixed at the bottom, each
44 px or taller and on the screen without scrolling; a browser not taken for the owner says why and offers sign-in.
Built markup with a synthetic PNG; no live answers."""
import importlib.util,json
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
spec=importlib.util.spec_from_file_location('review',Path(__file__).with_name('candidate-review-mobile.browser.py'));r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
PNG=r.png(600,900)
ROW=dict(post_id=101,reasons=['tagger_youth_tag'],question_id=7,asked_at='2026-12-06T09:00:00',asked_by='tagger',
         evidence={'from':'#1','tags':"['a_long_synthetic_youth_tag_name']",'loras':"['synthetic-lora-v1']"},note='',thumbnail_url='/api/post/101/thumbnail')
def exercise(context,base,width,phone,evidence):
 out={};context.set_extra_http_headers({'Accept-Language':'ja-JP,ja;q=0.9'})
 for owner in (True,False):
  p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
  p.route('**/client-timing',lambda q:q.fulfill(status=204))
  p.route('**/age/queue?**',(lambda o:lambda q:q.fulfill(json=dict(rows=[ROW,{**ROW,'post_id':102,'question_id':8}],total=2,facets={'reason':{'tagger_youth_tag':2}},can_answer=o)))(owner))
  p.route('**/api/characters?**',lambda q:q.fulfill(json=dict(rows=[],total=0,facets={},can_answer=False)))
  p.route('**/post/*/content',lambda q:q.fulfill(body=PNG,content_type='image/png'))
  p.route('**/age/tag-precision',lambda q:q.fulfill(json=dict(rows=[dict(tag='synthetic_age_tag',tag_id=1,sample_child=0,sample_not_child=19,precision=0.0,precision_low=0.0,precision_high=0.168,answered_posts=19,tagged_posts=35176)],computed_at='2026-12-06T12:00:00')))
  p.goto(base+'/dashboards/age',wait_until='networkidle')
  expect(p.locator('[data-age-one="101"]')).to_be_visible()
  overflow=p.evaluate('document.documentElement.scrollWidth-document.documentElement.clientWidth')
  assert overflow<=0,(width,overflow)
  if not owner:expect(p.locator('[data-age-precision-tag="synthetic_age_tag"]')).to_have_text('synthetic_age_tag: 抜き取り 19 のうち child 0 — precision 0% (0%–17%)、答え 19 / 35,176')
  if owner:
   cardmode=p.evaluate("matchMedia('(max-width: 56.25em)').matches")
   if cardmode:
    expect(p.locator('[data-age-card="101"]')).to_be_visible()
    pic=p.locator('[data-age-swipe] img').bounding_box();vh=p.viewport_size['height']
    out['image_share']=round(pic['height']/vh,3)
    assert pic['height']/vh>=0.8,(width,pic,vh)                                   # the picture is the card (owner 12-06)
    nat=p.evaluate("document.querySelector('[data-age-swipe] img').naturalWidth");assert nat==600,nat   # the viewing copy, not a thumbnail
    sb=p.locator('[data-age-swipe]').last.bounding_box();p.mouse.move(sb['x']+sb['width']/2,sb['y']+sb['height']/2)
    p.mouse.down();p.wait_for_timeout(750);p.mouse.up()                       # a long press: full size, pinch
    expect(p.locator('[data-age-zoom]')).to_be_visible();p.locator('.zoom-close').click()
   boxes=p.evaluate("""()=>[...document.querySelectorAll('[data-age-answer]')].map(b=>{const r=b.getBoundingClientRect();return {top:r.top,bottom:r.bottom,h:r.height,left:r.left,right:r.right}})""")
   assert len(boxes)==3,boxes
   for b in boxes:
    assert b['bottom']<=p.viewport_size['height']+1 and b['top']>=0,(width,b)     # reachable without scrolling
    assert b['right']<=width+1 and b['left']>=-1,(width,b)
    if phone:assert b['h']>=44,(width,b)
   if cardmode:expect(p.locator('[data-age-why]')).to_contain_text('タガーの youth タグ (推定) — a_long_synthetic_youth_tag_name · LoRA: synthetic-lora-v1')
  else:
   expect(p.locator('[data-age-answer]')).to_have_count(0)
   expect(p.locator('a.sign-in')).to_have_attribute('href','/login?next=/dashboards/age')
  if evidence:p.screenshot(path=str(evidence/f'age-mobile-{"owner" if owner else "viewer"}-{width}.png'))
  assert not errors,errors;p.close();out['owner' if owner else 'viewer']=dict(page_overflow=overflow,image_share=out.pop('image_share',None))
 # the way in from every screen: the header's entry with the count, on a page that is not the age check
 p=context.new_page();p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.route('**/age/waiting',lambda q:q.fulfill(json=dict(pending=78,can_answer=True)))
 p.goto(base+'/tags',wait_until='networkidle')
 entry=p.locator('[data-age-entry]');expect(entry).to_have_text('年齢の確認 78 件');expect(entry).to_have_attribute('href','/dashboards/age')
 b=entry.bounding_box();assert b['x']>=0 and b['x']+b['width']<=width+1 and b['y']>=0,(width,b)
 overflow=p.evaluate('document.documentElement.scrollWidth-document.documentElement.clientWidth');assert overflow<=0,(width,overflow)
 if evidence:p.screenshot(path=str(evidence/f'age-entry-{width}.png'))
 p.close();out['entry']=dict(x=round(b['x']),w=round(b['width']))
 return dict(width=width,**out)
f.WIDTHS=(360,430,820,932,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
