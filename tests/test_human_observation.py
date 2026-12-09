"""human_observation (0239, #219): append-only, written only by human_observation_record, retraction by a new row with
a reason, the source row moved once; the import reads Kura post ids from kura1's blob paths."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]


def test_the_import_reads_the_post_from_the_blob_path():
    spec = importlib.util.spec_from_file_location("hoi", REPO / "scripts/human_observation_import.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    assert mod.post_id("/home/u/kura/data-images/posts/629410_1f85ad01b0fd71ea.webp") == 629410
    with pytest.raises(ValueError):
        mod.post_id("/elsewhere/629410.webp")
    assert mod.strip_nulls({"a": 1, "b": None}) == {"a": 1}
    assert mod.OBSERVED_BY != "owner"


def test_append_only_and_retraction_by_a_new_row():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **p):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), p)
                return r.all() if r.returns_rows else []

        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES (1,1,now(),'safe','image','t1',10,'ok','','image/png')"""))
        rec = ("SELECT human_observation_record(1, 'pose', 'person_1', CAST(:d AS jsonb), 'desk (kura1 annotate UI)', now(), "
               ":r, :why, 'kura1', :ref)")
        oid = (await run(rec, d='{"pose_slug": "lying"}', r=None, why=None, ref="kura1:observation:a"))[0][0]
        assert (await run(rec, d='{"pose_slug": "lying"}', r=None, why=None, ref="kura1:observation:a"))[0][0] is None  # once
        with pytest.raises(Exception):
            await run(rec, d='{}', r=oid, why=None, ref=None)            # a retraction needs a reason
        await run(rec, d='{}', r=oid, why="wrong person (test)", ref=None)
        assert (await run("SELECT count(*) FROM human_observation_current"))[0][0] == 0
        for sql in ("UPDATE human_observation SET subject='x'", "DELETE FROM human_observation",
                    "INSERT INTO human_observation(post_id,domain,detail,observed_by,observed_at,source) "
                    "VALUES (1,'pose','{}','x',now(),'kura')"):
            with pytest.raises(Exception):
                await run(sql)
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
