"""0259 (#283): which GT labels may teach, and each tag's teaching counts and hash, kept by triggers.

The oracle is the rule as written today (api/tagger_core/post_exclusion.training_label): after every kind of write
(a label added, flipped, removed; a post excluded from learning; a crossdressing tag on a count label's post, added and
removed; an evaluation review answering a pin) the kept state equals the oracle, and the daily reconcile then finds no
drift. The migration's copies of the rule's lists equal the code's."""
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

sys.path.insert(0, str(ROOT))
from api.tagger_core.post_exclusion import EVALUATION_PURPOSES, training_label  # noqa: E402
from api.tagger_core import count_policy  # noqa: E402

FIELDS = """count(*) FILTER (WHERE g.verdict = 'positive'), count(*) FILTER (WHERE g.verdict = 'negative'),
    count(*) FILTER (WHERE g.verdict = 'positive' AND g.derived_from = 'human_correction'),
    count(*) FILTER (WHERE g.verdict = 'negative' AND g.derived_from = 'human_correction'),
    coalesce(bit_xor(hashtextextended(g.post_id || ':' || g.verdict || ':' || g.derived_from, 0)), 0)"""
ORACLE = f"""SELECT coalesce(jsonb_object_agg(tag_id, a ORDER BY tag_id), '{{}}') FROM (
    SELECT g.tag_id, jsonb_build_array({FIELDS}) AS a FROM tagger_gt_label g WHERE {training_label('g')}
    GROUP BY g.tag_id) s"""
KEPT = """SELECT coalesce(jsonb_object_agg(tag_id, jsonb_build_array(positive, negative, human_positive, human_negative,
          label_hash) ORDER BY tag_id), '{}') FROM tagger_gt_tag_state WHERE positive + negative > 0"""
WITHHELD = """SELECT coalesce(jsonb_object_agg(tag_id || ':' || post_id, reasons ORDER BY tag_id, post_id), '{}')
              FROM tagger_gt_withheld"""
