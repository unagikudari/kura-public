<script lang="ts">
 import Header from '#lib/components/Header.svelte';
 import ReviewCard from '#lib/components/ReviewCard.svelte';
 import Row from '#lib/layout/Row.svelte';
 import { onMount } from 'svelte';
 import { askAgeQuestion, getAge } from '#lib/api.ts';
 import TagMarks from '#lib/components/TagMarks.svelte';
 import DisagreementTotal from '#lib/components/DisagreementTotal.svelte';
 import { tagProvenance, type TagProvenance } from '#lib/tagProvenance.ts';
 import { takeReviewPrefetch } from '#lib/tagger/reviewPrefetch.ts';
 import { thumbnailLoader } from '#lib/thumbnailLoader.ts';
 import { goto } from '$app/navigation';
 import { page } from '$app/state';
 import { onDestroy, untrack } from 'svelte';
 import { MUT, fetchPost, fetchPosts, mediaUrl, fetchPostPinStates, fetchTagDetail, patchPost, putTagPin, deletePost } from '../../../lib/api';
 import { patchTagVersionAware } from '#lib/bulkTag.ts';
 import ThumbCategoryTags from '#lib/components/ThumbCategoryTags.svelte';
 import type { Post } from '#lib/types.ts';

 import { reviewRequestPath, reviewMediaPath } from '../../../lib/tagger/humanReviewTransport';
 import { HttpStatus, answerMayChange, planFor, refusalOf, reportReview, samePicture, withRetry } from '#lib/tagger/reviewRecovery.ts';
 let set:any=$state(null), image:any=$state(null), at=$state(0), busy=$state(false), error=$state(''), pending:any=$state(null), imageUrl=$state(''), imageReady=$state(false);
 // one line about what the screen did by itself (a resent answer, a retired set, a replaced image) — not an error
 let notice=$state('');
 // Direct (/3) requests never apply tags; a base comparison must not show the incumbent's tags.
 const evaluationOnly = $derived(['dedicated_candidate', 'base_comparison'].includes(set?.source_provenance?.kind) || set?.adjudication === true);
 let groupSelected = $state<string[]>([]);
 const groupKeys = "asdfghjk";
 let serial=0, activeRef='';
 // The sets visited in this tab, so ← on the first image goes back to the previous set (owner 2026-11-29 改善提案).
 const TRAIL='kura-review-trail';
 function readTrail():string[]{try{const v=JSON.parse(sessionStorage.getItem(TRAIL)||'[]');return Array.isArray(v)?v.filter((r:unknown)=>typeof r==='string'&&/^[a-f0-9]{64}$/.test(r as string)):[];}catch{return [];}}
 function writeTrail(v:string[]){try{sessionStorage.setItem(TRAIL,JSON.stringify(v.slice(-50)));}catch{}}
 let hasPrevious=$state(false);
 async function previousSet(){const trail=readTrail();const prev=trail.pop();if(!prev)return;writeTrail(trail);await goto(`/tagger-review/${prev}?at=last`);}
 function back(){if(at>0)void show(at-1);else if(hasPrevious)void previousSet();}
 function chooseOption(tag:string){
  if(!image?.group||busy||editingPin||!imageReady)return;
  // owner 2026-11-28: an answered option starts at its earlier answer and can be changed (a correction)
  if(groupSelected.includes(tag)){groupSelected=groupSelected.filter(value=>value!==tag);return;}
  if(image.group.mode==='single'){groupSelected=[tag];return;}
  const conflicts=new Set<string>(image.group.exclusive.filter((pair:string[])=>pair.includes(tag)).flat());
  groupSelected=[...groupSelected.filter(value=>!conflicts.has(value)),tag];
 }
 let imageRequest: AbortController | null = null;
 let loadingImage=$state(false);
 let category = $state('');
 let tilePosts = $state<Record<number, Post>>({});
 let tilePins = $state<Record<number, Record<string, 'present' | 'absent'>>>({});
 let editingPin = $state(false);
 function boundedPatchDeps(signal: AbortSignal) {
  return {
   fetchPost: (id: number) => fetchPost(id, (input, init) => fetch(input, {...init, signal})),
   patchPost: (id: number, version: number, tags: string[]) => patchPost(id, version, tags, undefined, signal),
  };
 }
 const patchDeps = {
  fetchPost: (id: number) => boundedPatchDeps(AbortSignal.timeout(12000)).fetchPost(id),
  patchPost: (id: number, version: number, tags: string[]) =>
   boundedPatchDeps(AbortSignal.timeout(12000)).patchPost(id, version, tags),
 };
 $effect(() => {
  const tag = set?.tag;
  category = '';
  if (!tag || evaluationOnly) return;
  let active = true;
  void fetchTagDetail(tag).then(detail => { if (active) category = detail.category; }, () => {});
  return () => { active = false; };
 });
 $effect(() => {
  if (!set || evaluationOnly) return;
  const ids: number[] = set.post_ids.slice(Math.max(0, at - 3), at + 4);
  if (!ids.length) return;
  const controller = new AbortController();
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]);
  void fetchPosts('ids:' + ids.join(','), 0, ids.length, fetch, signal).then(result => {
   if (!signal.aborted) for (const post of result.results) tilePosts[post.id] = post;
  }, () => {});
  void fetchPostPinStates(ids, signal).then(pins => {
   if (!signal.aborted) for (const id of ids) tilePins[id] = pins[id] ?? {};
  }, () => {});
  return () => controller.abort();
 });
 async function refreshTile(pid: number, updated?: Post) {
  const token = serial, ref = activeRef;
  if (updated) tilePosts[pid] = updated;
  const current = set?.post_ids[at] === pid && image;
  const wasReady = imageReady;
  if (current) imageReady = false;
  const [pins, observed] = await Promise.all([
   fetchPostPinStates([pid], AbortSignal.timeout(8000)),
   current ? read(ref, '/posts/' + pid) : Promise.resolve(null),
  ]);
  if (token !== serial) return;
  tilePins[pid] = pins[pid] ?? {};
  if (observed && image) {
   if (observed.context.display_sha256 !== image.context.display_sha256) {
    await show(at);
   } else {
    image = observed;
    pending = null;
    imageReady = wasReady || imageReady;
   }
  }
 }
 async function toggleTilePin(pid: number, tag: string) {
  if (busy || editingPin) return;
  editingPin = true;
  try {
   await putTagPin(pid, tag, tilePins[pid]?.[tag] === 'present' ? null : 'present', AbortSignal.timeout(12000));
   await refreshTile(pid);
  } catch {
   error = '鍵の状態を更新できませんでした。再読み込みしてください。';
  } finally {
   editingPin = false;
  }
 }
 function tileUpdated(post: Post) {
  void refreshTile(post.id, post).catch(() => {
   error = 'タグの状態を取得できませんでした。再読み込みしてください。';
  });
 }
 let referencePosts = $state<Post[]>([]);
 let enlargedReference = $state<Post | null>(null);
 let referenceDialog: HTMLDialogElement;
 function enlargeReference(post: Post) {
  enlargedReference = post;
  referenceDialog.showModal();
 }
 const referenceIds = $derived((set?.post_ids ?? []).join(','));
 $effect(() => {
  const tag = set?.tag;
  const ids = referenceIds;
  referencePosts = [];
  if (!tag) return;
  const controller = new AbortController();
  const reviewed = new Set(ids.split(',').map(Number));
  void (async () => {
   const pinned = await fetchPosts('locked:' + tag, 0, 24, fetch, controller.signal).catch(() => null);
   if (controller.signal.aborted) return;
   const examples = (pinned?.results ?? []).filter(post => post.type === 'image' && !reviewed.has(post.id)).slice(0, 4);
   if (examples.length < 4) {
    const tagged = await fetchPosts(tag, 0, 24, fetch, controller.signal).catch(() => null);
    const shown = new Set(examples.map(post => post.id));
    examples.push(...(tagged?.results ?? []).filter(post => post.type === 'image' && !reviewed.has(post.id) && !shown.has(post.id))
      .slice(0, 4 - examples.length));
   }
   if (!controller.signal.aborted) referencePosts = examples;
  })().catch(() => {});
  return () => controller.abort();
 });
 const canDiscard = $derived(!evaluationOnly && ['historical_label_recheck', 'training_support'].includes(set?.purpose));
 async function discard(remove: boolean) {
  if (busy || editingPin || !canDiscard || !imageReady) return;
  const pid = set.post_ids[at];
  if (remove && !window.confirm('画像 #' + pid + ' を削除します。この操作は取り消せません。')) return;
  const token = serial, ref = activeRef, index = at;
  busy = true;
  error = '';
  try {
   const signal = AbortSignal.timeout(12000);
   if (remove) {
    await deletePost(pid, signal);
   } else {
    const deps = boundedPatchDeps(signal);
    const post = await deps.fetchPost(pid);
    await patchTagVersionAware(post, tags => [...new Set([...tags, 'tagger-training-exclude'])], deps);
   }
   if (token !== serial) return;
   imageReady = false;
   const value = await read(ref, '');
   if (token !== serial) return;
   set = value;
   if (!value.remaining) {
    await nextSet(ref);
    return;
   }
   const next = value.post_ids.findIndex((id: number, i: number) => i >= index && !value.decisions[id]);
   await show(next < 0 ? value.post_ids.findIndex((id: number) => !value.decisions[id]) : next);
  } catch (e) {
   if (token === serial) error = reviewError(e);
  } finally {
   if (token === serial) busy = false;
  }
 }
 const thumb=(n:number)=>`${MUT}/post/${set.post_ids[n]}/thumbnail`;
 const names:Record<string,string>={present:'有る',absent:'無い',uncertain:'判別できない'};
 function clearImage(){
  imageRequest?.abort();imageRequest=null;loadingImage=false;
  if(imageUrl)URL.revokeObjectURL(imageUrl);
  imageUrl='';image=null;imageReady=false;groupSelected=[];
 }
 async function readOnce(ref:string,path:string,signal:AbortSignal){const r=await fetch(reviewRequestPath(MUT,ref,path),{cache:'no-store',signal});if(!r.ok)throw new HttpStatus(r.status,await r.json().catch(()=>null));return r.json();}
 // A read that fails on the network, times out or meets a busy server is tried again (owner 2026-12-03: the screen
 // must not stop and wait for a reload); what is left after the retries is shown with 再試行.
 async function read(ref:string,path:string,outer?:AbortSignal){
  const token=serial;
  try{
   return await withRetry(()=>readOnce(ref,path,outer?AbortSignal.any([outer,AbortSignal.timeout(15000)]):AbortSignal.timeout(15000)),
    (n,e)=>reportReview('read_retry',{attempt:n,status:e instanceof HttpStatus?e.status:undefined,reason:e instanceof HttpStatus?refusalOf(e.body):String((e as any)?.name??'')}),
    ()=>token!==serial||!!outer?.aborted);
  }catch(e){
   if(e instanceof HttpStatus)throw new Error('読み込みに失敗しました ('+(refusalOf(e.body)||'HTTP '+e.status)+')。再試行を押してください。');
   throw e;
  }
 }
 // The next unanswered image is read while the owner looks at this one (owner 2026-12-04 「タグ判定に対する反応が遅い」):
 // after an answer the screen shows it at once instead of reading context, bytes and hash after the answer is saved.
 type Picture={value:any;bytes:Uint8Array;type:string;at:number};
 const prefetched=new Map<string,Picture>();
 let prefetching:AbortController|null=null;
 const PREFETCH_FRESH_MS=60_000;
 async function fetchPicture(ref:string,pid:number,signal:AbortSignal):Promise<Picture>{
  const value=await readOnce(ref,'/posts/'+pid,signal);
  if(value.content_url!==`/api/post/${pid}/content`)throw new Error('画像参照が一致しません。');
  const response=await fetch(reviewMediaPath(MUT,value.content_url,pid),{cache:'no-store',signal});if(!response.ok||!response.body)throw response.ok?new Error('画像を取得できませんでした。'):new HttpStatus(response.status,null);
  const max=16*1024*1024;const reader=response.body.getReader();const chunks:Uint8Array[]=[];let size=0;
  for(;;){const {done,value:chunk}=await reader.read();if(done)break;size+=chunk.length;if(size>max){await reader.cancel();throw new Error('画像が16MiBを超えました。ここでは判定せず別画面で確認してください。');}chunks.push(chunk);}
  const bytes=new Uint8Array(size);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(x=>x.toString(16).padStart(2,'0')).join('');
  if(hash!==value.context.display_sha256)throw new Error('表示画像が確認対象と異なります。判定せず再読み込みしてください。');
  return {value,bytes,type:response.headers.get('content-type')||'image/webp',at:Date.now()};
 }
 function nextIndex(from:number):number{
  if(!set)return -1;
  let next=set.post_ids.findIndex((id:number,i:number)=>i>from&&!set.decisions[id]);
  if(next<0)next=set.post_ids.findIndex((id:number,i:number)=>i!==from&&!set.decisions[id]);
  return next;
 }
 function prefetchNext(ref:string){
  const n=nextIndex(at);if(n<0)return;
  const pid=set.post_ids[n],key=ref+'/'+pid,have=prefetched.get(key);
  if(have&&Date.now()-have.at<PREFETCH_FRESH_MS)return;
  prefetching?.abort();const c=new AbortController();prefetching=c;
  void fetchPicture(ref,pid,AbortSignal.any([c.signal,AbortSignal.timeout(30000)])).then(p=>{
   if(prefetched.size>4)prefetched.delete(prefetched.keys().next().value!);
   prefetched.set(key,p);
  },e=>{if(!c.signal.aborted)reportReview('prefetch_failed',{reason:e instanceof HttpStatus?refusalOf(e.body)||'HTTP '+e.status:String((e as any)?.name??'')});}).finally(()=>{if(prefetching===c)prefetching=null;});
 }
 async function imageAt(ref:string,n:number,token:number,signal:AbortSignal){
  const pid=set.post_ids[n],key=ref+'/'+pid,cached=prefetched.get(key);prefetched.delete(key);
  const picture=cached&&Date.now()-cached.at<PREFETCH_FRESH_MS?cached:await fetchPicture(ref,pid,signal);
  if(token!==serial)return;
  const {value,bytes}=picture;
  signal.throwIfAborted();
  if(token!==serial)return;
  image=value;
  groupSelected=(value.group?.options??[]).filter((o:any)=>o.answered&&o.previous==='present').map((o:any)=>o.tag);
  imageUrl=URL.createObjectURL(new Blob([bytes as BlobPart],{type:picture.type}));
  prefetchNext(ref);
 }
 function displayResult(event: Event, ready: boolean) {
  const shown = event.currentTarget as HTMLImageElement;
  if (shown.getAttribute('src') !== imageUrl) return;
  imageReady=ready;
  if (ready && pressedAt !== null) { reportReview('next_ready', { ms: Math.round(performance.now() - pressedAt) }); pressedAt = null; }
  if (!ready) error='画像を表示できません。判定せず再読み込みしてください。';
 }
 function reviewError(e: unknown) {
  return e instanceof DOMException && (e.name === 'TimeoutError' || e.name === 'AbortError')
   ? '通信が続けて止まりました。再試行を押してください（保存中だった答えは同じ答えとして送り直されます）。'
   : e instanceof Error ? e.message : String(e);
 }
 async function load(ref=activeRef){const token=++serial;busy=true;error='';clearImage();pending=null;
  try{const value=(await takeReviewPrefetch(ref)) ?? await read(ref,'');if(token!==serial)return;set=value;hasPrevious=readTrail().length>0;if(!value.post_ids.length){await nextSet(ref);return;}
  if(value.retired){notice='このセットは新しいセットに入れ替えられました。次のセットへ進みます。';reportReview('set_retired',{});await nextSet(ref);return;}if(page.url.searchParams.get('at')==='last'){await show(value.post_ids.length-1);return;}const first=value.post_ids.findIndex((id:number)=>!value.decisions[id]);if(first<0&&!page.url.searchParams.has('at')){await nextSet(ref);return;}await show(first<0?0:first);}
  // owner 2026-12-02 (「人間がすでに child not にした画像が来た」): a set whose every image is answered, opened by a link, moves on
  // to the next set with unanswered images instead of showing its first image again; ?at=… still opens it to correct.
  catch(e){if(token===serial)error=reviewError(e);}finally{if(token===serial)busy=false;}}
 async function show(n:number){
  const token=++serial;
  clearImage();pending=null;at=n;error='';
  // Navigation may supersede a read. Writes keep their existing busy guard.
  busy=false;loadingImage=true;
  const request=new AbortController();
  imageRequest=request;
  const started=performance.now();
  try{
   // each try gets its own 30 s (a large image on a slow link took longer than the old 12 s for read + bytes + hash)
   await withRetry(()=>imageAt(activeRef,n,token,AbortSignal.any([request.signal,AbortSignal.timeout(30000)])),
    (k,e)=>reportReview('image_retry',{attempt:k,status:e instanceof HttpStatus?e.status:undefined,reason:e instanceof HttpStatus?refusalOf(e.body):String((e as any)?.name??''),ms:Math.round(performance.now()-started)}),
    ()=>token!==serial||request.signal.aborted);
  }
  catch(e){if(token===serial){error=e instanceof HttpStatus?'画像を読み込めませんでした ('+(refusalOf(e.body)||'HTTP '+e.status)+')。再試行を押してください。':reviewError(e);reportReview('image_failed',{reason:e instanceof HttpStatus?refusalOf(e.body):String((e as any)?.name??''),ms:Math.round(performance.now()-started)});}}
  finally{
   if(imageRequest===request){imageRequest=null;loadingImage=false;}
  }
 }
 // owner 2026-11-27: double-clicking an option chooses it and confirms. A double click is two
 // clicks first (toggle on, toggle off), so re-add the tag before confirming.
 function confirmOption(tag:string){
  if(!image?.group||busy||editingPin||!imageReady)return;
  const option=image.group.options.find((o:any)=>o.tag===tag);
  if(option&&!groupSelected.includes(tag))chooseOption(tag);
  void saveGroup('selected');
 }
 // Send one answer. Busy servers and network failures are retried with the same request id (the server replays it);
 // a refusal (409) is read, not shown as a dead end (owner 2026-12-03): a context that moved under the answer is read
 // again and, when the picture is the same, the same answer is sent once more; a set the refill retired moves to the
 // next set; an image that can no longer be answered here moves to the next image; anything else reads the image again.
 // 再試行: an answer that could not be sent is sent again (same request id); otherwise the image is read again — the
 // page itself is reloaded only when no set could be read at all.
 function retry(){
  if(!set?.post_ids.length)return void load();
  if(image&&imageReady&&pending?.answer)return void saveGroup(pending.answer);
  void show(at);
 }
 async function post(url:string,body:unknown,token:number):Promise<Response>{
  return withRetry(async()=>{
   const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(15000)});
   if(r.status>=500||r.status===429)throw new HttpStatus(r.status,null);
   return r;
  },(n,e)=>reportReview('answer_retry',{attempt:n,status:e instanceof HttpStatus?e.status:undefined,reason:e instanceof HttpStatus?'':String((e as any)?.name??'')}),()=>token!==-1&&token!==serial);
 }
 // What a 409 means here: 'resend' (send the same answer again, once), or 'handled' (the screen moved on).
 async function recover(r:Response,ref:string,pid:number,token:number,resent:boolean,
                        resend:(fresh:any)=>void):Promise<'resend'|'handled'>{
  const reason=refusalOf(await r.json().catch(()=>null));
  reportReview('answer_conflict',{reason,status:409});
  const plan=planFor(reason);
  if(plan==='refresh_resend'&&!resent){
   const fresh=await read(ref,'/posts/'+pid);
   if(token!==serial)return 'handled';
   if(samePicture(image,fresh)){
    if(answerMayChange(image,fresh))notice='この画像の判定や固定が別の場所で変わっていました。同じ答えで保存し直したので、違っていれば答え直してください。';
    image=fresh;resend(fresh);reportReview('answer_resent',{reason});return 'resend';
   }
   pending=null;notice='画像が差し替わっていました。新しい画像でもう一度答えてください。';reportReview('answer_picture_changed',{reason});
   await show(at);return 'handled';
  }
  pending=null;
  if(plan==='next_set'){notice='このセットは新しいセットに入れ替えられました。次のセットへ進みます。';await nextSet(ref);return 'handled';}
  if(plan==='next_image'){
   notice='この画像はこのセットでは答えられなくなりました。次の画像へ進みます。';
   const value=await read(ref,'');if(token!==serial)return 'handled';set=value;
   if(value.remaining===0){await nextSet(ref);return 'handled';}
   let next=value.post_ids.findIndex((id:number,i:number)=>i>at&&!value.decisions[id]);
   if(next<0)next=value.post_ids.findIndex((id:number)=>!value.decisions[id]);
   await show(next<0?Math.min(at+1,value.post_ids.length-1):next);return 'handled';
  }
  notice='画像の状態が変わったので読み直しました。もう一度答えてください。';
  await show(at);return 'handled';
 }
 async function saveGroup(answer:'selected'|'none'|'uncertain'){
  if(busy||editingPin||!image?.group||!imageReady)return;
  const token=serial,ref=activeRef,pid=set.post_ids[at];
  const selected=answer==='selected'?[...groupSelected].sort():[];
  if(answer==='selected'&&!selected.length)return;
  const key=JSON.stringify([answer,selected]);
  if(!pending||pending.key!==key)pending={key,request_id:crypto.randomUUID(),answer,selected,expected_context_sha256:image.group.context_sha256};
  busy=true;error='';notice='';
  try{
   let resent=false;
   for(;;){
    const {key: _key, ...body}=pending;
    const r=await post(reviewRequestPath(MUT,ref,'/posts/'+pid+'/group-judgments'),body,token);
    if(token!==serial)return;
    if(r.status===409){
     const step=await recover(r,ref,pid,token,resent,fresh=>{pending={key,request_id:crypto.randomUUID(),answer,selected,expected_context_sha256:fresh.group?.context_sha256};});
     if(step==='handled')return;
     resent=true;continue;
    }
    if(!r.ok){
     if([401,403,422].includes(r.status)){pending=null;imageReady=false;}
     throw new Error([401,403].includes(r.status)?'認証を確認して再読み込みしてください。判定は保存されていません。':'保存できませんでした。同じ回答を再送できます。');
    }
    break;
   }
   const value=await read(ref,'');if(token!==serial)return;
   pending=null;
   // The answer that finishes a set moves to the next set; a correction in an already finished set moves to the next
   // image and leaves only after the last one (owner 2026-11-29: a correction jumped away / the last answer stayed).
   const wasDone=set?.remaining===0;set=value;
   if(value.remaining===0&&(!wasDone||at>=value.post_ids.length-1)){await nextSet(ref);return;}
   if(value.remaining===0){await show(at+1);return;}
   let next=value.post_ids.findIndex((id:number,i:number)=>i>at&&!value.decisions[id]);
   if(next<0)next=value.post_ids.findIndex((id:number)=>!value.decisions[id]);
   if(next>=0)await show(next);
  }catch(e){if(token===serial)error=reviewError(e);}
  finally{if(token===serial)busy=false;}
 }
 // An answer moves to the next image at once and is sent in the background (owner 2026-12-04 「タグ判定に対する反応が遅い」):
 // answers go one at a time in the order given, each with its own request id (a retry is replayed by the server, never
 // a second answer); busy servers and network failures are retried; a refusal is handled as before (the same answer is
 // resent once for the same picture, else the owner is told) — but without stopping the screen. What could not be saved
 // stays listed with a button back to that image until it is saved.
 type Job={ref:string;pid:number;index:number;body:any;context:any;display:string};
 let queue:Job[]=[];
 let queued=$state(0);
 let sending=false;
 let unsaved=$state<{ref:string;pid:number;index:number;text:string}[]>([]);
 let pressedAt:number|null=null;
 // a phone answers on one card (ReviewCard, owner 12-06 「表示領域が狭い」); the full page is one tap away
 // closing the card is remembered for the tab (the page is then the way to answer until 「札で答える」)
 let phone=$state(false), cardOpen=$state(true);
 function setCard(open:boolean){cardOpen=open;try{sessionStorage.setItem('kura-review-card',open?'card':'page');}catch{}}
 onMount(()=>{try{if(sessionStorage.getItem('kura-review-card')==='page')cardOpen=false;}catch{}const mq=matchMedia('(max-width: 56.25em)');const f=()=>(phone=mq.matches);f();mq.addEventListener('change',f);return()=>mq.removeEventListener('change',f);});
 const showCard=$derived(phone&&cardOpen&&!!set?.post_ids?.length&&!image?.group&&(!!image||loadingImage));
 const cardMeta=$derived(set?[`${at+1}/${set.post_ids.length}`,`回答 ${set.post_ids.length-set.remaining}`,`未回答 ${set.remaining}`,
   goal?`残り ${goal.needed}`:'',goal?`任意 ${goal.optional}`:'',`#${set.post_ids[at]}`].filter(Boolean).join(' · '):'');
 // 「年齢を問う」 only where it is plausible (an age tag or a judge flag, not answered not_child) and it only asks (owner 12-06)
 let ageAskable=$state(false), ageAsked=$state(''), ageConfirm=$state(false);
 $effect(()=>{const id=set?.post_ids?.[at];ageAskable=false;ageAsked='';ageConfirm=false;if(!id)return;
   getAge(id).then((d:any)=>{if(set?.post_ids?.[at]===id)ageAskable=!!d?.askable;}).catch(()=>{});});
 async function askAge(){const id=set.post_ids[at];await askAgeQuestion(id,'tagger-review');ageAsked='年齢の問いに回しました';ageAskable=false;}
 let drained:(()=>void)[]=[];
 function drain():Promise<void>{return queue.length?new Promise(r=>drained.push(r)):Promise.resolve();}
 async function pump(){
  if(sending)return;sending=true;
  try{while(queue.length){await sendJob(queue[0]);queue.shift();queued=queue.length;}}
  finally{sending=false;queued=queue.length;const d=drained;drained=[];for(const r of d)r();}
 }
 function unsavedAnswer(job:Job,text:string){
  if(job.ref===activeRef&&set&&set.decisions[job.pid]===job.body.decision){
   const {[job.pid]:_drop,...rest}=set.decisions;set.decisions=rest;set.remaining=Math.min(set.post_ids.length,set.remaining+1);
  }
  unsaved=[...unsaved.filter(u=>!(u.ref===job.ref&&u.pid===job.pid)),{ref:job.ref,pid:job.pid,index:job.index,text}];
 }
 async function sendJob(job:Job){
  let body=job.body,resent=false;
  const url=reviewRequestPath(MUT,job.ref,'/posts/'+job.pid+'/judgments');
  for(;;){
   const t=performance.now();let r:Response;
   try{r=await post(url,body,-1);}
   catch{unsavedAnswer(job,'通信が続けて失敗して保存できませんでした');return;}
   reportReview('answer_rtt',{ms:Math.round(performance.now()-t),status:r.status});
   if(r.ok){await r.json().catch(()=>null);unsaved=unsaved.filter(u=>!(u.ref===job.ref&&u.pid===job.pid));return;}
   if(r.status===409){
    const reason=refusalOf(await r.json().catch(()=>null));
    reportReview('answer_conflict',{reason,status:409});
    const plan=planFor(reason);
    if(plan==='refresh_resend'&&!resent){
     const fresh=await readOnce(job.ref,'/posts/'+job.pid,AbortSignal.timeout(15000)).catch(()=>null);
     if(fresh&&fresh.context?.display_sha256===job.display){
      if(answerMayChange({context:job.context},fresh))notice=`#${job.pid} の判定や固定が別の場所で変わっていました。同じ答えで保存し直したので、違っていれば戻って答え直してください。`;
      body={request_id:crypto.randomUUID(),decision:job.body.decision,expected_context_sha256:fresh.context_sha256};
      resent=true;reportReview('answer_resent',{reason});continue;
     }
     reportReview('answer_picture_changed',{reason});unsavedAnswer(job,'画像が差し替わっていました。新しい画像でもう一度答えてください');return;
    }
    if(plan==='next_set'){if(job.ref===activeRef){notice='このセットは新しいセットに入れ替えられました。次のセットへ進みます。';void drain().then(()=>nextSet(job.ref));}return;}
    if(plan==='next_image'){notice=`#${job.pid} はこのセットでは答えられなくなりました（保存されていません）。`;return;}
    unsavedAnswer(job,'保存できませんでした（'+(reason||'409')+'）');return;
   }
   unsavedAnswer(job,[401,403].includes(r.status)?'認証が切れて保存できませんでした。再読み込みしてください':'保存できませんでした (HTTP '+r.status+')');return;
  }
 }
 async function goBackTo(u:{ref:string;pid:number;index:number}){
  if(u.ref!==activeRef){await goto(`/tagger-review/${u.ref}?at=${u.index}`);return;}
  await show(u.index);
 }
 async function save(decision:string){
  if(editingPin||!image||!imageUrl||!imageReady)return;
  const ref=activeRef,pid=set.post_ids[at],index=at,wasDone=set.remaining===0;
  const body={request_id:crypto.randomUUID(),decision,expected_context_sha256:image.context_sha256};
  const answeredBefore=!!set.decisions[pid];
  set.decisions={...set.decisions,[pid]:decision};
  if(!answeredBefore)set.remaining=Math.max(0,set.remaining-1);
  queue.push({ref,pid,index,body,context:image.context,display:image.context.display_sha256});queued=queue.length;
  void pump();
  error='';notice='';pressedAt=performance.now();
  // the same rules for where to go next as before, from what this screen knows
  if((set.remaining===0&&(!wasDone||at>=set.post_ids.length-1))||(set.adjudication&&decision==='uncertain')){
   busy=true;
   try{await drain();if(ref!==activeRef)return;if(unsaved.some(u=>u.ref===ref)){busy=false;return;}
    const value=await read(ref,'');if(ref!==activeRef)return;set=value;
    if(value.remaining===0||(value.adjudication&&decision==='uncertain')){await nextSet(ref);return;}
    const n=nextIndex(at);await show(n<0?Math.min(index+1,value.post_ids.length-1):n);
   }catch(e){error=reviewError(e);}finally{if(ref===activeRef)busy=false;}
   return;
  }
  if(set.remaining===0){await show(Math.min(index+1,set.post_ids.length-1));return;}
  const n=nextIndex(index);
  await show(n<0?Math.min(index+1,set.post_ids.length-1):n);
 }
 // a finished set moves on by itself (owner 2026-11-22: 「次に進むべきなんじゃないか」): the next set with
 // unanswered images opens, or the dashboard when none is left
 // how many images are left to answer (owner 2026-11-29: 「あと何枚判定することが目安なのか見える状態で」):
 // "needed" holds something back (a stopped tag, a publication check, an age judgement), the rest is optional.
 let goal = $state<{ needed: number; optional: number } | null>(null);
 async function refreshGoal() {
  try {
   const r = await fetch('/api/tagger-dashboard/review-queues/compact?all_pending=true', { cache: 'no-store', signal: AbortSignal.timeout(10000) });
   if (!r.ok) return;
   const v = await r.json();
   if (Number.isInteger(v.needed_images) && Number.isInteger(v.optional_images)) goal = { needed: v.needed_images, optional: v.optional_images };
  } catch { /* the count is a hint; the review works without it */ }
 }
 $effect(() => { set?.remaining; refreshGoal(); });
 async function nextFromCatalog(ref: string): Promise<string | null> {
  const response = await fetch('/api/tagger-dashboard/review-queues/compact?all_pending=true', {
   cache: 'no-store', signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) return null;
  const queues = ((await response.json()).queues ?? []).filter((q: any) =>
    q.remaining > 0 && typeof q.href === 'string' && q.href.startsWith('/tagger-review/')
    && q.href !== `/tagger-review/${ref}`);
  return queues[0]?.href ?? null;
 }
 async function nextFromFullList(ref: string, pairedFrame: string): Promise<string | null> {
  const response = await fetch('/api/tagger-dashboard/review-queues?state=open', {
   cache: 'no-store', signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) return null;
  const queues = ((await response.json()).queues ?? []).filter((q: any) =>
    q.queue_sha256 !== ref && q.remaining > 0 && !q.request_unavailable
    && typeof q.unjudged_url === 'string' && q.unjudged_url.startsWith('/'));
  const next = queues.find((q: any) => q.frame_sha256 === pairedFrame) || queues[0];
  return next?.unjudged_url ?? null;
 }
 async function nextSet(ref: string) {
  const token = serial;
  let to = '/tagger-dashboard#review';
  const pairedFrame = set?.paired_frame_sha256;
  try {
   // The next set comes from the review catalog (one query, ~0.2 s). The full list evaluates every set ever
   // registered one by one (~5 s for 680 sets, owner 2026-11-29 「表示が遅い」); only a joint pair, which needs
   // its partner's frame, still asks it.
   const next = pairedFrame ? await nextFromFullList(ref, pairedFrame) : await nextFromCatalog(ref);
   if (next) to = next;
  } catch {}
  if (token === serial && ref === activeRef) {
   if (to.startsWith('/tagger-review/')) { const trail = readTrail(); if (trail[trail.length - 1] !== ref) trail.push(ref); writeTrail(trail); }
   await goto(to);
  }
 }
 $effect(()=>{const ref=page.params.queue;if(!ref)return;untrack(()=>{activeRef=ref;set=null;void load(ref);});});
 onDestroy(()=>{serial++;clearImage();prefetching?.abort();});
 function beforeUnload(e:BeforeUnloadEvent){if(queue.length){e.preventDefault();e.returnValue='';}}
 function onKey(e:KeyboardEvent){
  if(enlargedReference||e.isComposing||e.ctrlKey||e.metaKey||e.altKey||!set)return;
  const target=e.target as HTMLElement;
  if(target&&(target.closest('.review-tile-tools')||target.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)))return;
  const key=e.key.toLowerCase();
  if ((key==='4'||key==='5')&&canDiscard){
   e.preventDefault();
   if(!e.repeat)void discard(key==='5');
   return;
  }
  if(image?.group&&key.length>0){
   // keys go to the options in order; an answered one can be changed too (owner 2026-11-28)
   const index=key.length===1?groupKeys.indexOf(key):-1;
   const option=image.group.options[index];
   if(option||key==='enter'||key==='0'||key==='3'){
    e.preventDefault();
    if(e.repeat||busy||editingPin||!imageReady)return;
    if(option){
     chooseOption(option.tag);
    }else if(key==='enter')void saveGroup('selected');
    else void saveGroup(key==='0'?'none':'uncertain');
    return;
   }
  }else{
   const decision=({'1':'present','2':'absent','3':'uncertain'} as Record<string,string>)[key];
   if(decision){
    e.preventDefault();
    void save(decision);
    return;
   }
  }
  if(busy||editingPin)return;
  if(key==='arrowleft'&&(at>0||hasPrevious)){e.preventDefault();back();}
  else if(key==='arrowright'&&at<set.post_ids.length-1){e.preventDefault();void show(at+1);}
 }
 // The shown image's tag origins and disagreements with the tagger (#250): marks beside the asked tag, the total in the
 // age row. View-only.
 let provenance=$state<TagProvenance|null>(null);
 $effect(()=>{const id=image?set?.post_ids[at]:undefined;provenance=null;if(id)tagProvenance(id).then(p=>{if(set?.post_ids[at]===id)provenance=p;});});
</script>
{#snippet discardActions()}
    {#if canDiscard}
     <button class="exclude-image" aria-keyshortcuts="4" aria-label="学習対象から外す" disabled={busy||editingPin||!imageReady} onclick={()=>discard(false)}><span>学習除外 <kbd>4</kbd></span></button>
     <button class="delete-image" aria-keyshortcuts="5" aria-label="画像を削除" disabled={busy||editingPin||!imageReady} onclick={()=>discard(true)}><span>画像削除 <kbd>5</kbd></span></button>
    {/if}
{/snippet}
{#snippet tileTools(pid: number, current = false)}
 {#if !evaluationOnly && set}
  {@const pin = current ? image?.context.pin?.state : tilePins[pid]?.[set.tag]}
  {@const hasTag = current ? image?.context.tag_present : tilePosts[pid]?.tags?.some(tag => tag.names.includes(set.tag))}
  <div class="review-tile-tools">
   {#if category && tilePosts[pid]}
    <ThumbCategoryTags post={tilePosts[pid]} {category} focusTag={set.tag}
     pins={tilePins[pid] ?? null} deps={patchDeps} onUpdated={tileUpdated}
     onToggleLock={(tag) => toggleTilePin(pid, tag)} />
   {/if}
   {#if pin || hasTag !== undefined}
    <span class="target-pin" title={pin === 'present' ? 'タグを施錠済み' : pin === 'absent' ? 'タグを除外済み' : hasTag ? 'タグ有り・未施錠' : 'タグ無し・未固定'}
     aria-label={pin === 'present' ? 'タグを施錠済み' : pin === 'absent' ? 'タグを除外済み' : hasTag ? 'タグ有り・未施錠' : 'タグ無し・未固定'} role="img">
     {pin === 'present' ? '🔒' : pin === 'absent' ? '🚫' : hasTag ? '🔓' : '○'}
    </span>
   {/if}
  </div>
 {/if}
{/snippet}
{#snippet preview(n: number, label: string)}
 <div class="side">
  <button class="side-image" aria-label={label} disabled={busy||editingPin} onclick={()=>show(n)}><img use:thumbnailLoader={thumb(n)} src={thumb(n)} alt="" /></button>
  {@render tileTools(set.post_ids[n])}
 </div>
{/snippet}
<svelte:window onkeydown={onKey} onbeforeunload={beforeUnload} />
<svelte:head><title>{set?.purpose==='candidate_evaluation'?'候補モデルの固定画像を確認':set?.purpose==='base_comparison'?'新旧モデル比較の画像を確認':set?.purpose==='training_support'?'学習用の画像を確認':'画像の判定を再確認'} · kura</title></svelte:head>
<main class="review-page" class:has-error={!!error}>
 {#if showCard}
  <ReviewCard postId={set.post_ids[at]} src={imageUrl} tag={set.tag} description={set.tag_description} meta={cardMeta} busy={busy||editingPin} ready={imageReady}
   canPrev={at>0||hasPrevious} canNext={at<set.post_ids.length-1} onanswer={(d)=>save(d)} onprev={back} onnext={()=>show(at+1)}
   onclose={()=>setCard(false)} askable={ageAskable} onaskage={askAge} />
 {/if}
 {#if phone&&!cardOpen&&set?.post_ids?.length&&!image?.group}<button type="button" class="open-card" data-review-open-card onclick={()=>setCard(true)}>札で答える (画面いっぱい)</button>{/if}
 <!-- manga-viewer layout (owner 2026-11-22: 「漫画ビューと同じにしろ」): one thin top bar, the image strip fills the
      rest of the window at full height, the answer bar at the bottom; the page never scrolls -->
 <Header onTogglePool={() => goto('/?mode=pools')} onToggleBulk={() => goto('/?bulk=1')} />
 <div class="topbar">
  <div class="tb-left"><a class="back" href="/tagger-dashboard#review" aria-label="確認一覧へ戻る">←</a>
   <h1>{set?.purpose==='candidate_evaluation'?'候補モデルの固定画像を確認':set?.purpose==='base_comparison'?'新旧モデル比較の画像を確認':set?.purpose==='training_support'?'学習用の画像を確認':'画像の判定を再確認'}</h1></div>
  {#if set}
   <!-- the question is the largest thing on the bar: which tag is being judged must be obvious at a glance -->
   <div class="task">{#if image?.group}この画像に当てはまるものは？{:else}この画像に <span class="tag-name">{set.tag}</span>{#if image}<TagMarks {provenance} tag={set.tag} />{/if} はある？{/if}
    {#if image}<a class="tag-help" href={'/tags/edit?'+new URLSearchParams({tagId:String(image.context.tag_id),q:set.tag})} target="_blank" rel="noreferrer">説明</a>{/if}</div>
   <div class="tb-right">
    <nav aria-label="確認する画像"><button disabled={busy||editingPin||(at===0&&!hasPrevious)} onclick={back} aria-label={at===0?'前の確認セットへ':'前へ'} title={at===0&&hasPrevious?'前の確認セットへ戻る':undefined} aria-keyshortcuts="ArrowLeft">←</button><span class="pos">{at+1} <small>/ {set.post_ids.length}</small></span><button disabled={busy||editingPin||at===set.post_ids.length-1} onclick={()=>show(at+1)} aria-label="次へ" aria-keyshortcuts="ArrowRight">→</button></nav>
    <Row as="span" class="review-response-count" gap=".35em" role="status"><span class="chip">回答 {set.post_ids.length-set.remaining}/{set.post_ids.length}</span><span class="chip" class:todo={set.remaining>0}>未回答 {set.remaining}</span>{#if set.excluded_count}<span class="chip">対象外 {set.excluded_count}</span>{/if}<span class="chip">判別不能 {Object.values(set.decisions).filter(x=>x==='uncertain').length}</span>{#if set.remaining===0}<span class="chip done completion">完了</span>{/if}{#if goal}{#if goal.needed>0}<span class="chip goal" title="答えるまで学習・公開・年齢判断が止まっている画像">必要な残り {goal.needed} 枚</span><span class="chip">任意 {goal.optional} 枚</span>{:else}<span class="chip goal-done" title="残りは定期的な再確認で、急ぎではありません">必要な分は完了 — 以降は任意 ({goal.optional} 枚)</span>{/if}{/if}</Row>
    {#if image && !evaluationOnly}<a href={'/post/'+set.post_ids[at]} target="_blank" rel="noreferrer">#{set.post_ids[at]}</a>{/if}
   <details class="review-notes">
    <summary>注意</summary>
    <div class="notes-body">
     {#if evaluationOnly}
      <p>画像を見て回答してください。{set.adjudication ? "別の判定者として回答を記録します。" : "回答は候補の評価用に保存します。"}既存タグや学習ラベルは変更しません。</p>
      <p>画像だけでは判断できない場合は「判別できない」を選んでください。この回答は陽性・陰性どちらにも数えません。</p>
     {:else}
      <p>「有る」「無い」はタグと固定を更新します。「判別できない」は既存の記録を維持します。</p>
     {/if}
     {#if set.purpose==='training_support'}<p>学習例を集めるための確認です。回答数だけでは必要な陽性・陰性のグループが揃ったとは判断できず、学習や公開を自動で開始しません。</p>{/if}
     {#if set.purpose==='candidate_evaluation' && !evaluationOnly}<p>現在のタグが見えるため盲検評価ではありません。「有る」「無い」は学習用GTに取り込まれ得ます。将来のモデルに対する独立評価には再利用できません。</p>{/if}
    </div>
   </details>
   </div>
  {/if}
 </div>
 <aside class="tag-definition" aria-label="タグの定義">
  {#if referencePosts.length}
   <div class="tag-reference-images" aria-label="タグの参考画像">

    <div class="tag-reference-strip">
     {#each referencePosts as post (post.id)}
      <button type="button" onclick={()=>enlargeReference(post)} aria-label={'参考画像 #' + post.id + ' を拡大'}>
       <img src={mediaUrl(post.thumbnailUrl)} alt="" />
      </button>
     {/each}
    </div>
   </div>
  {/if}
  {#if set?.tag_description?.trim() || set?.exclusive_tags?.length}
   <div class="tag-definition-text">
    {#if set?.exclusive_tags?.length}
     <div class="exclusive-rule">同時に付けないタグ <strong>{set.exclusive_tags.join('、')}</strong></div>
    {/if}
    {#if set?.tag_description?.trim()}<div>{set.tag_description}</div>{/if}
   </div>
  {/if}
 </aside>
 <dialog bind:this={referenceDialog} class="reference-dialog" aria-label="参考画像の拡大" onclose={()=>enlargedReference=null}>
  {#if enlargedReference}
   <Row justify="flex-end" gap="1em" style="margin-bottom:.4rem">
    <a href={'/post/' + enlargedReference.id} target="_blank" rel="noreferrer">投稿を開く</a>
    <button type="button" onclick={()=>referenceDialog.close()}>閉じる</button>
   </Row>
   <img src={MUT + '/post/' + enlargedReference.id + '/content'} alt={'タグの参考画像 #' + enlargedReference.id} />
  {/if}
 </dialog>
 {#if error && !set}<p role="alert">{error}</p><button onclick={()=>load()} disabled={busy}>再読み込み</button>{/if}
 {#if set?.post_ids.length}
  <div class="image-stage">
   <div class="preview-strip prev">
    {#each [3,2,1] as distance}
     {#if at>=distance}{@render preview(at-distance, '前の画像 #' + set.post_ids[at-distance])}{/if}
    {/each}
   </div>
   <div class="main" aria-busy={loadingImage||busy}>{#if loadingImage}<p role="status">画像を読み込んでいます…</p>{/if}{#if imageUrl}<a class="main-open" tabindex="-1" target="_blank" rel="noreferrer" href={evaluationOnly ? MUT+'/post/'+set.post_ids[at]+'/content' : '/post/'+set.post_ids[at]} title={evaluationOnly ? '原寸で開く（評価用のためタグは表示しません）' : 'この画像の投稿を新しいタブで開く'}><img src={imageUrl} alt="判定対象の画像" onload={(event)=>displayResult(event,true)} onerror={(event)=>displayResult(event,false)} /></a>{/if}
    {#if image}{@render tileTools(set.post_ids[at], true)}{/if}
   </div>
   <div class="preview-strip next">
    {#each [1,2,3] as distance}
     {#if at+distance<set.post_ids.length}{@render preview(at+distance, '次の画像 #' + set.post_ids[at+distance])}{/if}
    {/each}
   </div>
  </div>
  <div class="decision-bar" aria-label="画像への回答">
   {#if error}<div class="bar-error"><p role="alert">{error}</p><button onclick={retry} disabled={busy}>再試行</button></div>{/if}
   {#if notice && !error}<p class="bar-notice" role="status">{notice}</p>{/if}
   {#if unsaved.length}<div class="bar-unsaved" role="alert">{#each unsaved as u (u.ref+u.pid)}<p>#{u.pid}: {u.text}。<button onclick={()=>goBackTo(u)}>戻って答え直す</button></p>{/each}</div>{/if}
   {#if queued}<span class="sending" role="status">保存中 {queued} 件</span>{/if}
   {#if image}<Row justify="center" gap=".5rem" style="margin:0 0 .35rem">
    {#if ageAskable}{#if ageConfirm}<span class="age-confirm-inline">この絵の年齢を owner に問う？ <button type="button" onclick={()=>askAge().catch(e=>ageAsked=`回せませんでした (${e.message})`).finally(()=>ageConfirm=false)}>回す</button><button type="button" onclick={()=>ageConfirm=false}>やめる</button></span>{:else}<button type="button" class="age-ask-inline" data-review-age-ask-inline onclick={()=>ageConfirm=true}>年齢を問う</button>{/if}{/if}
    {#if ageAsked}<span role="status">{ageAsked}</span>{/if}
    <DisagreementTotal postId={set.post_ids[at]} {provenance} /></Row>{/if}
   <span class="sr-only" role="status">{busy?'保存・読み込み中…':image?.previous_judgment?'今回の回答: '+names[image.previous_judgment.decision]:''}</span>
   {#if image?.group}
    <div class="group-options" aria-label="該当するタグ">
     {#each image.group.options as option (option.tag)}
      {@const hotkey=groupKeys[image.group.options.indexOf(option)]?.toUpperCase()}
      {@const changed=option.answered&&(option.previous==='present')!==groupSelected.includes(option.tag)}
      <button type="button" aria-pressed={groupSelected.includes(option.tag)} aria-keyshortcuts={hotkey}
       disabled={busy||editingPin||!imageReady}
       onclick={()=>chooseOption(option.tag)} ondblclick={()=>confirmOption(option.tag)} title="ダブルクリックで選んで確定">
       <strong>{option.tag} <TagMarks {provenance} tag={option.tag} still /> {#if hotkey}<kbd>{hotkey}</kbd>{/if}</strong>
       {#if option.definition}<span>{option.definition}</span>{/if}
       {#if option.answered}<small>前回{option.previous==='present'?'：あり':option.previous==='absent'?'：なし':option.previous==='uncertain'?'：わからない':''}{changed?' → 変更する':''}</small>{/if}
      </button>
     {/each}
    </div>
    <div class="actions" class:with-discard={canDiscard}>
     <button class="yes" aria-keyshortcuts="Enter" disabled={busy||editingPin||!imageReady||!groupSelected.length} onclick={()=>saveGroup('selected')}>選んだタグで確定 <kbd>Enter</kbd></button>
     <button class="no" aria-keyshortcuts="0" disabled={busy||editingPin||!imageReady} onclick={()=>saveGroup('none')}>どれでもない <kbd>0</kbd></button>
     <button class="unsure" aria-keyshortcuts="3" disabled={busy||editingPin||!imageReady} onclick={()=>saveGroup('uncertain')}>わからない <kbd>3</kbd></button>
     {@render discardActions()}
    </div>
   {:else}
   <div class="actions" class:with-discard={canDiscard}>
    <button class="yes" aria-keyshortcuts="1" aria-label={evaluationOnly ? "有る — 評価用の回答を保存" : "有る — タグを付けて確定"} aria-pressed={image?.previous_judgment?.decision==='present'} disabled={busy||editingPin||!imageReady} onclick={()=>save('present')}><span>有る <kbd>1</kbd></span></button>
    <button class="no" aria-keyshortcuts="2" aria-label={evaluationOnly ? "無い — 評価用の回答を保存" : "無い — タグを外して確定"} aria-pressed={image?.previous_judgment?.decision==='absent'} disabled={busy||editingPin||!imageReady} onclick={()=>save('absent')}><span>無い <kbd>2</kbd></span></button>
    <button class="unsure" aria-keyshortcuts="3" aria-label="判別できない — 今回は未確定" aria-pressed={image?.previous_judgment?.decision==='uncertain'} disabled={busy||editingPin||!imageReady} onclick={()=>save('uncertain')}><span><span class="wide-uncertain">判別できない</span><span class="short-uncertain">保留</span> <kbd>3</kbd></span></button>
    {@render discardActions()}
   </div>
   {/if}
  </div>
 {/if}
</main>
<style>
 .group-options{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr));gap:.3rem;max-height:24dvh;overflow:auto}
 .group-options button{display:grid;text-align:left;gap:.2rem;font-size:.85em;padding:.3rem .45rem}
 .group-options button span,.group-options small{font-size:.72em;line-height:1.2}
 .group-options button[aria-pressed=true]{outline:2px solid #ffd25a}
 .review-page{display:flex;flex-direction:column;height:100dvh;overflow:hidden;background:#000;color:var(--text,#ddd);font-size:20px}
 .topbar{position:relative;display:flex;flex-wrap:wrap;align-items:center;gap:.5em 1.2em;padding:.45em 1em;background:#16181b;border-bottom:2px solid #333;flex:0 0 auto}
 .tb-left{display:flex;align-items:center;gap:.7em;min-width:0;flex:1 1 10rem}.tb-left h1{font-size:1em;font-weight:500;margin:0;color:#aaa;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .back{font-size:1.4em;text-decoration:none;color:#ddd}
 .task{font-size:1.5em;font-weight:600;color:#eee;display:flex;flex-wrap:wrap;align-items:center;gap:.4em;min-width:0}
 .tag-name{overflow-wrap:anywhere;min-width:0;font-size:1.15em;font-weight:800;color:#111;background:#ffd25a;padding:.05em .45em;border-radius:.3em;font-family:ui-monospace,monospace}
 .tag-help{font-size:.55em;font-weight:400}
 .tb-right{display:flex;align-items:center;justify-content:flex-end;gap:.6em;flex-wrap:wrap;flex:1 1 auto;min-width:0}
 .topbar a{color:#8cb8e8}
 .topbar nav{display:flex;align-items:center;gap:.4em}.topbar nav button{min-height:1.9em;min-width:2.2em;font-size:1.1em;cursor:pointer}
 .pos{font-size:1.4em;font-weight:700;color:#fff}.pos small{font-size:.65em;color:#aaa;font-weight:400}
 
 .chip{display:inline-block;font-size:.95em;padding:.15em .6em;border-radius:1em;background:#2c3035;color:#e8e8e8;white-space:nowrap}
 .chip.todo{background:#5a4a14;color:#ffe08a}.chip.done{background:#1d4d2b;color:#bff0c8}
.review-notes{position:static}.review-notes summary{cursor:pointer}
 .notes-body{position:absolute;right:.5rem;top:100%;z-index:20;width:min(36em,calc(100% - 1rem));background:var(--surface,#1b1d20);border:1px solid var(--line,#444);border-radius:6px;padding:.4rem .7rem}
 .notes-body p{margin:.4rem 0;line-height:1.45}
 .tag-definition{--reference-height:clamp(4.25rem,13dvh,7rem);box-sizing:border-box;block-size:calc(var(--reference-height) + 1.25rem);display:flex;align-items:center;justify-content:center;gap:.6rem;flex:none;padding:.35rem .65rem;background:var(--surface,#1b1d20);font-size:.8em;line-height:1.4;text-align:center}
 .tag-definition-text{min-width:0;flex:0 1 auto;max-width:42rem;max-height:100%;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere}
 .exclusive-rule{color:#ffd25a;margin-bottom:.25rem}
 .tag-reference-images{min-width:0;flex:0 0 auto;max-width:100%;overflow-x:auto}.tag-reference-images:has(+.tag-definition-text){max-width:58%}
 .tag-reference-strip{display:flex;justify-content:center;gap:.4rem;width:max-content;margin:.15rem auto}
 .tag-reference-strip button{display:block;flex:none;width:clamp(5rem,19vw,9rem);height:var(--reference-height);padding:0;border:0;background:none;cursor:zoom-in}
 .tag-reference-strip img{display:block;width:100%;height:100%;object-fit:contain;background:#0f1012;border-radius:4px}
 .reference-dialog{max-width:96vw;max-height:94dvh;padding:.5rem;background:#16181b;color:#eee;border:1px solid #666}
 .reference-dialog::backdrop{background:#000c}
 .reference-dialog img{display:block;max-width:90vw;max-height:80dvh;object-fit:contain;margin:auto}
 
 .reference-dialog-actions a{color:#8cb8e8}
 .image-stage{flex:1 1 0;min-height:0;display:grid;grid-template-columns:minmax(0,1fr) max-content minmax(0,1fr);grid-template-rows:minmax(0,1fr);container-type:inline-size;overflow:hidden}
 .image-stage .main{grid-area:1/2;position:relative;display:flex;justify-content:center;max-width:62cqw;height:100%;min-width:0}
 .main img{display:block;height:100%;width:auto;min-width:0;max-width:100%;object-fit:contain}
 .main-open{display:contents;cursor:zoom-in}
 .open-card{width:100%;min-height:2.75rem;border-radius:8px;border:1px solid #2ea043;background:#2ea04322;color:inherit;font-weight:600}
 .age-ask-inline{min-height:2rem;padding:0 .6rem;border-radius:999px;border:1px solid #d29922;background:none;color:#f2cc60;font-size:.8rem}
 .age-confirm-inline button{margin-left:.3rem}
 .chip.goal{font-weight:600}
 .chip.goal-done{color:var(--ok, #2e7d32)}
 .side{position:relative;flex:0 1 auto;min-width:0;height:100%;overflow:hidden}
 .side:has(:global(img[data-thumbnail-state="unavailable"])){display:none}
 .side-image{width:100%;height:100%;padding:0;border:0;background:none;opacity:.76;display:flex;justify-content:center;overflow:hidden;cursor:pointer;transition:opacity .15s}
 .preview-strip:not(:has(.side-image)){display:none}
 .preview-strip.prev{grid-area:1/1;justify-content:flex-end}
 .preview-strip.next{grid-area:1/3;justify-content:flex-start}
 .preview-strip{display:flex;min-width:0;min-height:0}.side-image:hover:not(:disabled),.side-image:focus-visible,.side:focus-within .side-image{opacity:.85}
 .side img{height:100%;width:auto;max-width:100%;min-width:0;object-fit:contain;display:block}
 .preview-strip.prev img{object-position:right center}
 .preview-strip.next img{object-position:left center}
 .review-tile-tools{position:absolute;inset:0;pointer-events:none}
 .target-pin{position:absolute;right:.25rem;bottom:.25rem;padding:.08rem .25rem;background:#000a;border-radius:4px;font-size:.8rem;pointer-events:auto}
 
 .decision-bar{position:relative;flex:0 0 auto;background:var(--bg,#181818);border-top:1px solid var(--border,#555);padding:.4rem .75rem max(.45rem,env(safe-area-inset-bottom))}
 
 .actions{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.5rem;max-width:75em;margin:0 auto}
 .actions.with-discard{grid-template-columns:repeat(5,minmax(0,1fr))}
 /* readable answer buttons (owner 2026-11-22: grey text on grey could not be read) */
 .actions button{display:flex;flex-direction:column;gap:.15rem;align-items:center;justify-content:center;min-height:max(2.75rem,2.35em);line-height:1.3;cursor:pointer;
  color:#fff;font-size:clamp(.65rem,2.85vw,1.25rem);font-weight:600;white-space:nowrap;border:2px solid #666;border-radius:6px;background:#2a2d31}
 .actions .yes{background:#174d39;border-color:#62c299}
 .actions .no{background:#343648;border-color:#a3a6bf}
 .actions .unsure{background:#584017;border-color:#e0b35b}
 .actions .exclude-image{background:#173d64;border-color:#7eb7ef}
 .actions .delete-image{background:#641f29;border-color:#ff8392}
 .actions button:hover:not(:disabled){filter:brightness(1.25)}.actions button:disabled{opacity:.45}
 .actions small{font-size:.8em;font-weight:400;color:#e6e6e6}.actions button[aria-pressed=true]{outline:3px solid #83bfff;outline-offset:1px}

 .bar-unsaved p{margin:0 0 .3rem;color:#ffa198;font-size:.85rem}.bar-unsaved button{margin-left:.4rem}.sending{position:absolute;right:.5rem;top:-1.4rem;font-size:.75rem;color:var(--muted)}.bar-notice{margin:0 0 .4rem;font-size:.85rem;color:#f2cc60}.bar-error{display:flex;align-items:center;gap:.5rem;margin-bottom:.4rem}.bar-error p{margin:0;flex:1;max-height:5em;overflow:auto}
 button:disabled{cursor:default}button:focus-visible,a:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:3px solid #83bfff;outline-offset:2px}
 kbd{font-size:.8em;padding:0 .35rem;border:1px solid #ddd;border-radius:3px;color:#fff;background:#0006}
 .short-uncertain{display:none}
 @media(max-width: 32.5em){.actions.with-discard{gap:.2rem}.actions.with-discard button{padding-inline:0}.actions.with-discard kbd{padding-inline:.12rem}.with-discard .wide-uncertain{display:none}.with-discard .short-uncertain{display:inline}}
 /* #300: a neighbour tile on a narrow stage is ~50px — its tag list broke one letter a line and covered the image;
    the list stays on the main image and on neighbours from 40em up, the pin mark stays on every tile */
 @container (max-width:40em){.side .review-tile-tools :global(.tct){display:none}}
 @media(max-width: 37.5em){.image-stage .main{max-width:42cqw}.topbar{grid-template-columns:1fr;font-size:.9em}.tb-right{justify-content:flex-start}}
</style>
