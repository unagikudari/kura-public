"""Pool cards put their marks in the card's corners (#385, Corners): the id, count and censor marks on the left, the
source and kind badges on the right, one under another — none outside the card, none on top of another (the kind
badges all sat at the same spot before, so a pool with two drew one over the other).

Uses actual compiled CSS and the synthetic pool fixture; CHROMIUM and EVIDENCE_DIR follow sibling fixtures.
"""
import importlib.util
from pathlib import Path
from playwright.sync_api import expect

spec=importlib.util.spec_from_file_location('pool_fixture',Path(__file__).with_name('compact-pool-header.browser.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)

MARKS='.pool-id,.pool-count-badge,.pool-cz,.pool-source-badge,.pool-kind-badge'


def exercise(context,base,width,phone,evidence):
    page=context.new_page();page.on('pageerror',lambda e:f.f.ERRORS.append(str(e)))
    page.goto(base+'/?mode=pools',wait_until='networkidle')
    expect(page.locator('.pool-card').first).to_be_visible()
    # two kind badges and a source badge on the first card: the case that overlapped
    page.evaluate("""()=>{const c=document.querySelector('.pool-card .corners .tr');if(!c)return;
      for(const t of ['DL','R18']){const s=document.createElement('span');s.className=c.querySelector('.pool-kind-badge')?.className||'pool-kind-badge';s.textContent=t;c.append(s)}}""")
    r=page.evaluate("""(sel)=>[...document.querySelectorAll('.pool-card')].map(card=>{const b=card.getBoundingClientRect();
      const ms=[...card.querySelectorAll(sel)].filter(m=>getComputedStyle(m).display!=='none'&&m.getBoundingClientRect().width>0).map(m=>m.getBoundingClientRect());
      let out=0,over=0;for(const m of ms){if(m.left<b.left-1||m.top<b.top-1||m.right>b.right+1||m.bottom>b.bottom+1)out++}
      for(let i=0;i<ms.length;i++)for(let j=i+1;j<ms.length;j++){const x=ms[i],y=ms[j];if(Math.min(x.right,y.right)-Math.max(x.left,y.left)>1&&Math.min(x.bottom,y.bottom)-Math.max(x.top,y.top)>1)over++}
      return {marks:ms.length,outside:out,overlap:over}})""",MARKS)
    assert r and r[0]['marks']>=4,r
    assert all(c['outside']==0 and c['overlap']==0 for c in r),r
    # the card is still one link: a click on a corner mark opens the pool
    page.locator('.pool-card').first.locator('.pool-id').click()
    page.wait_for_function('()=>(new URL(location.href).searchParams.get("q")||"").startsWith("pool:")')
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    return {'width':width,'cards':r}


f.exercise=exercise
if __name__=='__main__':f.main()
