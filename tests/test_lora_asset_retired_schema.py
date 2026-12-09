"""0237 (kuralead 2026-12-05, #196): 'taken out of use' is one fact on the LoRA asset row — on a disposable PG18 with the
baseline, 0191, 0222, 0226 and 0237 applied."""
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
        r = _run(url, _module("0191").REPLICA_DDL.rstrip(";")); assert r.returncode == 0, r.stderr
        for rev, attr in (("0222", "STATEMENTS"), ("0226", "UPGRADE")):
            r = _run(url, *getattr(_module(rev), attr)); assert r.returncode == 0, r.stderr
        # rows retired before 0237: an owner ruling mirrored into import_metadata, an absorbed import, one with no record
        r = _run(url,
                 "INSERT INTO lora_asset (name, status, origin, import_metadata) VALUES "
                 "('import:a', 'retired', 'imported', '{\"removed\": {\"reason\": \"owner 判断 12-05: 繋がない\", \"source\": \"unneeded\", \"since\": \"2026-12-05T08:00:00+00:00\"}}'), "
                 "('import:b', 'retired', 'imported', '{}'), ('import:c', 'retired', 'imported', '{}'), "
                 "('own-v1', 'available', 'trained', '{}')",
                 "UPDATE lora_asset SET notes = 'absorbed into trained asset 9' WHERE name = 'import:b'")
        assert r.returncode == 0, r.stderr
        r = _run(url, *_module("0237").UPGRADE); assert r.returncode == 0, r.stderr
        yield url


def test_replica_takes_the_columns_first():
    m = _module("0237")
    assert m.UPGRADE[:4] == tuple(s.rstrip(";") for s in m.REPLICA_DDL.split(";\n"))
    assert "CHECK" not in m.REPLICA_DDL and "TRIGGER" not in m.REPLICA_DDL


def test_backfill_from_records_never_a_guess(db):
    r = _run(db, "SELECT name, retired_source, retired_by, retired_reason, retired_at::date FROM lora_asset ORDER BY name")
    rows = {l.split("|")[0]: l.split("|")[1:] for l in r.stdout.split("\n") if l}
    assert rows["import:a"][:2] == ["unneeded", "owner (kura-comfy lora_status.json unneeded)"] and rows["import:a"][3] == "2026-12-05"
    assert rows["import:b"][:2] == ["absorbed", "kura-lora queue (the trained asset took this import's digest)"]
    assert rows["import:c"][:2] == ["unknown", "unknown"] and rows["import:c"][2].startswith("unknown: no record")
    assert rows["own-v1"] == ["", "", "", ""]


def test_only_the_function_retires(db):
    r = _run(db, "UPDATE lora_asset SET status = 'retired' WHERE name = 'own-v1'")
    assert r.returncode != 0 and "lora_asset_retire" in r.stderr
    r = _run(db, "INSERT INTO lora_asset (name, status, origin, retired_at, retired_by, retired_reason, retired_source) "
                 "VALUES ('import:d', 'retired', 'imported', now(), 'x', 'y', 'removed')")
    assert r.returncode != 0 and "lora_asset_retire" in r.stderr
    r = _run(db, "SELECT lora_asset_retire(id, 'owner (kuralead 12-05)', 'test', 'unneeded') FROM lora_asset WHERE name = 'own-v1'",
             "SELECT status, retired_by, retired_source FROM lora_asset WHERE name = 'own-v1'")
    assert r.returncode == 0, r.stderr and r.stdout.strip().endswith("retired|owner (kuralead 12-05)|unneeded")


def test_a_retired_row_has_its_why_and_restore_clears_it(db):
    r = _run(db, "UPDATE lora_asset SET retired_reason = NULL WHERE name = 'import:a'")
    assert r.returncode != 0 and "lora_asset_retired_has_why" in r.stderr
    r = _run(db, "UPDATE lora_asset SET status = 'available' WHERE name = 'import:c'")
    assert r.returncode != 0 and "lora_asset_retired_has_why" in r.stderr
    r = _run(db, "UPDATE lora_asset SET status = 'available', retired_at = NULL, retired_by = NULL, retired_reason = NULL, "
                 "retired_source = NULL WHERE name = 'import:c'")
    assert r.returncode == 0, r.stderr
    r = _run(db, "UPDATE lora_asset SET retired_source = 'guess' WHERE name = 'import:a'")
    assert r.returncode != 0 and "lora_asset_retired_source" in r.stderr
