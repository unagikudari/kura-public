"""0258 (#282): per-tag pin counts and the machine marks (post_tag_pin_machine), kept by post_tag_pin's statement triggers.

Every way a pin is written (insert, ON CONFLICT flip, a tag merge's UPDATE of tag_id, delete, a post's cascade) leaves
tag_pin_count equal to a recount; the reconcile's first run fills what predates the migration, and a later run finds
no drift."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402

RECOUNT = """SELECT coalesce(jsonb_object_agg(tag_id, jsonb_build_array(p, a, mp, ma) ORDER BY tag_id), '{}') FROM (
    SELECT tag_id, count(*) FILTER (WHERE state = 'present') p, count(*) FILTER (WHERE state = 'absent') a,
           count(m.post_id) FILTER (WHERE state = 'present') mp, count(m.post_id) FILTER (WHERE state = 'absent') ma
    FROM post_tag_pin LEFT JOIN post_tag_pin_machine m USING (post_id, tag_id) GROUP BY tag_id) s"""
MARKS = "SELECT coalesce(jsonb_agg(post_id || ':' || tag_id ORDER BY post_id, tag_id), '[]') FROM post_tag_pin_machine"
KEPT = """SELECT coalesce(jsonb_object_agg(tag_id, jsonb_build_array(present, absent, machine_present, machine_absent)
          ORDER BY tag_id), '{}') FROM tag_pin_count WHERE present + absent + machine_present + machine_absent > 0"""
PIN = "INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) VALUES "


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _reconcile():
    spec = importlib.util.spec_from_file_location("rec", ROOT / "scripts" / "tag_pin_count_reconcile.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pin_counts_follow_every_write_and_the_reconcile_finds_no_drift(tmp_path):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    rec = _reconcile()

    async def scenario(url):
        engine = create_async_engine(url)

        async def sql(q, **p):
            async with engine.begin() as c:
                await c.execute(text('SET SESSION AUTHORIZATION "kura"'))
                return await c.execute(text(q), p)

        async def one(q):
            async with engine.connect() as c:
                return (await c.execute(text(q))).scalar()

        general = (await sql("SELECT id FROM tag_category WHERE name = 'general'")).scalar()
        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        await sql(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES "
                  f"(901,{general},now(),1),(902,{general},now(),1),(903,{general},now(),1)")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'t_a',0),(902,'t_b',0),(903,'t_c',0)")
        # the machine added t_a to posts 1-3 and t_b to post 4; a person added t_a to post 5
        await sql("INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,added_tags) VALUES "
                  "(1,'release','r','auto_tag','{t_a}'),(2,'release','r','auto_tag','{t_a,t_b}'),"
                  "(3,'release','r','auto_tag','{t_a}'),(4,'release','r','auto_tag','{t_b}'),"
                  "(5,'human','u','manual','{t_a}')")
        # pins from before the migration
        await sql(PIN + "(1,901,'absent','u'),(5,901,'present','u')")

        _alembic(url, "head")
        assert await one(KEPT) == {}                                       # only changes since the migration
        async with AsyncSession(engine) as db:
            out = await rec.run(db, batch=1)
        assert out == {"pin_count_drift": 0, "pin_machine_flag_drift": 1}   # the batch recounted its tag
        assert await one(KEPT) == await one(RECOUNT) == {"901": [1, 1, 0, 1]}

        await sql(PIN + "(2,901,'absent','u'),(3,901,'present','u'),(4,902,'absent','u'),(6,902,'absent','u')")
        assert await one(KEPT) == await one(RECOUNT)
        assert (await one(KEPT))["901"] == [2, 2, 1, 2]                    # post 3 machine-present, post 2 machine-absent
        await sql(PIN + "(3,901,'absent','u') ON CONFLICT (post_id, tag_id) DO UPDATE SET state = EXCLUDED.state")
        assert await one(KEPT) == await one(RECOUNT)
        # a tag merge: t_b becomes an alias of t_c and its pins move — the mark moves with its pin
        await sql("UPDATE tag_name SET tag_id = 903, ord = 1 WHERE tag_id = 902")
        await sql("UPDATE post_tag_pin SET tag_id = 903 WHERE tag_id = 902")
        assert await one(KEPT) == await one(RECOUNT)
        assert "902" not in await one(KEPT) and (await one(KEPT))["903"] == [0, 2, 0, 1]
        assert await one(MARKS) == ["1:901", "2:901", "3:901", "4:903"]
        await sql("DELETE FROM post_tag_pin WHERE post_id = 2 AND tag_id = 901")
        assert await one(KEPT) == await one(RECOUNT)
        await sql("DELETE FROM post WHERE id = 3")                          # cascade
        assert await one(KEPT) == await one(RECOUNT)
        assert await one(MARKS) == ["1:901", "4:903"]                     # removed pins took their marks

        async with AsyncSession(engine) as db:
            out = await rec.run(db)
        assert out == {"pin_count_drift": 0, "pin_machine_flag_drift": 0}
        status = tmp_path / "status.json"
        rec.write_status(out, path=status)
        doc = json.loads(status.read_text())
        assert doc["state"] == "ok"
        assert [r["name"] for r in doc["rows"]] == ["tagger:pin_count_drift", "tagger:pin_machine_flag_drift"]
        rec.write_status({"pin_count_drift": 2, "pin_machine_flag_drift": 0}, path=status)
        assert json.loads(status.read_text())["state"] == "error"
        rec.write_status({"pin_count_drift": 2, "pin_machine_flag_drift": 0}, first=True, path=status)
        assert json.loads(status.read_text())["state"] == "ok"
        await engine.dispose()

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0257")
        asyncio.run(scenario(url))
