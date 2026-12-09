"""0292 + scripts/character_candidate_move.py (#238 stage 2, #515): moving the tagger's characters to candidates is
reversible — undo restores the rows exactly — and the undo never overwrites a person's later decision."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402

spec = importlib.util.spec_from_file_location("ccm", Path(ROOT) / "scripts/character_candidate_move.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _rows(cur):
    cur.execute("SELECT post_id, tag_id, origin, origin_ref, origin_unit, locked FROM post_tag ORDER BY 1, 2")
    return cur.fetchall()


def test_move_then_undo_gives_back_the_rows_and_a_person_s_decision_stays():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        conn = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("INSERT INTO tag_category (name, color, \"default\", \"order\", version) "
                    "VALUES ('character', 'x', false, 9, 1) ON CONFLICT DO NOTHING")
        cur.execute("SELECT id FROM tag_category WHERE name = 'character'")
        character = cur.fetchone()[0]
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute(f"""INSERT INTO tag(id,category_id,creation_time,version) VALUES
                        (11,{character},now(),1),(12,{character},now(),1),(13,{general},now(),1),(14,{character},now(),1)""")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (11,'chara_a',0),(12,'chara_b',0),(13,'series',0),(14,'chara_c',0)")
        for pid in (1, 2, 3):
            cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                           VALUES (%s,1,now(),'safe','image',%s,10,'ok','','image/png')""", (pid, f"c{pid}"))
        # the tagger's characters; chara_a implies series only on post 1; post 2's chara_b a person pinned present;
        # post 3's chara_c came from an import (not the tagger's): it stays
        cur.execute("""INSERT INTO post_tag (post_id, tag_id, origin, origin_ref, origin_unit, locked) VALUES
                       (1, 11, 'tagger', 'release:15', NULL, false), (1, 13, 'tagger', 'implies:11', NULL, false),
                       (2, 11, 'tagger', 'release:15', NULL, false), (2, 12, 'tagger', 'release:15', NULL, false),
                       (3, 14, 'unknown', NULL, NULL, false)""")
        cur.execute("INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) VALUES (2, 12, 'present', 'person')")
        cur.execute("INSERT INTO character_candidate (post_id, tag_id, score, release_id) VALUES (1, 11, 0.9, 15)")
        before = _rows(cur)

        out = M.move_batch(conn, 2000, "b1")
        assert out["rows"] == 3 and out["candidates_added"] == 1           # 1/11 + its implied 1/13, 2/11 (added)
        assert _rows(cur) == [(2, 12, "tagger", "release:15", None, False), (3, 14, "unknown", None, None, False)]
        cur.execute("SELECT post_id, tag_id FROM character_candidate ORDER BY 1, 2")
        assert cur.fetchall() == [(1, 11), (2, 11)]
        cur.execute("SELECT tag_id, n FROM character_candidate_count ORDER BY 1")
        assert cur.fetchall() == [(11, 2)]                                  # counted as the candidates were written
        assert M.move_batch(conn, 2000, "b2")["posts"] == 0                # nothing else may move

        assert M.undo(conn, "all", "u1") == {"restored": 3, "kept_by_person": 0}
        assert _rows(cur) == before                                         # exactly as they were
        cur.execute("SELECT post_id, tag_id FROM character_candidate ORDER BY 1, 2")
        assert cur.fetchall() == [(1, 11)]                                  # the candidate the move added is gone
        cur.execute("SELECT tag_id, n FROM character_candidate_count ORDER BY 1")
        assert cur.fetchall() == [(11, 1)]

        # moved again, then a person says post 1 does not show chara_a: the undo leaves it as the person did
        M.move_batch(conn, 2000, "b3")
        cur.execute("INSERT INTO post_tag_pin (post_id, tag_id, state, pinned_by) VALUES (1, 11, 'absent', 'person')")
        assert M.undo(conn, "b3", "u2") == {"restored": 2, "kept_by_person": 1}
        cur.execute("SELECT 1 FROM post_tag WHERE post_id = 1 AND tag_id = 11")
        assert cur.fetchone() is None
        cur.execute("SELECT outcome, count(*) FROM character_candidate_move_undo GROUP BY 1 ORDER BY 1")
        assert cur.fetchall() == [("kept_by_person", 1), ("restored", 5)]
        import pytest
        with pytest.raises(psycopg2.Error):
            cur.execute("DELETE FROM character_candidate_move")             # the record is append-only
        conn.close()
