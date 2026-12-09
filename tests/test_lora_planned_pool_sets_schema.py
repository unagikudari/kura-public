"""0226 (kuralead 2026-12-02): a planned LoRA version, a teacher set chosen by hand in pools (no recipe), the person's
choice per member and caption bodies — on a disposable PG18 with the baseline, 0222 and 0226 applied."""
import importlib.util
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from tests import full_schema

ROOT = full_schema.ROOT


def _module(revision):
    path = next((ROOT / "api/alembic/versions").glob(f"{revision}_*.py"))
    spec = importlib.util.spec_from_file_location(f"m{revision}", path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def _psql(url):
    u = urlsplit(url); q = parse_qs(u.query)
    return [str(full_schema.BIN / "psql"), "-h", q["host"][0], "-p", q["port"][0], "-U", "postgres", "-d", u.path.lstrip("/"),
            "-q", "-v", "ON_ERROR_STOP=1", "-At"]


def _run(url, *sql):
    cmd = _psql(url) + ["-1"]
    for s in sql:
        cmd += ["-c", s]
    return subprocess.run(cmd, capture_output=True, text=True)


@pytest.fixture(scope="module")
def db():
    with full_schema.cluster() as (home, port):
        url = full_schema.load(home, port)
        r = _run(url, *_module("0222").STATEMENTS)
        assert r.returncode == 0, r.stderr
        r = _run(url, *_module("0226").UPGRADE)
        assert r.returncode == 0, r.stderr
        r = _run(url,
                 "INSERT INTO lora_policy (version, rules, file_sha256, git_commit, decided_by, rationale) VALUES (1, '{}', 'f', 'c', 'owner', 'test')",
                 "INSERT INTO lora_asset (name, status, origin, kind, base_model) VALUES ('x-anima-v1', 'planned', 'trained', 'concept', 'anima')")
        assert r.returncode == 0, r.stderr
        yield url


def test_replica_ddl_is_the_asset_constraint():
    m = _module("0226")
    assert "ck_lora_asset_status" in m.REPLICA_DDL and "'planned'" in m.REPLICA_DDL
    assert m.UPGRADE[:2] == tuple(s.rstrip(";") for s in m.REPLICA_DDL.split(";\n"))


def test_planned_asset_and_a_pool_set_without_recipe(db):
    sha = "a" * 64
    r = _run(db,
             "INSERT INTO lora_teacher_set (recipe_id, asset_id, source_pool_id, teacher_ids_sha256, policy_version, sha256, counts, built_by) "
             f"SELECT NULL, id, 12001, '{sha}', 1, 's1', '{{}}', 'primary-cc-2' FROM lora_asset WHERE name = 'x-anima-v1'",
             "INSERT INTO lora_teacher_member (set_id, post_id, included, reasons, age_basis, state) "
             "SELECT id, 1, true, '{}', 'no_youth_tags', 'adopted' FROM lora_teacher_set WHERE sha256 = 's1'",
             "INSERT INTO lora_teacher_member (set_id, post_id, included, reasons, state) "
             "SELECT id, 2, false, '{rejected:pose}', 'rejected' FROM lora_teacher_set WHERE sha256 = 's1'",
             "INSERT INTO lora_teacher_member (set_id, post_id, included, reasons, state) "
             "SELECT id, 3, false, '{undecided}', 'seen' FROM lora_teacher_set WHERE sha256 = 's1'",
             f"INSERT INTO lora_caption (sha256, body) VALUES ('{'b' * 64}', '1girl, solo')",
             "SELECT count(*) FROM lora_teacher_member")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("3")


@pytest.mark.parametrize("sql,why", [
    ("INSERT INTO lora_asset (name, status, origin, kind, base_model) VALUES ('y', 'drafted', 'trained', 'concept', 'anima')", "ck_lora_asset_status"),
    ("INSERT INTO lora_teacher_set (recipe_id, policy_version, sha256, counts, built_by) VALUES (NULL, 1, 's2', '{}', 'x')", "lora_teacher_set_origin"),
    ("INSERT INTO lora_teacher_set (recipe_id, asset_id, source_pool_id, teacher_ids_sha256, policy_version, sha256, counts, built_by) "
     "SELECT NULL, id, 1, 'short', 1, 's3', '{}', 'x' FROM lora_asset LIMIT 1", "teacher_ids_sha256"),
    ("INSERT INTO lora_teacher_member (set_id, post_id, included, reasons, age_basis, state) "
     "SELECT id, 9, true, '{}', 'a', 'seen' FROM lora_teacher_set WHERE sha256 = 's1'", "lora_teacher_member_state"),
    ("INSERT INTO lora_teacher_member (set_id, post_id, included, reasons, state) "
     "SELECT id, 9, false, '{x}', 'maybe' FROM lora_teacher_set WHERE sha256 = 's1'", "lora_teacher_member_state_check"),
    ("INSERT INTO lora_caption (sha256, body) VALUES ('nothex', 'x')", "lora_caption_sha256_check"),
])
def test_refused(db, sql, why):
    r = _run(db, sql)
    assert r.returncode != 0 and why in r.stderr, r.stderr


def test_one_frozen_hand_set_per_asset(db):
    r = _run(db, "UPDATE lora_teacher_set SET frozen_at = now() WHERE sha256 = 's1'",
             "INSERT INTO lora_teacher_set (recipe_id, asset_id, source_pool_id, teacher_ids_sha256, policy_version, sha256, counts, built_by, frozen_at) "
             f"SELECT NULL, asset_id, 12001, '{'c' * 64}', 1, 's4', '{{}}', 'x', now() FROM lora_teacher_set WHERE sha256 = 's1'")
    assert r.returncode != 0 and "lora_teacher_set_frozen_asset" in r.stderr, r.stderr
