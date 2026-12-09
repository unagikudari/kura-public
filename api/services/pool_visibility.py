"""One policy for fresh reads of a pool and of its member posts."""
from __future__ import annotations

import functools
import re

from sqlalchemy import func, literal, literal_column, or_, select
from sqlalchemy.orm import aliased
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

from api.db.models import Pool, PoolPost, Post
from api.errors import KuraError

POST_FILE = re.compile(r"(?:posts/(?:custom-thumbnails/)?|generated-thumbnails/)([1-9][0-9]{0,9})_[^/]+")


def hidden_only_posts():
    """Posts that belong only to hidden pools, as stored on the listing row (post_listing.hidden_only, kept by
    triggers on pool.hidden and pool_post since 0218). It used to be rebuilt per statement (~60 ms, #150)."""
    from api.read_models.post_listing import listing
    return select(listing.c.post_id).where(listing.c.hidden_only.is_(True))


def post_visible(post_id, *, scan=False):
    """A post is visible unless every pool it belongs to is hidden (no pool: visible).

    Two equivalent forms: ``scan=True`` for statements over many posts (the grid and its
    count) excludes the hidden-only set computed once; the default checks one post's
    memberships directly, which is what single-post and small-list reads need (the set form
    cost ~50 ms per call there, 2.4 s per review image)."""
    if not hasattr(post_id, "not_in"):
        post_id = literal(post_id)
    if scan:
        return post_id.not_in(hidden_only_posts())
    hidden, visible = aliased(Pool), aliased(Pool)
    hp, vp = aliased(PoolPost), aliased(PoolPost)
    in_visible = (select(vp.post_id).join(visible, visible.pool_id == vp.pool_id)
                  .where(vp.post_id == post_id, visible.hidden.is_(False)))
    only_hidden = (select(hp.post_id).join(hidden, hidden.pool_id == hp.pool_id)
                   .where(hp.post_id == post_id, hidden.hidden.is_(True), ~in_visible.exists()))
    return ~only_hidden.exists()


@functools.lru_cache(maxsize=256)
def post_visible_sql(expression, *, scan=False):
    """SQL for static, trusted aliases used by read-model queries.

    Always parenthesized: the clause is ``NOT EXISTS(..) OR EXISTS(..)``, and callers
    splice it after ``AND`` — unparenthesized, ``A AND NOT X OR Y`` became
    ``(A AND NOT X) OR Y``, scanning every post (4 s per review-set load) and
    admitting posts outside the caller's filter.

    Cached: the text depends only on the arguments, and building and compiling the expression cost ~3 ms a call —
    the review refill called it ~2,400 times a run, about 8 s of CPU every minute (kuralead 2026-12-04)."""
    return "(" + str(post_visible(literal_column(expression), scan=scan)) + ")"


async def pool_covers(db, pool_ids, *, safe=False):
    """Resolve gallery covers in one read, preserving an available preferred cover.

    Plain SQL with an alias per post read: the ORM form checked visibility inside a correlated subquery whose
    `post` was correlated to the outer statement's `post`, so a visible pool's stored cover was kept even when that
    post belonged only to hidden pools (the pool list showed it; the hidden-pools test caught it, 12-06)."""
    if not pool_ids:
        return {}
    from sqlalchemy import text
    safe_c = " AND c.safety = 'safe'" if safe else ""
    safe_q = " AND q.safety = 'safe'" if safe else ""
    rows = await db.execute(text(f"""
        SELECT pl.id, p.id, p.source
        FROM pool pl
        JOIN post p ON p.id = coalesce(
            (SELECT c.id FROM post c WHERE c.id = pl.cover_post_id AND c.status = 'ok'
                AND {post_visible_sql("c.id")}{safe_c}),
            (SELECT q.id FROM pool_post pp JOIN post q ON q.id = pp.post_id
              WHERE pp.pool_id = pl.id AND q.status = 'ok' AND {post_visible_sql("q.id")}{safe_q}
              ORDER BY pp.ord, q.id LIMIT 1))
        WHERE pl.id = ANY(CAST(:ids AS int[])) AND pl.hidden IS false"""), {"ids": list(pool_ids)})
    return {pool_id: (post_id, source) for pool_id, post_id, source in rows}


async def require_visible_post(db, post_id):
    if not (await db.execute(select(post_visible(post_id)))).scalar_one():
        raise KuraError(404, "post_not_found", fix="Check the post ID and its pool visibility.")


class VisibleMediaFiles(StaticFiles):
    async def get_response(self, path, scope):
        match = POST_FILE.fullmatch(path)
        if match:
            from api.db.session import async_session

            post_id = int(match[1])
            if post_id >= 2**31:
                return Response(status_code=404)
            async with async_session() as db:
                await require_visible_post(db, post_id)
        response = await super().get_response(path, scope)
        if match:
            response.headers["Cache-Control"] = "private, no-cache"
        return response
