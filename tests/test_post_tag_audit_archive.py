"""Unit tests for scripts/post_tag_audit_archive.py classification and measurement.

The live table shape (actor_type/source distribution) is measured by running
the script against production; here only the class rules and summary math are
pinned, with a fake cursor.
"""
from datetime import datetime, timedelta, timezone

import pytest

from scripts import post_tag_audit_archive as archive

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def test_classify_human_always_kept():
    assert archive.classify('human', 'manual') == 'keep_human'
    assert archive.classify('human', 'bulk_remove:x') == 'keep_human'


def test_classify_bulk_remove_kept_for_any_actor():
    assert archive.classify('script', 'bulk_remove:horse_penis') == 'keep_bulk_remove'


def test_classify_release_kept():
    assert archive.classify('release', 'auto_tag') == 'keep_release'


def test_classify_machine_churn():
    assert archive.classify('script', 'auto_tag') == 'machine'
    assert archive.classify('auto_tag', None) == 'machine'


def test_classify_creator_artist_kept_for_rollback():
    assert archive.classify('script', 'auto_tag', archive.CREATOR_ARTIST_ACTOR) == 'keep_creator_artist'
    old = NOW - timedelta(days=365)
    assert not archive.is_reclaimable('script', 'auto_tag', old, NOW, 90,
                                       actor_id=archive.CREATOR_ARTIST_ACTOR)


def test_reclaimable_requires_machine_and_age():
    old = NOW - timedelta(days=120)
    assert archive.is_reclaimable('script', 'auto_tag', old, NOW, 90)
    assert not archive.is_reclaimable('script', 'auto_tag', NOW - timedelta(days=10), NOW, 90)
    assert not archive.is_reclaimable('human', 'manual', old, NOW, 90)
    assert not archive.is_reclaimable('release', 'auto_tag', old, NOW, 90)
    assert not archive.is_reclaimable('script', 'bulk_remove:x', old, NOW, 90)