EVENT = """INSERT INTO tagger_human_review_event (actor_id, actor_name, request_id, request_sha256, queue_sha256,
    post_id, decision, source_context, audit_id) VALUES (1, 'owner', gen_random_uuid(), repeat('a', 64),
    repeat('b', 64), :post, 'absent', CAST(:ctx AS jsonb), :audit)"""


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _module(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_lists_equal_the_rule():
    mig = _module("api/alembic/versions/0259_gt_tag_state.py", "m0259")
    assert mig.EVALUATION_PURPOSES == EVALUATION_PURPOSES
    assert mig.COUNT_TAGS == count_policy.COUNT_TAGS
    assert mig.CROSSDRESS_TAGS == count_policy.CROSSDRESS_TAGS


def test_teaching_state_follows_every_write_and_the_reconcile_finds_no_drift(tmp_path):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    rec = _module("scripts/gt_tag_state_reconcile.py", "rec")

    async def scenario(url):
        engine = create_async_engine(url)

        async def sql(q, role="kura", **p):
            async with engine.begin() as c:
                await c.execute(text(f'SET LOCAL ROLE "{role}"'))
                return await c.execute(text(q), p)

        async def label(q, **p):
            return await sql(q, role="kura_reconciler", **p)

        async def one(q):
            async with engine.connect() as c:
                return (await c.execute(text(q))).scalar()

        general = (await sql("SELECT id FROM tag_category WHERE name = 'general'")).scalar()
        await sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
            SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        await sql(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 "
                  "FROM generate_series(901,905) i")
        await sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'t_a',0),(902,'1boy',0),(903,'otoko_no_ko',0),"
                  "(904,'t_b',0),(905,'tagger-training-exclude',0)")
        await sql("INSERT INTO tag_policy(tag_id, exclude_from_learning, note) VALUES (905, true, 'test') "
                  "ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true")
        # labels from before the migration
        await label("INSERT INTO tagger_gt_label(tag,tag_id,post_id,verdict,derived_from) VALUES "
                    "('t_a',901,1,'positive','human_correction'),('t_a',901,2,'negative','human_correction'),"
                    "('1boy',902,3,'positive','human_correction'),('t_b',904,5,'positive','pool_seed')")

        _alembic(url, "head")
        # the review answer's own indexing needs a whole review set; this test is about the GT state only
        await sql("ALTER TABLE tagger_human_review_event DISABLE TRIGGER tagger_review_answer_index, "
                  "DISABLE TRIGGER tagger_review_set_completion", role="postgres")
        assert await one(KEPT) == {}
        async with AsyncSession(engine) as db:
            out = await rec.run(db)
        assert out == {"gt_state_drift": 3, "gt_withheld_drift": 0, "tags": 3}
        assert await one(KEPT) == await one(ORACLE)

        await label("INSERT INTO tagger_gt_label(tag,tag_id,post_id,verdict,derived_from) VALUES "
                    "('t_a',901,4,'positive','human_correction')")
        assert await one(KEPT) == await one(ORACLE)
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (4,905)")              # post 4 leaves learning
        assert await one(WITHHELD) == {"901:4": ["excluded"]}
        assert await one(KEPT) == await one(ORACLE)
        await sql("INSERT INTO post_tag(post_id,tag_id) VALUES (3,903)")              # crossdressing on a 1boy label
        assert await one(WITHHELD) == {"901:4": ["excluded"], "902:3": ["count_exempt"]}
        assert await one(KEPT) == await one(ORACLE)
        await sql("INSERT INTO post_tag_pin(post_id,tag_id,state,pinned_by,audit_id) VALUES (2,901,'absent','u',555)")
        assert await one(KEPT) == await one(ORACLE)                                   # an ordinary pin: still teaches
        ctx = json.dumps({"queue": {"purpose": EVALUATION_PURPOSES[0]}})
        await sql(EVENT, post=2, ctx=ctx, audit=555)                            # ...answered on an evaluation set
        assert (await one(WITHHELD))["901:2"] == ["evaluation"]
        assert await one(KEPT) == await one(ORACLE)
        await sql(EVENT, post=1, ctx=json.dumps({"queue": {"purpose": "routine"}}), audit=556)
        assert await one(KEPT) == await one(ORACLE)
        before = (await one(KEPT))["901"]
        await label("UPDATE tagger_gt_label SET verdict = 'negative' WHERE tag_id = 901 AND post_id = 1")   # a flip
        assert await one(KEPT) == await one(ORACLE)
        after = (await one(KEPT))["901"]
        assert after[0] + after[1] == before[0] + before[1] and after[4] != before[4]  # same size, new identity
        await sql("DELETE FROM post_tag WHERE post_id = 3 AND tag_id = 903")
        assert "902:3" not in await one(WITHHELD)
        assert await one(KEPT) == await one(ORACLE)
        await label("DELETE FROM tagger_gt_label WHERE tag_id = 901 AND post_id = 2")
        assert "901:2" not in await one(WITHHELD)                                     # went with its label
        assert await one(KEPT) == await one(ORACLE)
        await sql("DELETE FROM post_tag WHERE post_id = 4 AND tag_id = 905")          # post 4 back in learning
        assert await one(WITHHELD) == {}
        assert await one(KEPT) == await one(ORACLE)

        async with AsyncSession(engine) as db:
            out = await rec.run(db)
        assert out["gt_state_drift"] == 0 and out["gt_withheld_drift"] == 0
        status = tmp_path / "status.json"
        rec.write_status(out, path=status)
        doc = json.loads(status.read_text())
        assert doc["state"] == "ok"
        assert [r["name"] for r in doc["rows"]] == ["tagger:gt_state_drift", "tagger:gt_withheld_drift"]
        await engine.dispose()

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0257")
        asyncio.run(scenario(url))
