"""Similar-images router — browse near-duplicate clusters by perceptual hash.

Groups posts that share an identical 64-bit ``perceptual_hash`` (the most-similar
bucket, Hamming-0). Surfaces censored/uncensored pairs (an artist's R18 +
mosaic'd public version land in the same bucket) and plain reposts. Paginated,
newest cluster first.

Perf note: the GROUP BY scans the whole ``post`` table per page (~0.5 M rows).
Fine for a low-QPS browse page; if it grows hot, back it with a materialized
view refreshed on ingest.
"""
from api.services.image_formats import open_image
import asyncio
import io

from fastapi import APIRouter, Depends, Query
from PIL import Image, ImageChops, ImageStat
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db


def _change_pct(ta: bytes, tb: bytes):
    """Lightweight visual change-rate between two posts: mean abs pixel diff of their
    32px grayscale thumbnails, as a percent. ~0% = identical repost, a few % = a
    localized edit (censor/text). Cheap enough to compute per page render."""
    try:
        a = open_image(io.BytesIO(ta)).convert("L").resize((32, 32))
        b = open_image(io.BytesIO(tb)).convert("L").resize((32, 32))
        return round(ImageStat.Stat(ImageChops.difference(a, b)).mean[0] / 255 * 100, 1)
    except Exception:
        return None

router = APIRouter(prefix="/api", tags=["similar"])

# WD14 page tags that mark a post as censored (same set as the censor pipeline).
CENSOR_TAGS = ("mosaic_censoring", "bar_censor", "censored", "censored_nipples",
               "convenient_censoring", "nipple_bar")


def _thumb(post_id: int, version: int) -> str:
    return f"/api/post/{post_id}/thumbnail?v={version}"


def canonical():
    """similar_cluster is canonical-only (0248): a replica answers 503 and names the canonical API, as /api/age does."""
    import os
    from api.errors import KuraError
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "similar_canonical_required", fix="Use the canonical Kura API for /api/similar.")


async def _from_table(db, offset: int, limit: int, pairs_only: bool, untrained_only: bool):
    """(rows like the old grouping's (h, ids, c, mx, change), total) from similar_cluster, or None before its first full
    pass completed. Visibility is decided here, per member: a cluster with fewer than two visible members is left out
    (the page may then hold fewer than `limit`; total counts the table's clusters)."""
    from types import SimpleNamespace
    from api.services.pool_visibility import post_visible_sql
    ready = (await db.execute(text(
        "SELECT to_regclass('public.similar_cluster_pass') IS NOT NULL"))).scalar()
    if not ready or (await db.execute(text(
            "SELECT completed_at FROM similar_cluster_pass WHERE id = 1"))).scalar() is None:
        return None
    where = ["true"]
    if pairs_only:
        where.append("has_censored AND has_uncensored")
        if untrained_only:
            where.append("NOT trained")
    w = " AND ".join(where)
    rows = (await db.execute(text(
        f"SELECT encode(perceptual_hash, 'hex') AS h, members, n, max_post_id, change_pct FROM similar_cluster "
        f"WHERE {w} ORDER BY max_post_id DESC LIMIT :lim OFFSET :off"), {"lim": limit, "off": offset})).mappings().all()
    total = (await db.execute(text(f"SELECT count(*) FROM similar_cluster WHERE {w}"))).scalar() or 0
    ids = [pid for r in rows for pid in r["members"]]
    visible = {r[0] for r in await db.execute(text(
        f"SELECT p.id FROM post p WHERE p.id = ANY(:ids) AND p.status = 'ok' AND {post_visible_sql('p.id')}"),
        {"ids": ids})} if ids else set()
    out = []
    for r in rows:
        seen = [pid for pid in r["members"] if pid in visible]
        if len(seen) >= 2:
            out.append(SimpleNamespace(h=r["h"], ids=seen, c=len(seen), mx=max(seen), change=r["change_pct"]))
    return out, total


