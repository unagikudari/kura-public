"""0230 on a database that still has szurubooru's leftovers (owner 2026-12-04 「szurubooru は捨てていい」).

The baseline no longer has them (a fresh install never sees them), so this test puts them back the way primary has them —
the tables in kura_mesh_pub, the trigger functions, enqueue_broker_grab_event owned by postgres (not kura), the three
columns with values — runs 0230 the way ops/install/database.py upgrade does (superuser-authenticated, running as
kura), and checks that every one is gone while the data that matters stays. It also runs the replica's two DDL steps on a
second database: REPLICA_DDL (tables and functions) before the ledger, REPLICA_DDL_AFTER (columns) after."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import BIN, ROOT, cluster, load  # noqa: E402

M = ROOT / "api/alembic/versions/0230_retire_szurubooru_leftovers.py"
spec = importlib.util.spec_from_file_location("m0230", M)
m0230 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m0230)

LEFTOVERS = """
CREATE TABLE public.alembic_version (version_num varchar(32) PRIMARY KEY);
INSERT INTO public.alembic_version VALUES ('szuru-last');
CREATE TABLE public.comment (id serial PRIMARY KEY, post_id int REFERENCES public.post(id), text text);
CREATE TABLE public.comment_score (comment_id int REFERENCES public.comment(id), user_id int, score int,
                                   PRIMARY KEY (comment_id, user_id));
CREATE TABLE public.post_note (id serial PRIMARY KEY, post_id int REFERENCES public.post(id), text text);
CREATE TABLE public.post_score (post_id int, user_id int, score int, PRIMARY KEY (post_id, user_id));
CREATE TABLE public.post_feature (id serial PRIMARY KEY, post_id int, user_id int);
CREATE TABLE public.tag_suggestion (parent_id int, child_id int, PRIMARY KEY (parent_id, child_id));
CREATE TABLE public.lora_model_base (id serial PRIMARY KEY, name text UNIQUE, sha256 text);
INSERT INTO public.lora_model_base (name, sha256) SELECT 'm' || g, md5(g::text) FROM generate_series(1, 18) g;
ALTER TABLE public."user" ADD COLUMN password_hash varchar(128), ADD COLUMN password_salt varchar(32);
ALTER TABLE public.user_token ADD COLUMN last_usage_time timestamp;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['comment','comment_score','post_note','post_score','post_feature','tag_suggestion','lora_model'] LOOP
    EXECUTE format('CREATE FUNCTION public.%I_dup_skip() RETURNS trigger LANGUAGE plpgsql AS $f$BEGIN RETURN NEW; END$f$', t);
  END LOOP;
END $$;
CREATE TRIGGER "00_comment_dup_skip" BEFORE INSERT ON public.comment FOR EACH ROW EXECUTE FUNCTION public.comment_dup_skip();
CREATE TRIGGER "00_lora_model_dup_skip" BEFORE INSERT ON public.lora_model_base FOR EACH ROW EXECUTE FUNCTION public.lora_model_dup_skip();
"""
AS_KURA = "ALTER TABLE public.{t} OWNER TO kura;"
POSTGRES_OWNED = """
CREATE FUNCTION public.enqueue_broker_grab_event() RETURNS trigger LANGUAGE plpgsql AS $f$BEGIN RETURN NEW; END$f$;
"""
PUBLICATION = ("CREATE PUBLICATION kura_mesh_pub FOR TABLE public.comment, public.comment_score, public.post_note, "
               "public.post_score, public.post_feature, public.tag_suggestion, public.lora_model_base, public.post, "
               "public.\"user\", public.user_token;")

GONE_TABLES = "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename = ANY(ARRAY[{}])"
GONE_FUNCS = "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.proname = ANY(ARRAY[{}])"
GONE_COLS = ("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND "
             "(table_name, column_name) IN (('user','password_hash'),('user','password_salt'),('user_token','last_usage_time'))")


def _q(names):
    return ",".join(f"'{n}'" for n in names)


def _psql(home, port, db, sql, user="postgres"):
    r = subprocess.run([str(BIN / "psql"), "-h", str(home), "-p", str(port), "-U", user, "-d", db, "-X", "-q", "-At",
                        "-v", "ON_ERROR_STOP=1"], input=sql, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _db(url):
    from urllib.parse import urlsplit
    return urlsplit(url).path.lstrip("/")


def _leftovers(home, port, db):
    _psql(home, port, db, LEFTOVERS + "".join(AS_KURA.format(t=t) for t in
          ("alembic_version", "comment", "comment_score", "post_note", "post_score", "post_feature", "tag_suggestion",
           "lora_model_base")) + "".join(f"ALTER FUNCTION public.{f}() OWNER TO kura;" for f in m0230.FUNCTIONS
                                         if f != "enqueue_broker_grab_event") + POSTGRES_OWNED + PUBLICATION)


def _counts(home, port, db):
    return (int(_psql(home, port, db, GONE_TABLES.format(_q(m0230.TABLES)))),
            int(_psql(home, port, db, GONE_FUNCS.format(_q(m0230.FUNCTIONS)))),
            int(_psql(home, port, db, GONE_COLS)))


def test_0230_drops_every_leftover_on_the_canonical_and_keeps_the_data():
    with cluster() as (home, port):
        url = load(home, port, head=True)            # a fresh install at head: nothing to drop
        db = _db(url)
        head = _psql(home, port, db, "SELECT version_num FROM kura_alembic_version")
        # only 0230 runs: the later migrations were written for the shape before them (0243 turned human_observation into
        # a view, so replaying 0239 over head cannot work), and a rewound head database is not that shape
        _psql(home, port, db, "UPDATE kura_alembic_version SET version_num = '0229'")
        _leftovers(home, port, db)
        assert _counts(home, port, db) == (8, 8, 3)
        users = _psql(home, port, db, 'SELECT count(*) FROM public."user"')
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "0230"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=600)   # as database.py upgrade: superuser-authenticated, running as kura
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        assert _counts(home, port, db) == (0, 0, 0)
        assert _psql(home, port, db, "SELECT version_num FROM kura_alembic_version") == "0230"
        _psql(home, port, db, f"UPDATE kura_alembic_version SET version_num = '{head}'")
        published = _psql(home, port, db, "SELECT string_agg(tablename, ',' ORDER BY tablename) FROM pg_publication_tables "
                                          "WHERE pubname = 'kura_mesh_pub'")
        assert published == "post,user,user_token", published
        assert _psql(home, port, db, 'SELECT count(*) FROM public."user"') == users


def test_the_replica_steps_drop_tables_first_and_columns_after():
    with cluster() as (home, port):
        url = load(home, port, head=True)
        db = _db(url)
        _leftovers(home, port, db)
        _psql(home, port, db, "BEGIN;\n" + m0230.REPLICA_DDL + "UPDATE kura_alembic_version SET version_num = '0230';\nCOMMIT;")
        tables, funcs, cols = _counts(home, port, db)
        assert (tables, funcs, cols) == (0, 0, 3)     # the columns wait for the publisher
        _psql(home, port, db, m0230.REPLICA_DDL_AFTER)
        assert _counts(home, port, db) == (0, 0, 0)
