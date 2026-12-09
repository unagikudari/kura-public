"""Where each of a post's tags came from, and how often the tagger and people disagreed on it (#250).

owner 12-05: 『この画像は何回タガーと齟齬が起きているかを表示してくれればいい』『タグの表示自体でそれがわかるような
指標を』 — the tag lists of the image screen and the image review mark each tag with its origin and, when there was
one, ⚡N disagreements; the image as a whole carries only the total. View-only: nothing here asks for an answer.

    GET /api/post/{post_id}/tag-provenance
      {post_id,
       origins: {tag: {origin, unit}},                       post_tag.origin (0240): human / tagger / source_author /
                                                             unknown, unit page / work / null
       disagreements: {available, events, tags: [{tag, kind, n, rows, releases: [id…], last_at}]},
       candidates: [{tag, score, release_id}]}            the tagger's character candidates the post does not carry as a
                                                             tag (#403, character_candidate 0283; score null = not kept);
                                                             [] where the table is not there

    n is the number of releases that disagreed (kuralead 12-05): the view keeps one row per tagger pass — a release's
    re-tag, sweep or retry is another row — so rows are the evidence and releases the count; rows without a recorded
    release count as one release together. events is the sum of n.

The disagreements are kura-cc-tagger's view post_tagger_disagreement (0245; kinds tagger_added_person_said_no and
tagger_missed_person_added, the person's final judgment against each release's tagger row). Where the view is not (yet) there,
available is false — this module never re-derives the events (one definition, one place). Both reads are by post_id
on indexes (post_tag's primary key, post_tag_audit (post_id, created_at)): one post, ≤40 ms."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db

router = APIRouter(prefix="/api", tags=["tagger"])

VIEW = "post_tagger_disagreement"
ORIGINS = """
SELECT tn.name AS tag, pt.origin, pt.origin_unit AS unit
FROM post_tag pt JOIN LATERAL (SELECT n.name FROM tag_name n WHERE n.tag_id = pt.tag_id ORDER BY n.ord LIMIT 1) tn ON true
WHERE pt.post_id = :pid"""
DISAGREEMENTS = f"""
SELECT d.tag, d.kind, count(DISTINCT coalesce(d.release_id, 0))::int AS n, count(*)::int AS rows, max(d.at) AS last_at,
       array_remove(array_agg(DISTINCT d.release_id), NULL) AS releases
FROM {VIEW} d WHERE d.post_id = :pid
GROUP BY d.tag, d.kind
ORDER BY 3 DESC, max(d.at) DESC, d.tag
LIMIT 100"""
CANDIDATES = """
SELECT tn.name AS tag, c.score, c.release_id
FROM character_candidate c JOIN LATERAL (SELECT n.name FROM tag_name n WHERE n.tag_id = c.tag_id ORDER BY n.ord LIMIT 1) tn ON true
WHERE c.post_id = :pid
  AND NOT EXISTS (SELECT 1 FROM post_tag t WHERE t.post_id = c.post_id AND t.tag_id = c.tag_id)
ORDER BY c.score DESC NULLS LAST, tn.name
LIMIT 50"""


@router.get("/post/{post_id}/tag-provenance")
async def tag_provenance(post_id: int, response: Response, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "private, max-age=30"
    origins = {r["tag"]: {"origin": r["origin"], "unit": r["unit"]}
               for r in (await db.execute(text(ORIGINS), {"pid": post_id})).mappings()}
    dis = {"available": False, "events": 0, "tags": []}
    if (await db.execute(text(f"SELECT to_regclass('public.{VIEW}')"))).scalar() is not None:
        rows = (await db.execute(text(DISAGREEMENTS), {"pid": post_id})).mappings().all()
        tags = [{"tag": r["tag"], "kind": r["kind"], "n": r["n"], "rows": r["rows"], "releases": sorted(r["releases"] or []),
                 "last_at": r["last_at"].isoformat() if r["last_at"] else None} for r in rows]
        dis = {"available": True, "events": sum(t["n"] for t in tags), "tags": tags}
    candidates = []
    if (await db.execute(text("SELECT to_regclass('public.character_candidate')"))).scalar() is not None:
        candidates = [{"tag": r["tag"], "score": None if r["score"] is None else round(float(r["score"]), 3),
                       "release_id": r["release_id"]}
                      for r in (await db.execute(text(CANDIDATES), {"pid": post_id})).mappings()]
    return {"post_id": post_id, "origins": origins, "disagreements": dis, "candidates": candidates}