@router.get("/similar", dependencies=[Depends(canonical)])
async def list_similar(
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=100),
    pairs_only: bool = Query(False, alias="pairs"),
    untrained_only: bool = Query(False, alias="untrained"),
    db: AsyncSession = Depends(get_db),
):
    # status='ok' = the displayable curated set (matches list_posts; hides
    # near_dup/corrupt/lost rows that have no content). `count(*) over()` returns
    # the full cluster total from the SAME grouped scan, so we don't pay a second
    # full GROUP BY for pagination (was ~2x the page latency).
    from api.services.pool_visibility import post_visible_sql
    visible = post_visible_sql("p.id")

    from_table = await _from_table(db, offset, limit, pairs_only, untrained_only)
    table_rows = from_table[0] if from_table is not None else None
    if from_table is not None:
        rows, table_total = from_table
    elif pairs_only:
        # Only clusters holding BOTH a censored and an uncensored member — the
        # censored↔uncensored pairs used as decensor / detector training teachers.
        # untrained=1 → drop clusters that already fed the detector training set
        # (any member in censor_trained_post), so curation shows only fresh teachers.
        untrained_having = ("and not bool_or(tr.post_id is not null)" if untrained_only else "")
        sql = text(f"""
            with cens as (
                select distinct pt.post_id from post_tag pt
                join tag_name tn on tn.tag_id = pt.tag_id where tn.name in :ctags
            ), g as (
                select encode(p.perceptual_hash, 'hex') as h,
                       array_agg(p.id order by p.id) as ids,
                       count(*) as c, max(p.id) as mx
                from post p
                left join cens c on c.post_id = p.id
                left join censor_trained_post tr on tr.post_id = p.id
                where p.perceptual_hash is not null and p.status = 'ok' AND ({visible})
                group by p.perceptual_hash
                having count(*) >= 2
                   and bool_or(c.post_id is not null) and bool_or(c.post_id is null)
                   {untrained_having}
            )
            select h, ids, c, mx, count(*) over() as total
            from g order by mx desc limit :lim offset :off
        """).bindparams(bindparam("ctags", expanding=True))
        rows = (await db.execute(sql, {"lim": limit, "off": offset, "ctags": list(CENSOR_TAGS)})).all()
    else:
        sql = text(f"""
            with g as (
                select encode(perceptual_hash, 'hex') as h,
                       array_agg(id order by id) as ids,
                       count(*) as c, max(id) as mx
                from post p
                where perceptual_hash is not null and status = 'ok' AND ({visible})
                group by perceptual_hash having count(*) >= 2
            )
            select h, ids, c, mx, count(*) over() as total
            from g order by mx desc limit :lim offset :off
        """)
        rows = (await db.execute(sql, {"lim": limit, "off": offset})).all()

    total = table_total if from_table is not None else (rows[0].total if rows else 0)

    ids = [pid for r in rows for pid in r.ids]
    detail: dict[int, tuple] = {}
    censored: set[int] = set()
    if ids:
        dstmt = text("select id, version, image_width, image_height "
                     "from post where id in :ids").bindparams(
            bindparam("ids", expanding=True))
        for pid, ver, w, h in (await db.execute(dstmt, {"ids": ids})).all():
            detail[pid] = (ver, w, h)
        cstmt = text("select distinct pt.post_id from post_tag pt "
                     "join tag_name tn on tn.tag_id = pt.tag_id "
                     "where pt.post_id in :ids and tn.name in :ctags").bindparams(
            bindparam("ids", expanding=True), bindparam("ctags", expanding=True))
        for (pid,) in (await db.execute(cstmt, {"ids": ids, "ctags": list(CENSOR_TAGS)})).all():
            censored.add(pid)

    # lightweight per-cluster change-rate: diff the first two members' thumbnails (kept in similar_cluster once
    # its pass completed; computed here only on the old path)
    pair_ids = [] if table_rows is not None else [pid for r in rows for pid in r.ids[:2]]
    thumbs: dict[int, bytes] = {}
    if pair_ids:
        tstmt = text("select id, thumbnail from post where id in :ids").bindparams(
            bindparam("ids", expanding=True))
        for pid, th in (await db.execute(tstmt, {"ids": pair_ids})).all():
            if th is not None:
                thumbs[pid] = bytes(th)

    def _calc_changes():
        out = {}
        for r in rows:
            two = r.ids[:2]
            out[r.h] = (_change_pct(thumbs[two[0]], thumbs[two[1]])
                        if len(two) >= 2 and two[0] in thumbs and two[1] in thumbs else None)
        return out
    changes = ({r.h: r.change for r in rows} if table_rows is not None
               else await asyncio.get_event_loop().run_in_executor(None, _calc_changes))

    clusters = []
    for r in rows:
        posts = []
        for pid in r.ids:
            ver, w, h = detail.get(pid, (0, None, None))
            posts.append({"id": pid, "thumbnailUrl": _thumb(pid, ver),
                          "censored": pid in censored, "width": w, "height": h})
        clusters.append({"hash": r.h, "count": r.c, "change": changes.get(r.h), "posts": posts})
    return {"results": clusters, "total": total, "offset": offset, "limit": limit,
            "pairsOnly": pairs_only, "untrainedOnly": untrained_only}
