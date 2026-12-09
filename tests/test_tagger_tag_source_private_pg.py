"""tagger_tag_source on a private PostgreSQL 18: ruling 3 is re-checked by the governed fn.

Minimal schema (tag, executors, config, tag binding), the migration's owner statements run as
kura_reconciler exactly as api/alembic/owner.as_owner issues them, and every write is made from
a `kura` session like the release builder's.
"""
import copy
import importlib.util
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

BIN = Path('/usr/lib/postgresql/18/bin')
# The number is given at merge (main's next), so the file is found by name.
MIG_PATH, = (Path(__file__).resolve().parents[1] / 'api/alembic/versions').glob('[0-9][0-9][0-9][0-9]_tagger_tag_source.py')
EVA = '74f05b0aad869d9f91fbc597bc8d157d98abdead573d5c23509a195dbb8a7ef5'
SWIN = '99ff36988557fa0dce71cee71da424d3b5591cad9174070a396d3f636affd9c5'
VERDICT = '646c670821b0' + '0' * 52


def _migration():
    spec = importlib.util.spec_from_file_location('m_tagger_tag_source', MIG_PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


M = _migration()

FIXTURE = """
CREATE ROLE kura; CREATE ROLE kura_reconciler; CREATE ROLE replicator;
CREATE TABLE tag(id serial PRIMARY KEY, name text UNIQUE NOT NULL);
INSERT INTO tag(name) VALUES ('dark_areolae'),('phimosis'),('erection'),('history_probe');
CREATE TABLE tagger_allowed_executor(scope text, db_role text);
INSERT INTO tagger_allowed_executor VALUES ('release-build','kura');
CREATE TABLE tagger_config(key text PRIMARY KEY, value numeric NOT NULL);
INSERT INTO tagger_config VALUES ('min_precision', 0.85);
CREATE FUNCTION tagger_bind_tag() RETURNS trigger LANGUAGE plpgsql
  SET search_path TO 'pg_catalog','public' AS $$
BEGIN
  IF NEW.tag_id IS NULL THEN SELECT id INTO NEW.tag_id FROM public.tag WHERE name = NEW.tag; END IF;
  IF NEW.tag_id IS NULL THEN RAISE EXCEPTION 'tagger_bind_tag: unknown tag %', NEW.tag; END IF;
  SELECT name INTO NEW.tag FROM public.tag WHERE id = NEW.tag_id;
  RETURN NEW;
END $$;
GRANT CREATE, USAGE ON SCHEMA public TO kura_reconciler, kura;
GRANT SELECT, REFERENCES ON tag TO kura_reconciler;
GRANT SELECT ON tagger_allowed_executor, tagger_config TO kura_reconciler;
"""


def _cluster(port):
    root = Path(tempfile.mkdtemp(prefix='kura-tts-pg-'))
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(root), 'LANG': 'C.UTF-8'}

    def run(name, *args, input=None, check=True):
        return subprocess.run([str(BIN / name), *args], input=input, text=True, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check, timeout=30)

    run('initdb', '-D', str(root / 'db'), '-A', 'trust', '--no-locale', '-U', 'fixture')
    run('pg_ctl', '-D', str(root / 'db'), '-l', str(root / 'postgres.log'), '-o',
        f"-k {root} -p {port} -c listen_addresses='' -c unix_socket_permissions=0700", '-w', 'start')

    def sql(text, db='postgres', check=True):
        out = run('psql', '-X', '-q', '-A', '-t', '-v', 'ON_ERROR_STOP=1', '-h', str(root), '-p', str(port),
                  '-U', 'fixture', '-d', db, input=text, check=False)
        if check and out.returncode:
            raise AssertionError(out.stderr)
        return out if not check else out.stdout

    def stop():
        run('pg_ctl', '-D', str(root / 'db'), '-m', 'immediate', '-w', 'stop')
        shutil.rmtree(root)
    return sql, stop


@pytest.fixture(scope='module')
def db():
    if not (BIN / 'initdb').is_file():
        pytest.skip('private PostgreSQL 18 binaries unavailable')
    sql, stop = _cluster(59447)
    try:
        sql(FIXTURE)
        sql('BEGIN;' + ''.join(f'SET SESSION AUTHORIZATION "kura_reconciler";{s};SET SESSION AUTHORIZATION "kura";'
                               for s in M.owner_statements()) + 'COMMIT;')
        yield sql
    finally:
        stop()


def _row(**over):
    row = {"tag": "dark_areolae", "answered": 46, "complete": True, "decidable": True,
           "models": [SWIN, EVA], "incumbent_silent": False, "significant_regression": False,
           "candidate_below_precision_floor": False,
           "candidate": {"precision": 0.92, "recall": 0.99, "f1": 0.95},
           "incumbent": {"precision": 0.62, "recall": 0.03, "f1": 0.06},
           "difference": {"precision": 0.30, "recall": 0.96, "f1": 0.89}}
    for k, v in over.items():
        row[k] = v
    return row


def _evidence(row=None, threshold=0.35):
    return {"verdict_sha256": VERDICT, "frames_sha256": 'f' * 64,
            "candidate_threshold": threshold, "result": row or _row()}


def _q(text):
    return "'" + text.replace("'", "''") + "'"


def record(db, tag='dark_areolae', source='wd-eva02-large-tagger-v3', model=EVA, threshold=0.35,
           evidence=None, actor='human', supersedes=None, check=True):
    ev = 'NULL' if evidence is False else _q(json.dumps(evidence or _evidence())) + '::jsonb'
    call = (f"SELECT tagger_governed_record_tag_source({_q(tag)}, {_q(source)}, "
            f"{'NULL' if model is None else _q(model)}, {'NULL' if threshold is None else threshold}, "
            f"{ev}, 'r', 'kura-cc-tagger', {_q(actor)}, {'NULL' if supersedes is None else supersedes});")
    return db('BEGIN; SET SESSION AUTHORIZATION kura;' + call + 'COMMIT;', check=check)


