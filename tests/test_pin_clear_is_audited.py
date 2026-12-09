"""Clearing a pin leaves an audit row (0250, the lead 12-05): both clearing paths in api/routers/posts.py write
source 'pin_clear:<tag>', the database accepts it, and the replica widens its check first (REPLICA_DDL)."""
from __future__ import annotations

import asyncio
import importlib
import re
from pathlib import Path

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]
migration = importlib.import_module("api.alembic.versions.0250_pin_clear_audit")


def test_every_pin_delete_in_the_router_is_followed_by_its_audit_row():
    src = (REPO / "api/routers/posts.py").read_text()
    deletes = [m.start() for m in re.finditer(r'DELETE FROM post_tag_pin WHERE post_id = :pid AND tag_id = :tid', src)]
    assert len(deletes) == 2
    for at in deletes:
        assert "pin_clear:" in src[at:at + 900], "a pin is cleared without its audit row"


def test_the_replica_widens_first_and_the_canonical_does_not_scan():
    assert "pin_clear:%" in migration.REPLICA_DDL and migration.OLD_CODE_COMPATIBLE is True


def test_the_database_accepts_a_pin_clear_row():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)
        async with engine.begin() as db:
            await db.execute(text("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                VALUES (1,1,now(),'safe','image','t1',10,'ok','','image/png')"""))
            await db.execute(text("INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,added_tags,removed_tags) "
                                  "VALUES (1,'human','owner','pin_clear:smile','{}','{}')"))
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
