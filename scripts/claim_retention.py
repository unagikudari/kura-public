#!/usr/bin/env python3
"""Reap claim_storage.claim rows of dormant actors (dry-run by default).

An actor's identity is the full ensemble configuration string, so every
configuration change mints a new actor and re-claims the corpus, and
nothing ever removed the previous actors' rows. Measured 2026-12-09:
208M rows / 20GB, of which 101M rows belonged to actors idle over
30 days. Dead actors' claims also pin tags: candidates() treats a tag
claimed by any other actor as not reapable, so stale claims block the
current actor from removing tags a dead configuration asserted.

An actor is dormant when its newest claimed_at is older than --days.
Dry-run (the default) only counts and reports. --execute deletes
dormant actors' claim rows in post_id ranges under the shared writer
lock (WRITER_LOCK_KEY, the same fence claim_storage_backup holds), so
a cutover transition cannot interleave with the reap. Actor rows are
never touched (immutable by trigger); only claim rows go.

Run from the repository root: PYTHONPATH=. python scripts/claim_retention.py [--days N] [--execute]
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

import psycopg2

from api.config import DATABASE_URL
from api.claim_storage.service import WRITER_LOCK_KEY
from scripts.collector_next_backup import pg_environment

MIN_DAYS = 7
DEFAULT_BATCH_POSTS = 50000


def is_dormant(last_seen, now, days):
    """Whether an actor whose newest claim is `last_seen` is dormant at `now`."""
    return last_seen is not None and last_seen < now - timedelta(days=days)


def dormant_actors(cursor, days, now=None):
    """(actor_key, rows, last_seen) for actors idle longer than `days`, ordered by key."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    cursor.execute(
        'SELECT actor_key, count(*), max(claimed_at) FROM claim_storage.claim '
        'GROUP BY actor_key HAVING max(claimed_at) < %s ORDER BY actor_key', (cutoff,))
    return [(key, rows, last_seen) for key, rows, last_seen in cursor.fetchall()]


def table_stats(cursor):
    """(rows, min_post_id, max_post_id, total_bytes) of claim_storage.claim."""
    cursor.execute(
        "SELECT count(*), min(post_id), max(post_id), "
        "pg_total_relation_size('claim_storage.claim') FROM claim_storage.claim")
    return cursor.fetchone()


def delete_range(cursor, actor_keys, lo, hi):
    """Delete dormant actors' claims for posts in [lo, hi]; returns rows deleted.

    Ranges ride the (post_id, tag_id, actor_key) primary key, where a bare
    actor_key predicate would degrade to repeated sequential scans.
    """
    cursor.execute(
        'DELETE FROM claim_storage.claim WHERE post_id BETWEEN %s AND %s AND actor_key = ANY(%s)',
        (lo, hi, list(actor_keys)))
    return cursor.rowcount


def reap(conn, actor_keys, lo, hi, batch_posts=DEFAULT_BATCH_POSTS):
    """Delete dormant actors' claims over the post range, committing per batch."""
    if lo is None:
        return 0
    deleted = 0
    cursor = conn.cursor()
    start = lo
    while start <= hi:
        end = min(start + batch_posts - 1, hi)
        deleted += delete_range(cursor, actor_keys, start, end)
        conn.commit()
        start = end + 1
    return deleted


def connect():
    env = pg_environment(DATABASE_URL)
    return psycopg2.connect(host=env['PGHOST'], port=env['PGPORT'], user=env['PGUSER'],
                            password=env['PGPASSWORD'], dbname=env['PGDATABASE'])


def run(days, execute, connect_factory=connect, batch_posts=DEFAULT_BATCH_POSTS, out=sys.stdout):
    """Count (and optionally delete) dormant actors' claims; returns the summary dict."""
    conn = connect_factory()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT pg_advisory_lock_shared(%s)', (WRITER_LOCK_KEY,))
        try:
            cursor.execute('SELECT phase FROM claim_storage.migration')
            phase = cursor.fetchone()[0]
            if execute and phase != 'active':
                raise ValueError('Normalized claims are not authoritative')
            actors = dormant_actors(cursor, days)
            total_rows, lo, hi, table_bytes = table_stats(cursor)
            dormant_rows = sum(rows for _key, rows, _seen in actors)
            summary = {
                'operation': 'claim_retention',
                'mode': 'execute' if execute else 'dry-run',
                'days': days,
                'phase': phase,
                'dormant_actors': len(actors),
                'dormant_rows': dormant_rows,
                'total_rows': total_rows,
                'reclaimable_bytes_estimate': (
                    round(table_bytes * dormant_rows / total_rows) if total_rows else 0),
                'actors': [{'actor_key': key, 'rows': rows, 'last_seen': seen.isoformat()}
                           for key, rows, seen in actors],
            }
            if execute:
                deleted = reap(conn, [key for key, _rows, _seen in actors], lo, hi, batch_posts)
                summary['deleted_rows'] = deleted
                summary['remaining_rows_estimate'] = total_rows - deleted
            print(json.dumps(summary, sort_keys=True), file=out, flush=True)
            return summary
        finally:
            cursor.execute('SELECT pg_advisory_unlock_shared(%s)', (WRITER_LOCK_KEY,))
            conn.commit()
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--days', type=int, default=30,
                        help=f'dormancy threshold in days (minimum {MIN_DAYS})')
    parser.add_argument('--execute', action='store_true',
                        help='delete dormant actors\' claim rows (default: count only)')
    parser.add_argument('--batch-posts', type=int, default=DEFAULT_BATCH_POSTS,
                        help='post_id range width per delete batch')
    args = parser.parse_args(argv)
    if args.days < MIN_DAYS:
        parser.error(f'--days must be at least {MIN_DAYS}')
    if args.batch_posts < 1:
        parser.error('--batch-posts must be at least 1')
    run(args.days, args.execute, batch_posts=args.batch_posts)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
