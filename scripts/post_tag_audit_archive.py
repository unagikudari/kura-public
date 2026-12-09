#!/usr/bin/env python3
"""Archive post_tag_audit machine-churn rows by retention class (dry-run by default).

post_tag_audit grows ~189k rows/day (measured 2026-12-09: 9.6M rows,
5.9GB), 99% of it machine-written. Readers depend on row classes
differently: human rows and bulk_remove provenance are kept forever,
'release' rows feed plausibility incumbency checks, machine rows on GT
posts feed the incumbent held-out checks, and the rest (script/auto_tag
churn) is the archival candidate once a hot window passes.

Default mode only counts (dry-run). With --execute, reclaimable rows are
appended to monthly JSONL.gz files under --archive-dir (default
/mnt/hd-sgda/kura-audit-archive, beside the claim-retention backups),
fsynced, then deleted in batches with the full predicate rechecked, and
each batch segment is recorded in manifest.jsonl. After the exclusions,
no hot reader needs the archived rows, so external files lose nothing
versus a same-database archive table — and the database actually shrinks.
Running --execute on the live database still needs explicit owner
approval (claim-retention precedent); the code path is tested, the move
is not.

Run from the repository root: PYTHONPATH=. python scripts/post_tag_audit_archive.py [--days N] [--execute ...]
"""
import argparse
import gzip
import hashlib
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg2

from api.config import DATABASE_URL
from scripts.collector_next_backup import pg_environment

MIN_DAYS = 30
DEFAULT_DAYS = 90
DEFAULT_ARCHIVE_DIR = '/mnt/hd-sgda/kura-audit-archive'


CREATOR_ARTIST_ACTOR = 'kura-grab:creator-artist'

# Shared reclaimable-row predicate for the execute path. Keep in sync with
# measure(): machine class only, hot window applied via created_at < cutoff.
RECLAIMABLE_COND = (
    "actor_type <> 'human' AND NOT (source LIKE 'bulk_remove:%%') "
    "AND actor_type <> 'release' "
    f"AND actor_id <> '{CREATOR_ARTIST_ACTOR}' "
    "AND NOT EXISTS (SELECT 1 FROM tagger_gt_label g "
    "WHERE g.post_id = post_tag_audit.post_id)")


def classify(actor_type, source, actor_id=None):
    """Retention class for one audit row. Human, bulk_remove, release and
    creator-artist rule rows stay hot (rollback reads the last class by
    actor_id; see api/services/creator_artist.py). Machine rows on GT posts
    are also kept hot — that exclusion needs a join, so it lives in the SQL
    of measure()/the future execute step, not here."""
    if actor_type == 'human':
        return 'keep_human'
    if source is not None and source.startswith('bulk_remove:'):
        return 'keep_bulk_remove'
    if actor_type == 'release':
        return 'keep_release'
    if actor_id == CREATOR_ARTIST_ACTOR:
        return 'keep_creator_artist'
    return 'machine'


def is_reclaimable(actor_type, source, created_at, now, days, actor_id=None):
    """Machine rows older than the hot window are archival candidates."""
    return (classify(actor_type, source, actor_id) == 'machine'
            and created_at is not None
            and created_at < now - timedelta(days=days))


