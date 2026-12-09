"""0227 (owner 2026-12-03 via kuralead): a defer's release condition may be {"any": [...]}, released when any condition
is met; v1 conditions behave exactly as before. Runs the migration's own function bodies on a throwaway PostgreSQL."""
import importlib

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401

mig = importlib.import_module("api.alembic.versions.0227_disposition_condition_any")

SCHEMA = [
    "CREATE TABLE tag_name(tag_id int, name text)",
    "CREATE FUNCTION public.tagger_tag_id_of(p text) RETURNS int LANGUAGE sql AS $$ SELECT tag_id FROM tag_name WHERE name=p LIMIT 1 $$",
    "CREATE TABLE tagger_allowed_executor(db_role text, scope text)",
    "INSERT INTO tagger_allowed_executor SELECT session_user, 'reconciler-control'",
    """CREATE TABLE tagger_candidate_disposition(seq bigserial PRIMARY KEY, tag text NOT NULL, tag_id int, disposition text NOT NULL,
         reason_class text NOT NULL, reason text NOT NULL, decided_by text NOT NULL, actor_type text NOT NULL,
         decided_at timestamptz DEFAULT now(), valid_until timestamptz, release_condition jsonb, cond_version int,
         supersedes_seq bigint, CONSTRAINT ck_tcd_cond_versioned CHECK ((release_condition IS NULL) = (cond_version IS NULL)),
         CONSTRAINT ck_tcd_defer_needs_expiry CHECK (disposition <> 'defer' OR valid_until IS NOT NULL OR release_condition IS NOT NULL))""",
    """CREATE FUNCTION bind() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.tag_id := tagger_tag_id_of(NEW.tag); RETURN NEW; END $$""",
    "CREATE TRIGGER b BEFORE INSERT ON tagger_candidate_disposition FOR EACH ROW EXECUTE FUNCTION bind()",
    "CREATE TABLE tagger_gt_label(tag_id int, verdict text)",
    "INSERT INTO tag_name VALUES (1,'a'),(2,'b'),(3,'c')",
]


def cond(metric, value):
    return {"metric": metric, "op": "grows_past", "value": value}


def test_any_releases_on_either_metric_and_v1_is_unchanged(search_database):
    import json

    async def scenario():
        engine = create_async_engine(search_database.replace("postgresql://", "postgresql+asyncpg://"))
        async with engine.begin() as c:
            for s in SCHEMA:
                await c.execute(text(s))
            await c.execute(text(mig._RECORD_NEW))
            await c.execute(text(mig._EXPIRE_NEW))

        async def record(tag, rc):
            async with engine.begin() as c:
                return (await c.execute(text(
                    "SELECT tagger_governed_record_candidate_disposition(:t,'defer','owner_deferred_stale_training','r','owner','human',NULL,CAST(:rc AS jsonb),NULL)"),
                    {"t": tag, "rc": json.dumps(rc)})).scalar()

        async def expire(tag):
            async with engine.begin() as c:
                return (await c.execute(text("SELECT tagger_governed_expire_candidate_disposition(:t,'reconciler:expiry')"), {"t": tag})).scalar()

        async def labels(tag_id, verdict, n):
            async with engine.begin() as c:
                await c.execute(text("INSERT INTO tagger_gt_label SELECT :i, :v FROM generate_series(1,:n)"), {"i": tag_id, "v": verdict, "n": n})

        await record("a", {"any": [cond("gt_negative_total", 149), cond("gt_positive_total", 29)]})
        await record("b", {"any": [cond("gt_negative_total", 149), cond("gt_positive_total", 29)]})
        await record("c", cond("gt_negative_total", 9))                       # v1
        async with engine.begin() as c:
            versions = dict((await c.execute(text("SELECT tag, cond_version FROM tagger_candidate_disposition"))).all())
        assert versions == {"a": 2, "b": 2, "c": 1}
        assert await expire("a") is None and await expire("b") is None and await expire("c") is None
        await labels(1, "positive", 30)                                       # a: positives grew past 29
        await labels(2, "negative", 149)                                      # b: negatives at 149, not past
        await labels(3, "negative", 10)                                       # c: v1 past 9
        assert await expire("a") is not None
        assert await expire("b") is None
        assert await expire("c") is not None
        await labels(2, "negative", 1)
        assert await expire("b") is not None
        for bad in ({"any": []}, {"any": [cond("gt_negative_total", 1)] * 5}, {"any": [cond("other", 1)]},
                    {"any": [cond("gt_negative_total", 1)], "extra": 1}, {"any": [{"metric": "gt_negative_total", "op": "grows_past", "value": "x"}]}):
            with pytest.raises(Exception):
                await record("a", bad)
        await engine.dispose()

    import asyncio
    asyncio.run(scenario())