class FakeCursor:
    """fetchone() answers the grouped count row, then the size row."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.rows.pop(0)


def test_measure_splits_classes_and_estimates_bytes():
    cursor = FakeCursor([
        (1000, 10, 5, 20, 600, 400, 50, 7),  # total, human, bulk, release, older, reclaimable, gt-kept, creator-kept
        (1000, 6_000_000),                   # total rows, table bytes
    ])
    summary = archive.measure(cursor, days=90, now=NOW)
    assert summary['total_rows'] == 1000
    assert summary['table_bytes'] == 6_000_000
    assert summary['keep_human_rows'] == 10
    assert summary['machine_reclaimable_rows'] == 400
    assert summary['keep_machine_on_gt_posts_rows'] == 50
    assert summary['keep_creator_artist_rows'] == 7
    assert summary['reclaimable_bytes_estimate'] == 2_400_000
    assert summary['mode'] == 'dry-run'
    # cutoff fills every age placeholder (older / reclaimable / gt-kept / creator-kept)
    assert cursor.executed[0][1] == (NOW - timedelta(days=90),) * 4


def test_measure_empty_table_estimates_zero():
    cursor = FakeCursor([(0, 0, 0, 0, 0, 0, 0, 0), (0, 0)])
    summary = archive.measure(cursor, days=90, now=NOW)
    assert summary['reclaimable_bytes_estimate'] == 0


def test_main_refuses_days_below_floor(capsys):
    with pytest.raises(SystemExit) as excinfo:
        archive.main(['--days', '10'])
    assert excinfo.value.code == 2


COLUMNS = ['id', 'post_id', 'actor_type', 'actor_id', 'source',
           'added_tags', 'removed_tags', 'created_at']


def _audit_row(row_id, created_at):
    return (row_id, 1000 + row_id, 'script', 'nodec-autotag-r6', 'auto_tag',
            ['tag_a'], [], created_at)


class FakeArchiveCursor:
    """SELECT yields preset batches oldest-first; DELETE records its id list."""

    def __init__(self, batches, rowcounts=()):
        self.batches = [list(batch) for batch in batches]
        self.rowcounts = list(rowcounts)
        self.deleted_params = []
        self.description = [(name,) for name in COLUMNS]
        self._rows = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        if sql.lstrip().upper().startswith('SELECT'):
            self._rows = self.batches.pop(0) if self.batches else []
        elif sql.lstrip().upper().startswith('DELETE'):
            self.deleted_params.append(params)
            self.rowcount = self.rowcounts.pop(0) if self.rowcounts else len(params[0])

    def fetchall(self):
        return self._rows


class FakeArchiveConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1


def _read_gz_lines(path):
    import gzip
    import json as json_module

    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        return [json_module.loads(line) for line in handle if line.strip()]


def test_execute_writes_month_files_manifest_and_deletes(tmp_path):
    import json as json_module

    cursor = FakeArchiveCursor([[
        _audit_row(1, datetime(2026, 9, 15, tzinfo=timezone.utc)),
        _audit_row(2, datetime(2026, 9, 20, tzinfo=timezone.utc)),
        _audit_row(3, datetime(2026, 10, 2, tzinfo=timezone.utc)),
    ]])
    conn = FakeArchiveConn(cursor)
    summary = archive.execute_archive(conn, tmp_path, days=90, now=NOW)
    assert summary['archived_rows'] == 3
    assert summary['deleted_rows'] == 3
    assert summary['batches'] == 1
    assert summary['files'] == {
        'post_tag_audit-2026-09.jsonl.gz': 2,
        'post_tag_audit-2026-10.jsonl.gz': 1,
    }
    september = _read_gz_lines(tmp_path / 'post_tag_audit-2026-09.jsonl.gz')
    assert [r['id'] for r in september] == [1, 2]
    assert september[0]['created_at'] == '2026-09-15T00:00:00+00:00'
    october = _read_gz_lines(tmp_path / 'post_tag_audit-2026-10.jsonl.gz')
    assert [r['id'] for r in october] == [3]
    manifest = [json_module.loads(line)
                for line in (tmp_path / 'manifest.jsonl').read_text().splitlines()]
    assert [(m['rows'], m['deleted']) for m in manifest] == [(2, True), (1, True)]
    assert cursor.deleted_params[0][0] == [1, 2, 3]
    assert conn.commits == 1


def test_execute_max_batches_stops_early(tmp_path):
    row = _audit_row(1, datetime(2026, 9, 15, tzinfo=timezone.utc))
    cursor = FakeArchiveCursor([[row], [row], []])
    conn = FakeArchiveConn(cursor)
    summary = archive.execute_archive(conn, tmp_path, days=90, max_batches=1, now=NOW)
    assert summary['batches'] == 1
    assert summary['archived_rows'] == 1
    assert len(cursor.batches) == 2


def test_execute_empty_first_batch_writes_nothing(tmp_path):
    cursor = FakeArchiveCursor([[]])
    conn = FakeArchiveConn(cursor)
    summary = archive.execute_archive(conn, tmp_path, days=90, now=NOW)
    assert summary['archived_rows'] == 0
    assert list(tmp_path.iterdir()) == []
    assert conn.commits == 0


def test_execute_records_partial_delete(tmp_path):
    import json as json_module

    rows = [_audit_row(1, datetime(2026, 9, 15, tzinfo=timezone.utc)),
            _audit_row(2, datetime(2026, 9, 16, tzinfo=timezone.utc))]
    cursor = FakeArchiveCursor([rows], rowcounts=[1])
    conn = FakeArchiveConn(cursor)
    summary = archive.execute_archive(conn, tmp_path, days=90, now=NOW)
    assert summary['deleted_rows'] == 1
    manifest = [json_module.loads(line)
                for line in (tmp_path / 'manifest.jsonl').read_text().splitlines()]
    assert manifest[0]['deleted'] is False
    assert manifest[0]['batch_deleted'] == 1


def test_main_refuses_relative_archive_dir():
    with pytest.raises(SystemExit) as excinfo:
        archive.main(['--execute', '--archive-dir', 'relative/path'])
    assert excinfo.value.code == 2
