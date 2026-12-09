"""Owner 12-06: the verify-pool switch on the header's second row carries its words (「検証 pool: 表示 / 隠す」) next
to the eye on a desktop; it asks the pool list again with hide_verify=true. Built markup, synthetic API."""
import importlib.util
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'));f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
def exercise(context,base,width,phone,evidence):
 context.set_extra_http_headers({'Accept-Language':'ja-JP,ja;q=0.9'})
 p=context.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.route('**/client-timing',lambda q:q.fulfill(status=204))
 p.route('**/pools?**',lambda q:q.fulfill(json=dict(results=[],total=0,offset=0,limit=60)))
 p.goto(base+'/?mode=pools',wait_until='networkidle')
 b=p.locator('button.verify-toggle')
 expect(b).to_contain_text('検証 pool: 表示')
 bb=b.bounding_box();assert bb['x']+bb['width']<=width+1,bb
 if evidence:p.screenshot(path=str(evidence/f'pool-verify-label-{width}.png'))
 with p.expect_request(lambda r:'hide_verify=true' in r.url):b.click()
 expect(b).to_contain_text('検証 pool: 隠す');b.click()
 assert not errors,errors;p.close()
 return dict(width=width)
f.WIDTHS=(1024,1440)
f.exercise=exercise
if __name__=='__main__':f.main()
