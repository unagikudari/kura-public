"""Canonical explicit user rechecks; never a qualification receipt intake."""
import asyncio,logging,os
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Depends,Response
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.services import human_review as service, grouped_review
from api.services.review_adjudication import awaiting_resolution, is_adjudication
from api.tagger_core.paired_review import is_paired_review

def canonical():
 if os.environ.get('KURA_DB_ROLE','canonical').lower()!='canonical':
  raise KuraError(503,'human_review_canonical_required',fix='Use the canonical Kura API.')
router=APIRouter(prefix='/api/tagger-review',dependencies=[Depends(canonical)])
class Judgment(BaseModel):
 model_config=ConfigDict(extra='forbid')
 request_id:UUID
 expected_context_sha256:str=Field(pattern='^[0-9a-f]{64}$')
 decision:Literal['present','absent','uncertain']

class GroupJudgment(BaseModel):
 model_config=ConfigDict(extra='forbid')
 request_id:UUID
 expected_context_sha256:str=Field(pattern='^[0-9a-f]{64}$')
 answer:Literal['selected','none','uncertain']
 selected:list[str]=Field(max_length=16)

@router.get('/{ref}')
async def review_set(ref:str,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
 q=await service.resolve_queue(db,ref)
 await service.bounded_transaction(db)
 ids=await service.reviewable_post_ids(db,q)
 rows=(await db.execute(text('SELECT DISTINCT ON(post_id) post_id,decision,id FROM tagger_human_review_event WHERE queue_sha256=:q AND post_id=ANY(:ids) ORDER BY post_id,id DESC'),{'q':ref,'ids':ids})).mappings().all()
 states={r['post_id']:r['decision'] for r in rows}
 counts={state:sum(s==state for s in states.values()) for state in ('present','absent','uncertain')}
 definition=(await db.execute(text("""
  SELECT t.description, ARRAY(
      SELECT other.name FROM tag_relation r
      JOIN tag_name other ON other.ord=0 AND other.tag_id=
          CASE WHEN r.a_tag_id=t.id THEN r.b_tag_id ELSE r.a_tag_id END
      WHERE r.kind='exclusive' AND t.id IN (r.a_tag_id,r.b_tag_id)
      ORDER BY other.name
  ) AS exclusive_tags
  FROM tag t JOIN tag_name n ON n.tag_id=t.id AND n.ord=0 WHERE n.name=:tag
 """),{'tag':q['tag']})).mappings().one_or_none()
 third=is_adjudication(q)
 answered=counts['present']+counts['absent'] if third else len(states)
 linked=await grouped_review.linked_queues(db,ref)
 if linked:
  incomplete=await grouped_review.incomplete_posts(db,linked,ids)
  states={pid:state for pid,state in states.items() if pid not in incomplete}
  answered=len(ids)-len(incomplete)
 if third and not answered and not await awaiting_resolution(db,q):
  answered=len(ids)
 retired=await service.queue_retired(db,q)
 return dict(retired=retired,counts=counts,tag_description=definition["description"] if definition else None,
             exclusive_tags=definition["exclusive_tags"] if definition else [],
             paired_frame_sha256=q["frame_sha256"] if is_paired_review(q) else None,adjudication=third,queue_sha256=ref,tag=q['tag'],purpose=q['purpose'],source_provenance=q['source_provenance'],post_ids=ids,excluded_count=len(q['post_ids'])-len(ids),decisions=states,remaining=len(ids)-answered,quality_granted=False)


@router.get('/{ref}/posts/{post_id}')
async def review_image(ref:str,post_id:int,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
 q=await service.resolve_queue(db,ref)
 image=await service.context(db,q,post_id)
 linked=await grouped_review.linked_queues(db,ref)
 group=await grouped_review.describe(db,linked,ref,post_id) if linked else None
 if service.is_blind_evaluation(q):
  image=dict(context=service.blind_image_context(image['context']),
             context_sha256=image['context_sha256'],content_url=image['content_url'])
 if group is not None:
  image['group']=group
 return image

@router.post('/{ref}/posts/{post_id}/group-judgments')
async def judge_group(ref:str,post_id:int,body:GroupJudgment,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
 try:
  linked=await grouped_review.linked_queues(db,ref)
  if not linked:service.refuse("grouped_review_unconfigured")
  result=await grouped_review.submit(db,linked,ref,post_id,body.model_dump(mode="json"),user)
  await db.commit()
  return result
 except DBAPIError as exc:
  await db.rollback()
  if getattr(exc.orig,'sqlstate',None) in ('55P03','57014','40P01'):
   raise KuraError(503,'human_review_database_busy',fix='Reload the image and retry after the competing operation finishes.') from None
  raise
 except Exception:
  await db.rollback();raise

class Marks:
 """Where an answer's time goes (owner 2026-12-04 「タグ判定に対する反応が遅い」): ms per stage, one journal line per
 answer (review-judgment-timing {...}) and a Server-Timing header. Measures only; changes nothing."""
 def __init__(self):
  import time
  self.clock=time.perf_counter;self.t0=self.last=self.clock();self.ms={}
 def __call__(self,stage):
  now=self.clock();self.ms[stage]=round((now-self.last)*1000,1)+self.ms.get(stage,0);self.last=now
 def total(self):return round((self.clock()-self.t0)*1000,1)
 def header(self):return ', '.join(f'{k};dur={v}' for k,v in self.ms.items())+f', total;dur={self.total()}'
 def log(self,**extra):
  import json
  logging.getLogger('kura.review_timing').warning('review-judgment-timing %s',json.dumps({**extra,'ms':self.ms,'total_ms':self.total()},sort_keys=True))

REFILL_UNIT='kura-tagger-review-refill.service'

async def start_refill():
 """The answer that completes a set asks systemd to run the refill now and returns at once. Running the refill inside
 the request cost the owner 2-4 s on that answer and never finished there: on primary, from 2026-12-04 05:15 all 14 inline
 runs ended in the 4 s timeout (9) or the refill's 2 s lock timeout while the timer held the registry lock (5); the
 timer's own runs take 5-8 s. `start` of a oneshot unit that is already running adds nothing, and the timer still
 covers a failed start."""
 log=logging.getLogger(__name__)
 try:
  proc=await asyncio.create_subprocess_exec('systemctl','--user','--no-block','start',
   os.environ.get('KURA_REVIEW_REFILL_UNIT') or REFILL_UNIT,
   stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
  _,err=await asyncio.wait_for(proc.communicate(),timeout=2)
  if proc.returncode:log.warning("Review refill left to its timer: systemctl rc=%s %s",proc.returncode,err.decode(errors='replace').strip()[:200])
 except Exception as exc:
  log.warning("Review refill left to its timer: %s",type(exc).__name__)

@router.post('/{ref}/posts/{post_id}/judgments')
async def judge(ref:str,post_id:int,body:Judgment,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user),response:Response=None):
 mark=Marks()
 try:
  q=await service.resolve_queue(db,ref)
  mark('resolve_queue')
  refill = os.environ.get('KURA_REVIEW_REFILL_ON_COMPLETION') == '1'
  if refill:
   await service.bounded_transaction(db)
   await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {'key':'tagger-review-completion:'+ref})
  mark('completion_lock')
  result=await service.submit(db,q,post_id,body.model_dump(mode='json'),user,mark=mark)
  ids=await service.reviewable_post_ids(db,q)
  mark('reviewable_after')
  decisive = not is_adjudication(q) or result['decision'] != 'uncertain'
  complete = refill and decisive and not result.get('replayed') and (await db.execute(text(
   'SELECT count(DISTINCT post_id) = :total FROM tagger_human_review_event '
   'WHERE queue_sha256=:ref AND post_id=ANY(:ids)'
  ),{'ref':ref,'total':len(ids),'ids':ids})).scalar_one()
  mark('completion_count')
  await db.commit()
  mark('commit')
  if complete:
   await start_refill()
   mark('refill')
  if response is not None:response.headers['Server-Timing']=mark.header()
  mark.log(post_id=post_id,purpose=q['purpose'],decision=result['decision'],replayed=bool(result.get('replayed')),refill=refill,complete=bool(complete))
  return result
 except DBAPIError as exc:
  await db.rollback()
  if getattr(exc.orig,'sqlstate',None) in ('55P03','57014','40P01'):
   raise KuraError(503,'human_review_database_busy',fix='Reload the image and retry after the competing operation finishes.') from None
  raise
 except Exception:
  await db.rollback();raise
