"""0263 (#294): machine holds and implications as tag_policy_event, enforced and expanded by post_tag's own trigger
functions on every path — a person's edit expands implications too, the tagger cannot write or retract a held tag, a
source's held tag still lands, a child carries its parent's origin (not its lock), and the closure is transitive."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_the_quality_holds_equal_the_code():
    import importlib.util
    spec = importlib.util.spec_from_file_location("m0263", ROOT / "api/alembic/versions/0263_tag_policy_event.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.insert(0, str(ROOT))
    from api.tagger_core.quality_hold import MACHINE_QUALITY_HOLDS
    assert set(mod.QUALITY_HOLDS) == set(MACHINE_QUALITY_HOLDS)


def test_policy_is_enforced_and_expanded_on_every_path():
    import sqlalchemy as sa

    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0262")
        eng = sa.create_engine(url.replace("+asyncpg", "+psycopg2"))

        def sql(q, actor=None, **p):
            with eng.begin() as c:
                c.execute(sa.text('SET LOCAL ROLE "kura"'))
                if actor:
                    c.execute(sa.text("SELECT set_config('kura.tag_actor', :a, true)"), {"a": actor})
                return c.execute(sa.text(q), p)

        def tags(post):
            return {r[0]: (r[1], r[2], r[3]) for r in sql(
                "SELECT n.name, pt.origin, pt.origin_ref, pt.locked FROM post_tag pt JOIN tag_name n ON n.tag_id = pt.tag_id "
                "AND n.ord = 0 WHERE pt.post_id = :p", p=post)}

        general = sql("SELECT id FROM tag_category WHERE name = 'general'").scalar()
        sql("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
               SELECT i,1,now(),'safe','image','c'||i,10,'ok','','image/png' FROM generate_series(1,6) i""")
        sql(f"INSERT INTO tag(id,category_id,creation_time,version) SELECT i,{general},now(),1 FROM generate_series(901,906) i")
        sql("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'parent',0),(902,'child',0),(903,'grandchild',0),"
            "(904,'held',0),(905,'held_child',0),(906,'other',0)")
        sql("INSERT INTO tag_implication (parent_id, child_id) VALUES (901, 902)")      # before the migration

        _alembic(url, "head")
        assert sql("SELECT count(*) FROM tag_policy_event WHERE kind = 'implies'").scalar() == \
            sql("SELECT count(*) FROM tag_implication").scalar()
        sql("INSERT INTO tag_policy_event (tag_id, kind, value, decided_by) VALUES "
            "(902, 'implies', '{\"child_tag_id\": 903}', 'test'),"
            "(904, 'machine_hold', '{\"reason\": \"quality_hold\"}', 'test'),"
            "(905, 'machine_hold', '{\"reason\": \"quarantine\"}', 'test'),"
            "(906, 'implies', '{\"child_tag_id\": 905}', 'test')")
        assert sql("SELECT count(*) FROM tag_policy_current WHERE tag_id IN (904, 905)").scalar() == 2

        # a person's edit expands the implication, transitively; the child carries the origin, not the lock
        sql("INSERT INTO post_tag (post_id, tag_id, locked) VALUES (1, 901, true)", actor="human")
        assert tags(1) == {"parent": ("human", None, True), "child": ("human", "implies:901", False),
                           "grandchild": ("human", "implies:902", False)}

        # the tagger: a held tag is not written, a held child of its parent is not written; the rest lands
        sql("INSERT INTO post_tag (post_id, tag_id, origin) VALUES (2, 904, 'tagger'), (2, 906, 'tagger'), (2, 901, 'tagger')")
        assert set(tags(2)) == {"other", "parent", "child", "grandchild"}
        assert tags(2)["child"] == ("tagger", "implies:901", False)

        # a source's held tag lands (the hold is about the tagger), and so does a person's
        sql("INSERT INTO post_tag (post_id, tag_id, origin) VALUES (3, 904, 'source_author'), (3, 906, 'source_author')")
        assert set(tags(3)) == {"held", "other", "held_child"}
        sql("INSERT INTO post_tag (post_id, tag_id) VALUES (4, 904)", actor="human")
        assert set(tags(4)) == {"held"}

        # the machine cannot retract a held tag; a person can; a post's deletion still cascades
        sql("DELETE FROM post_tag WHERE post_id = 3 AND tag_id = 904")
        assert "held" in tags(3)
        sql("DELETE FROM post_tag WHERE post_id = 3 AND tag_id = 904", actor="human")
        assert "held" not in tags(3)
        sql("DELETE FROM post WHERE id = 4")
        assert tags(4) == {}

        # releasing a hold and removing an implication are events too
        sql("INSERT INTO tag_policy_event (tag_id, kind, value, decided_by) VALUES "
            "(904, 'machine_hold_release', '{}', 'test'), (902, 'implies_removed', '{\"child_tag_id\": 903}', 'test')")
        assert sql("SELECT count(*) FROM tag_policy_current WHERE tag_id = 904").scalar() == 0
        sql("INSERT INTO post_tag (post_id, tag_id, origin) VALUES (5, 904, 'tagger'), (5, 902, 'tagger')")
        assert set(tags(5)) == {"held", "child"}                                         # no grandchild any more
        eng.dispose()
