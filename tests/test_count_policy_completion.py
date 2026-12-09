"""Owner 2026-12-03 (count_policy): a solo otoko_no_ko post is 1boy; the tagger's completion does not assert 1girl."""
from sqlalchemy import text
from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401
from test_claim_storage import initialize_completion_database
from api.schemas.tagging import TagItem
from api.services import tagging


def test_solo_otoko_no_ko_is_not_asserted_1girl(search_database, monkeypatch):
    monkeypatch.setattr(tagging, '_reap_cache', None)

    async def authority(db):
        return frozenset()
    monkeypatch.setattr(tagging, '_reap_authorized_tags', authority)

    async def names(db):
        return set((await db.execute(text(
            "SELECT n.name FROM post_tag pt JOIN tag_name n ON n.tag_id=pt.tag_id AND n.ord=0 WHERE pt.post_id=1"
        ))).scalars())

    async def scenario(sessions):
        await initialize_completion_database(sessions)
        async with sessions.begin() as db:
            await db.execute(text("INSERT INTO tag(id,category_id,version,creation_time,post_count) SELECT i,1,1,now(),0 FROM generate_series(7,9)i"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES(7,'1girl',0),(8,'solo',0),(9,'otoko_no_ko',0)"))
        async with sessions() as db:
            # without the rule's tags, 1girl is asserted as before
            await tagging.complete_auto_tag(db, 1, 'ok', [TagItem(name='1girl'), TagItem(name='solo')], None,
                                            source='actor-a', reap_scope='own', host='t', release_id=1)
            assert {'1girl', 'solo'} <= await names(db)
            # the tagger proposes otoko_no_ko itself: its own 1girl claim is dropped and not re-asserted
            await tagging.complete_auto_tag(db, 1, 'ok', [TagItem(name=n) for n in ('1girl', 'solo', 'otoko_no_ko')],
                                            None, source='actor-a', reap_scope='own', host='t', release_id=1)
            assert '1girl' not in await names(db) and {'solo', 'otoko_no_ko'} <= await names(db)
            # an alias of otoko_no_ko on the post is the same tag
            await db.execute(text("DELETE FROM post_tag WHERE post_id=1 AND tag_id=(SELECT tag_id FROM tag_name WHERE name='otoko_no_ko')"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES(9,'trap',1)"))
            await db.commit()
            await tagging.complete_auto_tag(db, 1, 'ok', [TagItem(name=n) for n in ('1girl', 'solo', 'trap')],
                                            None, source='actor-b', reap_scope='off', host='t', release_id=1)
            assert '1girl' not in await names(db)
            # not solo: the count is not decided by the rule, 1girl is asserted
            await db.execute(text("DELETE FROM post_tag WHERE post_id=1 AND tag_id=(SELECT tag_id FROM tag_name WHERE name='solo' AND ord=0)"))
            await db.commit()
            await tagging.complete_auto_tag(db, 1, 'ok', [TagItem(name='1girl'), TagItem(name='otoko_no_ko')], None,
                                            source='actor-b', reap_scope='off', host='t', release_id=1)
            assert '1girl' in await names(db)
    run(search_database, scenario)


def test_apply_writes_1boy_for_solo_otoko_no_ko_and_rolls_back(search_database, monkeypatch, tmp_path):
    """scripts/count_policy_apply.py on a real database: only solo + otoko_no_ko + 1girl posts change, people's
    1girl stays, and rollback.sql restores what the run changed."""
    import importlib.util
    import subprocess
    from pathlib import Path
    import psycopg2

    async def scenario(sessions):
        await initialize_completion_database(sessions)
        async with sessions.begin() as db:
            await db.execute(text("INSERT INTO tag(id,category_id,version,creation_time,post_count) SELECT i,1,1,now(),0 FROM generate_series(7,10)i"))
            await db.execute(text("INSERT INTO tag_name(tag_id,name,ord) VALUES(7,'1girl',0),(8,'solo',0),(9,'otoko_no_ko',0),(10,'1boy',0)"))
            await db.execute(text("INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,\"mime-type\") "
                                  "SELECT i,1,now(),'safe','image','t'||i,100,'ok','','image/png' FROM generate_series(2,5)i"))
            # 2: rule applies, no 1boy; 3: rule applies, has 1boy; 4: not solo; 5: a person pinned 1girl present
            await db.execute(text("INSERT INTO post_tag(post_id,tag_id) VALUES(2,7),(2,8),(2,9),(3,7),(3,8),(3,9),(3,10),(4,7),(4,9),(5,7),(5,8),(5,9)"))
            await db.execute(text("INSERT INTO post_tag_pin(post_id,tag_id,state) VALUES(5,7,'present')"))
    run(search_database, scenario)

    spec = importlib.util.spec_from_file_location("count_policy_apply", Path(__file__).parents[1] / "scripts/count_policy_apply.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from tagger import kura_db
    monkeypatch.setattr(kura_db, "connect_canonical", lambda **kw: psycopg2.connect(search_database))
    assert module.main(["--out", str(tmp_path), "--execute", "--date", "20990101"]) == 0

    def tags():
        with psycopg2.connect(search_database) as c, c.cursor() as cur:
            cur.execute("SELECT post_id, array_agg(n.name ORDER BY n.name) FROM post_tag pt JOIN tag_name n ON n.tag_id=pt.tag_id AND n.ord=0 "
                        "WHERE post_id BETWEEN 2 AND 5 GROUP BY 1 ORDER BY 1")
            return dict(cur.fetchall())
    after = tags()
    assert after[2] == ['1boy', 'otoko_no_ko', 'solo'] and after[3] == ['1boy', 'otoko_no_ko', 'solo']
    assert after[4] == ['1girl', 'otoko_no_ko'] and after[5] == ['1girl', 'otoko_no_ko', 'solo']
    with psycopg2.connect(search_database) as c, c.cursor() as cur:
        cur.execute("SELECT post_id, actor_type, actor_id, added_tags, removed_tags FROM post_tag_audit WHERE actor_id LIKE 'policy:%' ORDER BY 1")
        assert cur.fetchall() == [(2, 'script', 'policy:count-policy-20990101', ['1boy'], ['1girl']),
                                  (3, 'script', 'policy:count-policy-20990101', [], ['1girl'])]
        cur.execute("SELECT count(*) FROM post_tag_pin WHERE post_id IN (2,3)")
        assert cur.fetchone()[0] == 0  # a policy write is not a human answer
    subprocess.run(["psql", search_database, "-q", "-f", "rollback.sql"], cwd=tmp_path, check=True, capture_output=True)
    back = tags()
    assert back[2] == ['1girl', 'otoko_no_ko', 'solo'] and back[3] == ['1boy', '1girl', 'otoko_no_ko', 'solo']
