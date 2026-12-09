"""The same tag edit sent twice at once is one edit and one 409, never a 500.

Owner 2026-11-29: PATCH /api/post/1606363 came twice in one second on two workers; both read
version N, both inserted the added tag, and the later one failed on post_tag_pkey (500).
update_post locks the post row before it reads the version, so the later request waits,
reads N+1 and is answered version_conflict. The two requests are held until both have read
the post (or the lock keeps the second from getting there), so the race is not left to timing.
"""
import asyncio

from sqlalchemy import select, text

from api.db.models import User
from api.errors import KuraError
from api.routers import posts as P
from full_schema import cluster, load
from test_collector_next import run


def test_the_same_edit_twice_at_once_is_one_edit_and_one_conflict(monkeypatch):
    arrived = []
    both = asyncio.Event()
    resolve = P.get_or_create_tags

    async def held(db, names, *a, **k):
        # Each request waits here for the other one, at most a moment: without the lock
        # both arrive (and both insert); with it the second is still waiting on the row.
        arrived.append(1)
        if len(arrived) == 2:
            both.set()
        try:
            await asyncio.wait_for(both.wait(), 1.0)
        except TimeoutError:
            pass
        return await resolve(db, names, *a, **k)
    monkeypatch.setattr(P, "get_or_create_tags", held)

    async def scenario(sessions):
        async with sessions.begin() as db:
            await db.execute(text("ALTER TABLE pool ADD COLUMN IF NOT EXISTS membership_criteria jsonb"))
            await db.execute(text("ALTER TABLE pool_post ADD COLUMN IF NOT EXISTS added_by text"))
            await db.execute(text("""INSERT INTO "user"(id,creation_time,version,name,password_revision,rank,avatar_style)
                VALUES(1,now(),1,'editor',0,'administrator','gravatar')"""))
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES(1,1,now(),'safe','image','t1',10,'ok','','image/png')"""))

        async def edit():
            async with sessions() as db:
                user = (await db.execute(select(User).where(User.user_id == 1))).scalar_one()
                body = P.PostUpdateRequest(version=1, tags=["fixture_added"])
                try:
                    return (await P.update_post(1, body, db=db, auth_user=user)).version
                except KuraError as e:
                    return e.status

        outcomes = await asyncio.gather(edit(), edit())
        assert sorted(outcomes) == [2, 409], outcomes
        async with sessions() as db:
            assert (await db.execute(text("SELECT version FROM post WHERE id=1"))).scalar_one() == 2
            assert (await db.execute(text("SELECT count(*) FROM post_tag WHERE post_id=1"))).scalar_one() == 1
            assert (await db.execute(text("SELECT count(*) FROM post_tag_audit WHERE post_id=1"))).scalar_one() == 1

    with cluster() as (home, port):
        run(load(home, port), scenario)
