"""Zip drops (owner 2026-12-01): a dropped zip uploads its images and videos like a folder,
one member read at a time; unsupported and nested-zip members are counted and dropped, a
broken zip says why. Archives are written by Python's zipfile. Synthetic writes only."""
import base64
import importlib.util
import io
import zipfile
from pathlib import Path
from playwright.sync_api import expect
spec=importlib.util.spec_from_file_location('fixture',Path(__file__).with_name('compact-tag-filter.browser.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)

def archive():
 inner=io.BytesIO()
 with zipfile.ZipFile(inner,'w') as z:z.writestr('deep.jpg',b'deep')
 out=io.BytesIO()
 with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z:
  z.writestr('第1話/10.jpg',b'ten'*500)
  z.writestr('第1話/2.jpg',b'two'*500)
  z.writestr(zipfile.ZipInfo('第1話/'),b'')
  z.writestr('第1話/読んでね.txt',b'note')
  z.writestr('おまけ.zip',inner.getvalue())
  z.writestr('動画/clip.webm',b'webm'*300,compress_type=zipfile.ZIP_STORED)
 return out.getvalue()

PAYLOADS={'10.jpg':b'ten'*500,'2.jpg':b'two'*500,'clip.webm':b'webm'*300}

def drop(page,files):
 page.evaluate('''files=>{
  const list=files.map(([name,type,b64])=>new File([Uint8Array.from(atob(b64),c=>c.charCodeAt(0))],name,{type}));
  const event=new DragEvent('drop',{bubbles:true,cancelable:true});
  Object.defineProperty(event,'dataTransfer',{value:{types:['Files'],files:list,items:[]}});
  window.dispatchEvent(event);
 }''',[[n,t,base64.b64encode(b).decode()] for n,t,b in files])

def exercise(context,base,width,phone,evidence):
 page=context.new_page();uploads=[]
 def upload(route):
  body=route.request.post_data_buffer or b''
  name=next(n for n in PAYLOADS if f'filename="{n}"'.encode() in body)
  assert PAYLOADS[name] in body,name          # the member's own bytes, decompressed
  uploads.append(name);route.fulfill(json={'id':1000+len(uploads)})
 page.route('**/m/posts?*',upload)
 page.goto(base+'/?q=',wait_until='networkidle')
 panel=page.get_by_role('region',name='ファイル取り込み')
 drop(page,[('本棚.zip','application/zip',archive())])
 expect(panel.get_by_text('取り込み完了',exact=True)).to_be_visible()
 assert uploads==['clip.webm','2.jpg','10.jpg'],uploads     # natural order of 本棚.zip/<path>: 動画/ before 第1話/
 for text in ['追加 3','対象外 2']:expect(panel.locator('.counts')).to_contain_text(text)
 assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
 if evidence:page.screenshot(path=str(evidence/f'zip-drop-{width}.png'))
 panel.get_by_role('button',name='取り込み結果を閉じる').click();expect(panel).to_have_count(0)
 good=archive()
 drop(page,[('壊れた.zip','application/zip',good[:len(good)-40]),('偽物.zip','',b'not a zip')])
 alert=panel.get_by_role('alert')
 expect(alert).to_contain_text('壊れた.zip: zip を読めません');expect(alert).to_contain_text('偽物.zip')
 expect(alert).to_contain_text('取り込める画像・動画がありません。')
 assert len(uploads)==3
 assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
 if evidence:page.screenshot(path=str(evidence/f'zip-drop-broken-{width}.png'))
 panel.get_by_role('button',name='取り込み結果を閉じる').click()
 page.close();return dict(width=width,members_uploaded=uploads,skipped_counted=True,nested_zip_not_opened=True,broken_zip_reason=True)
f.exercise=exercise
if __name__=='__main__':f.main()
