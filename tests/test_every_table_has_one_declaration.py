"""Every table has exactly one place that declares it (kuralead 2026-12-04, szurubooru retirement inventory).

Tables a migration creates are declared by that migration (op.create_table, CREATE TABLE in the migration or in a SQL file
a migration loads, e.g. api/read_models/*.sql). The baseline (api/alembic/baseline/0186.sql) is a pg_dump at 0186, so it
also holds copies of the tables migrations up to 0186 created; those copies are a snapshot, not a declaration. The tables
that only the baseline has — szurubooru's schema kura grew from and a few tables made by hand before kura's migrations —
are declared by the baseline itself, on purpose: a later migration re-declaring them would be a second copy that drifts,
and could not stand without the baseline anyway (0187+ already ALTER them). See docs/notes/szurubooru-retirement-inventory.md.

The list below is frozen: it can only shrink. A table the owner's DROP script removes leaves the baseline in the same
change (so a fresh install does not bring it back) and leaves this list; a new table comes from a migration."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASELINE = REPO / "api" / "alembic" / "baseline" / "0186.sql"

BASELINE_DECLARED = {
    # szurubooru's schema, live
    "post", "post_tag", "post_favorite", "tag", "tag_name", "tag_category", "tag_implication",
    "pool", "pool_name", "pool_post", "pool_category", "user", "user_token",
    # made by hand before kura's migrations, live
    "censor_pair", "censor_pair_search", "censor_pair_search_scope", "grab_source", "grab_source_torrent",
    "grab_worker_progress",
    # alembic's own ledger
    "kura_alembic_version",
    # szurubooru's alembic_version, comment, comment_score, post_feature, post_note, post_score, tag_suggestion and
    # 0061's lora_model_base left with 0230 (dropped, and out of the baseline in the same commit)
}


def _baseline_tables() -> set[str]:
    return {m[1] for m in re.findall(r'^CREATE TABLE public\.("?)(\w+)\1 ', BASELINE.read_text(), re.M)}


def _migration_tables() -> set[str]:
    src = "".join(p.read_text() for p in (REPO / "api" / "alembic" / "versions").glob("*.py"))
    src += "".join(p.read_text() for p in (REPO / "api").rglob("*.sql") if "baseline" not in p.parts)
    found = set(re.findall(r"op\.create_table\(\s*['\"](\w+)", src))
    found |= {m[1] for m in re.findall(r'CREATE (?:UNLOGGED )?TABLE (?:IF NOT EXISTS )?(?:public\.)?("?)(\w+)\1', src, re.I)}
    return found


def test_the_tables_only_the_baseline_declares_are_the_known_ones():
    only = _baseline_tables() - _migration_tables()
    assert only == BASELINE_DECLARED, (
        f"newly baseline-only: {sorted(only - BASELINE_DECLARED)} (a migration that declared it was lost?); "
        f"no longer baseline-only: {sorted(BASELINE_DECLARED - only)} (a migration re-declares it — a second copy — or "
        f"it was dropped: then take it out of this list and the baseline together)")


def test_the_listed_tables_are_still_in_the_baseline():
    assert BASELINE_DECLARED <= _baseline_tables()