def current(db, tag):
    return db(f"SET SESSION AUTHORIZATION kura; SELECT seq||'|'||source||'|'||coalesce(threshold::text,'-') "
              f"FROM tagger_tag_source_current WHERE tag={_q(tag)};").strip()


def refused(db, needle, **kw):
    out = record(db, check=False, **kw)
    assert out.returncode != 0 and needle in out.stderr, out.stderr
    return out.stderr


def test_a_passing_row_routes_the_tag_and_names_its_predecessor(db):
    seq = int(record(db).strip())
    assert current(db, 'dark_areolae') == f'{seq}|wd-eva02-large-tagger-v3|0.35'
    refused(db, 'current row is seq', supersedes=None)  # a second write must name the first
    back = int(record(db, source='incumbent', model=None, threshold=None, evidence=False,
                      supersedes=seq).strip())
    assert current(db, 'dark_areolae') == f'{back}|incumbent|-'
    refused(db, 'already follows the incumbent', source='incumbent', model=None, threshold=None,
            evidence=False, supersedes=back)


@pytest.mark.parametrize('over,needle', [
    ({"significant_regression": True}, 'regresses significantly'),
    ({"difference": {"precision": 0, "recall": 0, "f1": 0}}, 'does not improve'),
    ({"difference": {"precision": 0, "recall": 0, "f1": -0.1}}, 'does not improve'),
    ({"complete": False}, 'not completely answered'),
    ({"decidable": False}, 'not completely answered'),
    ({"tag": "erection"}, 'evidence is for erection'),
    ({"models": [SWIN, SWIN]}, 'evidence compares model'),
    ({"significant_regression": None}, 'regresses significantly'),
])
def test_ruling_three_is_rechecked_on_the_verdict_row(db, over, needle):
    refused(db, needle, tag='erection' if over.get('tag') != 'erection' else 'phimosis',
            evidence=_evidence(_row(**{**over, **({} if 'tag' in over else {"tag": "erection"})})))


def test_the_threshold_is_the_one_the_evidence_was_measured_at(db):
    refused(db, 'threshold', tag='erection', threshold=0.5, evidence=_evidence(_row(tag='erection')))
    refused(db, 'evidence must carry', tag='erection', evidence={"verdict_sha256": VERDICT})


def test_a_silent_incumbent_needs_the_governed_precision_floor(db):
    low = _row(tag='phimosis', incumbent_silent=True,
               candidate={"precision": 0.27, "recall": 1.0, "f1": 0.42})
    refused(db, 'below the governed floor', tag='phimosis', evidence=_evidence(low))
    ok = copy.deepcopy(low)
    ok['candidate']['precision'] = 0.9
    record(db, tag='phimosis', evidence=_evidence(ok))


def test_automation_cannot_supersede_a_human_row(db):
    seq = int(record(db, tag='erection', evidence=_evidence(_row(tag='erection'))).strip())
    refused(db, 'automation may not supersede', tag='erection', source='incumbent', model=None,
            threshold=None, evidence=False, actor='automation', supersedes=seq)


@pytest.mark.parametrize('stmt', [
    "INSERT INTO tagger_tag_source(tag, source, reason, decided_by, actor_type) VALUES ('erection','incumbent','r','x','human')",
    "UPDATE tagger_tag_source SET threshold = 0.1",
    "DELETE FROM tagger_tag_source",
    "TRUNCATE tagger_tag_source",
])
def test_kura_reads_but_never_writes(db, stmt):
    out = db(f'SET SESSION AUTHORIZATION kura; {stmt};', check=False)
    assert out.returncode != 0 and 'permission denied' in out.stderr, out.stderr


@pytest.mark.parametrize('stmt', ["UPDATE tagger_tag_source SET threshold = 0.1",
                                  "DELETE FROM tagger_tag_source", "TRUNCATE tagger_tag_source"])
def test_even_the_owner_cannot_rewrite_history(db, stmt):
    # UPDATE/DELETE on an empty table touch no row and fire no row trigger: the history needs a row of its own, not
    # one an earlier test of this module happened to leave (red when run alone or on another worker, 12-06)
    if not db("SET SESSION AUTHORIZATION kura; SELECT 1 FROM tagger_tag_source_current WHERE tag = 'history_probe';").strip():
        record(db, tag='history_probe', evidence=_evidence(_row(tag='history_probe')))
    out = db(f'SET SESSION AUTHORIZATION kura_reconciler; {stmt};', check=False)
    assert out.returncode != 0 and 'append-only' in out.stderr, out.stderr


def test_only_allowed_executors_may_record(db):
    db("CREATE ROLE stranger; GRANT EXECUTE ON FUNCTION " + M.SIGNATURE + " TO stranger;")
    out = db('SET SESSION AUTHORIZATION stranger; SELECT tagger_governed_record_tag_source('
             "'erection','incumbent',NULL,NULL,NULL,'r','x','human',NULL);", check=False)
    assert out.returncode != 0 and 'not an allowed executor' in out.stderr, out.stderr


def test_replica_ddl_creates_the_shape_a_replicated_row_needs(db):
    db('CREATE DATABASE replica;')
    db('CREATE TABLE tag(id serial PRIMARY KEY, name text);', db='replica')
    db('BEGIN;' + M.REPLICA_DDL + 'COMMIT;', db='replica')
    out = db("SELECT count(*) FROM pg_constraint WHERE conrelid='tagger_tag_source'::regclass AND contype='c';",
             db='replica')
    assert int(out.strip()) >= 8
