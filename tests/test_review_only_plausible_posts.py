"""Owner principle 2026-12-02: 「画像判定は、そのタグが付いている蓋然性があるものだけを判定したい」 — a recheck or
support set asks a tag only of posts where it plausibly applies (api/tagger_core/plausibility.py)."""
import asyncio, hashlib, json, sys
from pathlib import Path

import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).parent))
from test_human_review_live import pg, url, queue, setup   # noqa: F401  (fixtures)
from test_review_set_registry import migrate
from api.services import human_review
from api.services import review_set_registry as registry
from api.tagger_core import plausibility


def test_cue_file_is_usable_sql():
    for tag, cues in plausibility.cues().items():
        assert cues and all(isinstance(c, str) for c in cues), tag
    sql = plausibility.plausible("p.id", ":tag")
    assert "%" not in sql


def test_score_based_and_age_sets_are_not_filtered():
    assert not plausibility.applies("historical_label_recheck", "priority_boundary", "pig")
    assert not plausibility.applies("historical_label_recheck", "historical_human_training", "child")
    assert not plausibility.applies("base_comparison", "base_comparison", "pig")
    assert plausibility.applies("training_support", "frozen_training_support", "pig")


def test_an_unrelated_post_is_refused_and_hidden(url):
    async def go():
        engine, sessions = await setup(url)
        try:
            await migrate(engine)
            async with sessions() as db:
                await db.execute(text("""INSERT INTO post(id,creation_time,safety,type,checksum,"mime-type",version,status,data,media_location)
                    VALUES(103,now(),'safe','image','fixture103','image/png',1,'ok',decode('010203','hex'),'pg')"""))
                await db.commit()
                q = dict(queue(), post_ids=[101, 102, 103],
                         media_sha256={str(i): hashlib.sha256(b'\1\2\3').hexdigest() for i in (101, 102, 103)})
                q.pop("queue_sha256")
                raw = json.dumps(q).encode()
                with pytest.raises(Exception, match="review_implausible_member"):
                    await registry.import_sets(db, {hashlib.sha256(raw).hexdigest() + ".json": raw})
                await db.rollback()
                # 101 carries the tag, 102 has a pin for it (already a question); 103 has nothing: not shown
                assert await human_review.reviewable_post_ids(db, dict(q, queue_sha256="1" * 64)) == [101, 102]
                # the tagger once added it: plausible
                await db.execute(text("""INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,added_tags)
                    VALUES(103,'release','r','auto_tag','{fixture}')"""))
                assert await human_review.reviewable_post_ids(db, dict(q, queue_sha256="1" * 64)) == [101, 102, 103]
                await db.rollback()
        finally:
            await engine.dispose()
    asyncio.run(go())
