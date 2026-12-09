"""0284 (#448): a found error is a candidate the review asks about, never a label — the table, the review need, the sample."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from full_schema import ROOT, cluster, load  # noqa: E402

spec = importlib.util.spec_from_file_location("tfe", Path(ROOT) / "scripts/tagger_found_errors.py")
F = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F)


def _alembic(url, target):
    run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target], cwd=ROOT,
                         env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                         capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]


def _post(cur, pid):
    cur.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,"mime-type")
                   VALUES (%s,1,now(),'safe','image',%s,10,'ok','','image/png')""", (pid, f"c{pid}"))


def test_a_colour_the_tagger_wrote_against_the_other_rows_becomes_a_negative_need_and_nothing_else():
    import psycopg2
    with cluster() as (home, port):
        url = load(home, port)
        _alembic(url, "head")
        c = psycopg2.connect(f"host={home} port={port} user=postgres dbname={urlsplit(url).path.lstrip('/')}")
        c.autocommit = True
        cur = c.cursor()
        cur.execute("SELECT id FROM tag_category WHERE name = 'general'")
        general = cur.fetchone()[0]
        cur.execute("INSERT INTO tag_category (name, color, \"default\", \"order\", version) VALUES ('character', 'x', false, 9, 1) "
                    "ON CONFLICT DO NOTHING")
        cur.execute("SELECT id FROM tag_category WHERE name = 'character'")
        character = cur.fetchone()[0]
        cur.execute(f"""INSERT INTO tag(id,category_id,creation_time,version,post_count) VALUES
                        (701,{character},now(),1,60), (702,{character},now(),1,60),
                        (801,{general},now(),1,0), (802,{general},now(),1,0)""")
        cur.execute("""INSERT INTO tag_name(tag_id,name,ord) VALUES (701,'goldie',0),(702,'other_one',0),
                       (801,'blonde_hair',0),(802,'blue_hair',0)""")
        # goldie: 60 posts tagged by people/imports, all blonde by the other rows; the tagger wrote blue_hair on 40
        for pid in range(1, 61):
            _post(cur, pid)
            cur.execute("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (%s,701,'unknown'),(%s,801,'unknown')", (pid, pid))
            if pid <= 40:
                cur.execute("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (%s,802,'tagger')", (pid,))
        # other_one: blue by the other rows too — not a finding
        for pid in range(101, 131):
            _post(cur, pid)
            cur.execute("INSERT INTO post_tag(post_id,tag_id,origin) VALUES (%s,702,'unknown'),(%s,802,'unknown')", (pid, pid))

        found = F.colour_findings(cur)
        assert [(f["evidence"]["character"], f["evidence"]["tag"], f["suspect_rows"]) for f in found] == \
            [("goldie", "blue_hair", 40)]

        cur.execute("""INSERT INTO tagger_found_error (run_id, kind, tag_id, context_tag_id, suspect_rows, evidence, found_by)
                       VALUES ('r1', 'colour_disagreement', 802, 701, 40, '{}', 'test')""")
        cur.execute("SELECT need, source_reason, gt_neg, deficit > 0 FROM tagger_review_need WHERE tag_id = 802")
        assert cur.fetchone() == ("negative", "found_error:colour_disagreement", 0, True)
        # the review asks about the posts that found it, at most 2 of one character (sets stay spread by type)
        import re
        from api.tagger_core import review_refill as R
        sql = re.sub(r"(?<!:):(\w+)", r"%(\1)s", R.FOUND_SAMPLE.replace("%", "%%"))
        sql = sql.replace("CAST(%(finding_ids)s AS bigint[])", "%(finding_ids)s::bigint[]")
        cur.execute("SELECT array_agg(id) FROM tagger_found_error")
        ids = cur.fetchone()[0]
        cur.execute(sql, {"tag_id": 802, "tag": "blue_hair", "seed": "t", "finding_ids": ids, "limit": 24})
        picked = [r[0] for r in cur.fetchall()]
        assert len(picked) == R.FOUND_PER_CONTEXT and all(1 <= p <= 40 for p in picked)
        cur.execute("SELECT count(*) FROM post_tag WHERE tag_id = 802 AND origin = 'tagger'")
        assert cur.fetchone() == (40,)                                     # nothing is removed: a candidate only
        with pytest.raises(psycopg2.Error):
            cur.execute("UPDATE tagger_found_error SET suspect_rows = 0")   # append-only
        with pytest.raises(psycopg2.Error):
            cur.execute("DELETE FROM tagger_found_error")

        # a newer run of the same check replaces what the view reads
        cur.execute("""INSERT INTO tagger_found_error (run_id, kind, tag_id, context_tag_id, suspect_rows, evidence, found_by)
                       VALUES ('r2', 'colour_disagreement', 801, 702, 30, '{}', 'test')""")
        cur.execute("SELECT tag_id FROM tagger_review_need WHERE left(source_reason, 12) = 'found_error:' ORDER BY 1")
        assert cur.fetchall() == [(801,)]
        c.close()
