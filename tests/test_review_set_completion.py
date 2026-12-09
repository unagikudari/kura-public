"""tagger_review_set_completion (0251, #255): a set gets its completion time when the answer for its last member arrives,
and not before."""
from __future__ import annotations

import importlib

migration = importlib.import_module("api.alembic.versions.0251_review_set_completion")


def test_the_trigger_sits_on_kuras_event_table_after_the_answer_index():
    sql = "\n".join(migration.UPGRADE)
    assert "AFTER INSERT ON public.tagger_human_review_event" in sql and "FOR EACH STATEMENT" in sql
    # a statement trigger fires after every row trigger of the statement — tagger_review_answer_index (row) runs first
    assert "tagger_review_member_answer" not in sql.split("CREATE TRIGGER")[1].split("EXECUTE")[0]


def test_completion_needs_every_member():
    sql = migration.UPGRADE[2]
    assert "a.answered >= m.members" in sql and "ON CONFLICT (queue_sha256) DO NOTHING" in sql