def measure(cursor, days, now=None):
    """Count audit rows per retention class, split at the hot-window cutoff."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    machine_old = (
        "created_at < %s AND actor_type <> 'human' "
        "AND NOT (source LIKE 'bulk_remove:%%') AND actor_type <> 'release' "
        f"AND actor_id <> '{CREATOR_ARTIST_ACTOR}'")
    cursor.execute(
        "SELECT count(*), "
        "count(*) FILTER (WHERE actor_type = 'human'), "
        "count(*) FILTER (WHERE actor_type <> 'human' AND source LIKE 'bulk_remove:%%'), "
        "count(*) FILTER (WHERE actor_type = 'release' AND source NOT LIKE 'bulk_remove:%%'), "
        "count(*) FILTER (WHERE created_at < %s), "
        f"count(*) FILTER (WHERE {machine_old} AND NOT EXISTS (SELECT 1 FROM tagger_gt_label g WHERE g.post_id = post_tag_audit.post_id)), "
        f"count(*) FILTER (WHERE {machine_old} AND EXISTS (SELECT 1 FROM tagger_gt_label g WHERE g.post_id = post_tag_audit.post_id)), "
        f"count(*) FILTER (WHERE created_at < %s AND actor_id = '{CREATOR_ARTIST_ACTOR}') "
        "FROM post_tag_audit", (cutoff, cutoff, cutoff, cutoff))
    total, human, bulk, release, older, reclaimable, gt_kept, creator_kept = cursor.fetchone()
    cursor.execute(
        "SELECT count(*), pg_total_relation_size('post_tag_audit') FROM post_tag_audit")
    total_rows, table_bytes = cursor.fetchone()
    return {
        'operation': 'post_tag_audit_measure',
        'mode': 'dry-run',
        'days': days,
        'total_rows': total_rows,
        'table_bytes': table_bytes,
        'keep_human_rows': human,
        'keep_bulk_remove_rows': bulk,
        'keep_release_rows': release,
        'older_than_window_rows': older,
        'machine_reclaimable_rows': reclaimable,
        'keep_machine_on_gt_posts_rows': gt_kept,
        'keep_creator_artist_rows': creator_kept,
        'reclaimable_bytes_estimate': (
            round(table_bytes * reclaimable / total_rows) if total_rows else 0),
    }


def connect():
    env = pg_environment(DATABASE_URL)
    return psycopg2.connect(host=env['PGHOST'], port=env['PGPORT'], user=env['PGUSER'],
                            password=env['PGPASSWORD'], dbname=env['PGDATABASE'])


def _jsonable(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def execute_archive(conn, archive_dir, days, batch_size=5000, max_batches=0, now=None):
    """Move reclaimable audit rows to monthly JSONL.gz files, then delete them.

    Per batch: fetch oldest reclaimable rows, append them to per-month files
    and fsync, delete the same ids (full predicate rechecked, so a row that
    became kept in between survives), commit, then append manifest lines.
    A crash between write and delete leaves duplicate lines in the files;
    restore dedups by id. A crash between commit and manifest leaves file
    lines without a manifest entry; the runbook counts lines per file.
    """
    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    summary = {
        'operation': 'post_tag_audit_archive',
        'mode': 'execute',
        'days': days,
        'archive_dir': str(archive_dir),
        'archived_rows': 0,
        'deleted_rows': 0,
        'batches': 0,
        'files': {},
    }
    manifest_path = archive_dir / 'manifest.jsonl'
    cursor = conn.cursor()
    while max_batches == 0 or summary['batches'] < max_batches:
        cursor.execute(
            f"SELECT * FROM post_tag_audit WHERE created_at < %s AND {RECLAIMABLE_COND} "
            "ORDER BY created_at, id LIMIT %s", (cutoff, batch_size))
        names = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
        if not rows:
            break
        records = [dict(zip(names, row)) for row in rows]
        by_month = {}
        for record in records:
            by_month.setdefault(record['created_at'].strftime('%Y-%m'), []).append(record)
        segments = []
        for month, month_records in by_month.items():
            path = archive_dir / f'post_tag_audit-{month}.jsonl.gz'
            payload = b''.join(
                (json.dumps({k: _jsonable(v) for k, v in record.items()}, sort_keys=True) + '\n').encode('utf-8')
                for record in month_records)
            with gzip.open(path, 'ab') as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            segments.append({
                'file': path.name,
                'rows': len(month_records),
                'id_min': min(r['id'] for r in month_records),
                'id_max': max(r['id'] for r in month_records),
                'sha256': hashlib.sha256(payload).hexdigest(),
                'archived_at': now.isoformat(),
            })
            summary['files'][path.name] = summary['files'].get(path.name, 0) + len(month_records)
        ids = [record['id'] for record in records]
        cursor.execute(
            f"DELETE FROM post_tag_audit WHERE id = ANY(%s) AND created_at < %s AND {RECLAIMABLE_COND}",
            (ids, cutoff))
        deleted = cursor.rowcount
        conn.commit()
        with open(manifest_path, 'a', encoding='utf-8') as manifest:
            for segment in segments:
                manifest.write(json.dumps({**segment, 'deleted': deleted == len(ids),
                                           'batch_deleted': deleted}, sort_keys=True) + '\n')
            manifest.flush()
            os.fsync(manifest.fileno())
        summary['archived_rows'] += len(records)
        summary['deleted_rows'] += deleted
        summary['batches'] += 1
    return summary


def run(days, connect_factory=connect, out=sys.stdout, execute=False,
        archive_dir=DEFAULT_ARCHIVE_DIR, batch_size=5000, max_batches=0):
    conn = connect_factory()
    try:
        if execute:
            summary = execute_archive(conn, archive_dir, days,
                                      batch_size=batch_size, max_batches=max_batches)
        else:
            summary = measure(conn.cursor(), days)
        print(json.dumps(summary, sort_keys=True), file=out, flush=True)
        return summary
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--days', type=int, default=DEFAULT_DAYS,
                        help=f'hot window in days; machine rows older than this are archived (minimum {MIN_DAYS})')
    parser.add_argument('--execute', action='store_true',
                        help='actually archive + delete (default is dry-run measurement only)')
    parser.add_argument('--archive-dir', default=DEFAULT_ARCHIVE_DIR,
                        help=f'monthly JSONL.gz + manifest destination (default {DEFAULT_ARCHIVE_DIR})')
    parser.add_argument('--batch-size', type=int, default=5000,
                        help='rows per batch (1..50000)')
    parser.add_argument('--max-batches', type=int, default=0,
                        help='stop after this many batches (0 = unlimited); for a first partial run')
    args = parser.parse_args(argv)
    if args.days < MIN_DAYS:
        parser.error(f'--days must be at least {MIN_DAYS}')
    if args.execute and not Path(args.archive_dir).is_absolute():
        parser.error('--archive-dir must be an absolute path when --execute is given')
    if not 1 <= args.batch_size <= 50000:
        parser.error('--batch-size must be between 1 and 50000')
    run(args.days, execute=args.execute, archive_dir=args.archive_dir,
        batch_size=args.batch_size, max_batches=args.max_batches)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
