"""Dormant-actor claim retention: dry-run counts, execute deletes only dormant rows.

Unit cases use a fake connection (no database, no writes). The integration
case runs against the real test PostgreSQL fixture: dormant actors' claim
rows are reaped in post_id batches, fresh actors keep theirs, and actor
rows themselves are never touched.
"""
from datetime import datetime, timedelta, timezone

import pytest
import psycopg2
from sqlalchemy import text
from test_collector_next import postgres, run  # noqa: F401
from test_pool_search_candidates import search_database  # noqa: F401
from test_claim_storage import initialize

from scripts import claim_retention


# ---------- unit: pure dormancy predicate ----------
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def test_is_dormant_boundary():
    cutoff = NOW - timedelta(days=30)
    assert claim_retention.is_dormant(cutoff - timedelta(seconds=1), NOW, 30) is True
    assert claim_retention.is_dormant(cutoff, NOW, 30) is False
    assert claim_retention.is_dormant(cutoff + timedelta(seconds=1), NOW, 30) is False
    assert claim_retention.is_dormant(None, NOW, 30) is False


def test_main_refuses_days_below_floor(capsys):
    with pytest.raises(SystemExit) as excinfo:
        claim_retention.main(['--days', '3'])
    assert excinfo.value.code == 2


# ---------- unit: fake connection ----------
class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    @property
    def rowcount(self):
        return self.conn.rowcount

    def execute(self, sql, params=None):
        self.conn.sql.append((sql, params))
        if 'DELETE FROM claim_storage.claim' in sql:
            self.conn.rowcount = self.conn.delete_rowcount
        elif 'GROUP BY actor_key' in sql:
            self.conn._fetchall = self.conn.actors
        elif 'pg_total_relation_size' in sql:
            self.conn._fetchone = self.conn.stats
        elif 'FROM claim_storage.migration' in sql:
            self.conn._fetchone = (self.conn.phase,)

    def fetchall(self):
        return self.conn._fetchall

    def fetchone(self):
        return self.conn._fetchone


class FakeConn:
    def __init__(self, actors=(), stats=(100, 1, 120000, 100000), phase='active', delete_rowcount=7):
        self.sql = []
        self.actors = list(actors)
        self.stats = stats
        self.phase = phase
        self.delete_rowcount = delete_rowcount
        self.rowcount = 0
        self.commits = 0
        self.closed = False
        self._fetchall = []
        self._fetchone = None

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True

    def deletes(self):
        return [(sql, params) for sql, params in self.sql if 'DELETE FROM claim_storage.claim' in sql]


def run_with_fake(conn, days=30, execute=False, batch_posts=50000):
    import io
    return claim_retention.run(days, execute, connect_factory=lambda: conn,
                               batch_posts=batch_posts, out=io.StringIO())


def test_dry_run_counts_without_deleting():
    old = NOW - timedelta(days=40)
    conn = FakeConn(actors=[(11, 3, old), (12, 2, old)])
    summary = run_with_fake(conn)
    assert summary['mode'] == 'dry-run'
    assert summary['dormant_actors'] == 2
    assert summary['dormant_rows'] == 5
    assert summary['total_rows'] == 100
    assert summary['reclaimable_bytes_estimate'] == 5000
    assert 'deleted_rows' not in summary
    assert conn.deletes() == []
    assert conn.closed is True


def test_execute_deletes_dormant_actors_in_post_ranges():
    old = NOW - timedelta(days=40)
    conn = FakeConn(actors=[(11, 3, old), (12, 2, old)], delete_rowcount=7)
    summary = run_with_fake(conn, execute=True)
    deletes = conn.deletes()
    assert [params for _sql, params in deletes] == [
        (1, 50000, [11, 12]), (50001, 100000, [11, 12]), (100001, 120000, [11, 12])]
    assert summary['deleted_rows'] == 21
    assert summary['remaining_rows_estimate'] == 79
    assert conn.commits >= 3


def test_execute_refuses_when_phase_not_active():
    conn = FakeConn(phase='copying')
    with pytest.raises(ValueError, match='not authoritative'):
        run_with_fake(conn, execute=True)
    assert conn.deletes() == []
    assert conn.closed is True


def test_dry_run_allowed_when_phase_not_active():
    conn = FakeConn(phase='copying')
    summary = run_with_fake(conn)
    assert summary['phase'] == 'copying'


# ---------- integration: real test PostgreSQL ----------
def test_retention_reaps_only_dormant_actor_claims(search_database, monkeypatch):
    async def scenario(sessions):
        await initialize(sessions)
        async with sessions.begin() as db:
            await db.execute(text("UPDATE claim_storage.migration SET phase='active'"))
            await db.execute(text(
                "INSERT INTO claim_storage.actor(actor_id) VALUES ('actor-old'),('actor-mid'),('actor-new')"))
            keys = {row.actor_id: row.id for row in (await db.execute(text(
                'SELECT id, actor_id FROM claim_storage.actor'))).all()}
            now = datetime.now(timezone.utc)
            rows = [
                (keys['actor-old'], 1, 1, now - timedelta(days=40)),
                (keys['actor-old'], 2, 2, now - timedelta(days=35)),
                (keys['actor-mid'], 4, 4, now - timedelta(days=10)),
                (keys['actor-new'], 1, 2, now),
                (keys['actor-new'], 3, 3, now),
            ]
            await db.execute(text(
                'INSERT INTO claim_storage.claim(post_id,tag_id,actor_key,claimed_at) '
                'VALUES (:p,:t,:a,CAST(:ts AS timestamptz))'),
                [{'p': p, 't': t, 'a': a, 'ts': ts} for a, p, t, ts in rows])
            scenario.keys = keys

    run(search_database, scenario)
    monkeypatch.setattr(claim_retention, 'DATABASE_URL', search_database)

    def counts():
        env = claim_retention.pg_environment(search_database)
        with psycopg2.connect(host=env['PGHOST'], port=env['PGPORT'], user=env['PGUSER'],
                              password=env['PGPASSWORD'], dbname=env['PGDATABASE']) as db:
            with db.cursor() as cur:
                cur.execute('SELECT actor_key, count(*) FROM claim_storage.claim GROUP BY actor_key')
                by_actor = dict(cur.fetchall())
                cur.execute('SELECT count(*) FROM claim_storage.actor')
                actors = cur.fetchone()[0]
        return by_actor, actors

    dry = claim_retention.run(30, False, connect_factory=claim_retention.connect)
    assert dry['dormant_actors'] == 1 and dry['dormant_rows'] == 2 and dry['total_rows'] == 5
    by_actor, actor_rows = counts()
    assert by_actor[scenario.keys['actor-old']] == 2  # dry-run deleted nothing

    done = claim_retention.run(30, True, connect_factory=claim_retention.connect)
    assert done['deleted_rows'] == 2
    by_actor, actor_rows = counts()
    assert scenario.keys['actor-old'] not in by_actor
    assert by_actor[scenario.keys['actor-mid']] == 1
    assert by_actor[scenario.keys['actor-new']] == 2
    assert actor_rows == 3  # actor rows themselves are never reaped
