"""0280: every description carries its writer and source; reports and audits take it out of the review."""
from __future__ import annotations

import os
import subprocess
import sys
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def test_descriptions_carry_their_writer_and_a_report_takes_one_out():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "0277")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute("INSERT INTO tag_category (name, color, \"default\", \"order\", version) VALUES ('character', 'x', false, 9, 1) "
                    "ON CONFLICT DO NOTHING RETURNING id")
        cur.execute("SELECT id FROM tag_category WHERE name = 'character'")
        character = cur.fetchone()[0]
        cur.execute(f"INSERT INTO tag(id,category_id,creation_time,version,description) VALUES "
                    f"(901,{general},now(),1,'old text'), (902,{character},now(),1,NULL)")
        cur.execute("INSERT INTO tag_name(tag_id,name,ord) VALUES (901,'old_tag',0),(902,'someone',0)")
        _alembic(url, "head")

        cur.execute("SELECT tag_id, writer, verification FROM tag_description_event ORDER BY id")
        assert cur.fetchall() == [(901, "legacy", "unverified")]               # the old text: source unknown

        cur.execute("SELECT tag_description_write(902, '紫の髪と緑の目の人物。（出典: Danbooru docs someone）', "
                    "'test-model', 'verified', 'https://example/docs', 'v1', %s)", ("a" * 64,))
        cur.execute("SELECT description, version FROM tag WHERE id = 902")
        assert cur.fetchone() == ("紫の髪と緑の目の人物。（出典: Danbooru docs someone）", 2)
        cur.execute("SELECT verification, flagged FROM tag_description_current WHERE tag_id = 902")
        assert cur.fetchone() == ("verified", False)

        cur.execute("INSERT INTO tag_description_event (tag_id, kind, writer) VALUES (902, 'reported_wrong', 'owner')")
        cur.execute("SELECT flagged FROM tag_description_current WHERE tag_id = 902")
        assert cur.fetchone() == (True,)
        with pytest.raises(psycopg2.Error):
            cur.execute("DELETE FROM tag_description_event WHERE tag_id = 902")      # append-only
        c.close()
