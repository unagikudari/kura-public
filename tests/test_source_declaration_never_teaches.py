"""#584 (the lead 12-07): a tag a source site declared (post_tag.origin 'source_declaration') is not a tagger label —
not a positive, not a negative by its presence, not part of the production frame."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from api.tagger_core import gt_sync
from api.tagger_core.tag_origin import DECLARED, teaches

ROOT = Path(__file__).resolve().parents[1]


def test_the_predicate():
    assert teaches("pt") == "pt.origin IS DISTINCT FROM 'source_declaration'" and DECLARED == "source_declaration"


class _Rows:
    def __init__(self, rows=None, scalar=None):
        self.rows, self.value = rows or [], scalar

    def scalar_one_or_none(self):
        return self.value

    def all(self):
        return self.rows


class _Db:
    def __init__(self, rows):
        self.rows, self.written, self.sql = rows, [], []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql.append(sql)
        if "SELECT verify_status FROM pool" in sql:
            return _Rows(scalar="verified")
        if "SELECT tag_id FROM tag_name" in sql:
            return _Rows(scalar=7)
        if "FROM pool_post" in sql:
            return _Rows(self.rows)
        if "tagger_governed_upsert_gt_label" in sql:
            self.written.append((params["post_id"], params["verdict"]))
        return _Rows()


def test_a_declaration_only_post_gets_no_verdict():
    rows = [SimpleNamespace(post_id=1, has_tag=True, declared_only=False),     # a person's or the tagger's row
            SimpleNamespace(post_id=2, has_tag=False, declared_only=True),     # only the source said so
            SimpleNamespace(post_id=3, has_tag=False, declared_only=False)]    # no row at all
    db = _Db(rows)
    assert asyncio.run(gt_sync._sync_implicit_review(db, "ai-generated", 5)) == (1, 1)
    assert db.written == [(1, "positive"), (3, "negative")]
    assert any(teaches("pt") in s for s in db.sql)


def test_the_production_frame_leaves_out_declarations():
    src = (ROOT / "tagger/dedicated_protocol.py").read_text()
    assert 'teaches("pt") + " AND " + not_excluded("pt.post_id")' in src
