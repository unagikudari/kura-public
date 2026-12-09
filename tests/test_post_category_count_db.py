"""0254 (#256 (1), #274): 0247's per-post character count generalised to every counted category (character, artist).
0247's rows survive the migration, artist tags are counted beside character tags through the same triggers (insert,
delete, a tag moved from one counted category to another), post_character_count still reads as before, and the
reconcile reports drift per category under the names the Console reads."""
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

RECOUNT = """SELECT coalesce(jsonb_object_agg(c.name || ':' || s.post_id, s.n ORDER BY c.name, s.post_id), '{}') FROM (
    SELECT pt.post_id, t.category_id, count(*) AS n FROM post_tag pt JOIN tag t ON t.id = pt.tag_id
    WHERE t.category_id IN (SELECT category_id FROM post_category_count_category) GROUP BY 1, 2) s
    JOIN tag_category c ON c.id = s.category_id"""
KEPT = """SELECT coalesce(jsonb_object_agg(c.name || ':' || p.post_id, p.n ORDER BY c.name, p.post_id), '{}')
    FROM post_category_count p JOIN tag_category c ON c.id = p.category_id"""


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _reconcile():
    spec = importlib.util.spec_from_file_location("rec", ROOT / "scripts" / "character_count_reconcile.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_counts_survive_0254_and_artist_tags_are_counted(tmp_path):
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

        cats = {r[0]: r[1] for r in (await sql("SELECT name, id FROM tag_category")).all()}
        char, artist, general = cats["character"], cats["artist"], cats["general"]
        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,5) i""")
        await sql(f"INSERT INTO tag(id,category_id,creation_time,version) VALUES (901,{char},now(),1),"
                  f"(911,{artist},now(),1),(912,{artist},now(),1),(921,{general},now(),1)")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'char_a',0),(911,'art_a',0),(912,'art_b',0),"
                  "(921,'gen_a',0)")
        # under 0247: two character rows kept by the old triggers
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (1,901),(2,901),(1,911)")
        assert json.loads(json.dumps(await one("SELECT jsonb_object_agg(post_id, n) FROM post_character_count"))) == {"1": 1, "2": 1}

        _alembic(url, "head")
        assert await one(KEPT) == {"character:1": 1, "character:2": 1}               # copied; artist comes from the pass
        assert await one("SELECT jsonb_object_agg(post_id, n) FROM post_character_count") == {"1": 1, "2": 1}
        assert await one("SELECT relkind FROM pg_class WHERE relname = 'post_character_count'") in ("v", b"v")

        async with AsyncSession(engine) as db:
            out = await rec.run(db, new_pass=True, batch=2)
        assert out["completed"] and out["drift_by_category"] == {"artist": 1, "character": 0}
        assert await one(KEPT) == await one(RECOUNT) == {"artist:1": 1, "character:1": 1, "character:2": 1}

        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (3,911),(3,912),(4,921),(4,901)")
        assert await one(KEPT) == await one(RECOUNT)
        await sql("DELETE FROM post_tag WHERE post_id = 3 AND tag_id = 911")
        assert await one(KEPT) == await one(RECOUNT)
        await sql(f"UPDATE tag SET category_id = {char} WHERE id = 912")             # artist → character
        assert await one(KEPT) == await one(RECOUNT)
        assert (await one(KEPT))["character:3"] == 1 and "artist:3" not in await one(KEPT)
        await sql(f"UPDATE tag SET category_id = {general} WHERE id = 911")          # artist → not counted
        assert await one(KEPT) == await one(RECOUNT)
        await sql("DELETE FROM post WHERE id = 1")
        assert await one(KEPT) == await one(RECOUNT)

        async with AsyncSession(engine) as db:
            out = await rec.run(db, new_pass=True)
        assert out["completed"] and out["drift"] == 0 and out["drift_by_category"] == {"artist": 0, "character": 0}
        status = tmp_path / "status.json"
        rec.write_status(out, status)
        assert [r["name"] for r in json.loads(status.read_text())["rows"]] == ["tagger:artist_count_drift",
                                                                              "tagger:character_count_drift"]
        await engine.dispose()

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0249")
        asyncio.run(scenario(url))
