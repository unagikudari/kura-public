#!/usr/bin/env python3
"""Create compatible MP4 views for WebM posts in an explicitly selected pool, or (--all-missing, #309) for every
shown video with no view or a view that is not a moving one (a WebP still).

Dry-run by default. --apply publishes immutable files, then attaches them using
existing rendition tables. Original files/identity/metadata remain unchanged;
post.version is incremented to invalidate the old content URL. Existing views
are skipped. With --post-ids-file PATH (one post id per line) only those posts
are selected — the bounded-target form of --all-missing. Requires normal DATABASE_URL and media configuration in environment.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.services import files, renditions, video_view
from scripts.kura_http_key import install_api_key_opener  # noqa: E402  (the response-time guard reads kura-api with this node's key)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''): h.update(chunk)
    return h.digest()


MOVING = 'h264-'          # a view that keeps the motion (video_view.RECIPE); anything else is a still to replace
ALL_MISSING = '''SELECT p.id,p.sha256,p."mime-type" FROM post p
    LEFT JOIN post_rendition r ON r.post_id=p.id AND r.kind='view'
    WHERE p.type='video' AND p.status='ok' AND coalesce(r.recipe,'') NOT LIKE 'h264-%%'
    ORDER BY p.id LIMIT %s'''


def api_ms(url, n=3):
    """The median time of n requests to a cheap kura-api route, in ms (#309: the encodes give way past 40 ms)."""
    import time
    import urllib.request
    times = []
    for _ in range(n):
        t = time.monotonic()
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                r.read()
        except OSError:
            return float('inf')
        times.append((time.monotonic() - t) * 1000)
    return sorted(times)[n // 2]


def run(conn, pool=None, apply=False, limit=None, jobs=1, guard=None, post_ids=None):
    with conn.cursor() as c:
        if pool is not None:
            c.execute('''SELECT p.id,p.sha256,p."mime-type" FROM post p
                JOIN pool_post pp ON pp.post_id=p.id
                WHERE pp.pool_id=%s AND p."mime-type"='video/webm'
                AND NOT EXISTS(SELECT 1 FROM post_rendition r WHERE r.post_id=p.id AND r.kind='view')
                ORDER BY pp.ord''', (pool,))
        elif post_ids is not None:
            c.execute('''SELECT p.id,p.sha256,p."mime-type" FROM post p
                LEFT JOIN post_rendition r ON r.post_id=p.id AND r.kind='view'
                WHERE p.id IN %s AND p.type='video' AND p.status='ok'
                AND coalesce(r.recipe,'') NOT LIKE 'h264-%%'
                ORDER BY p.id''', (tuple(post_ids),))
        else:
            c.execute(ALL_MISSING, (limit or 10 ** 9,))
        rows = c.fetchall()
    conn.rollback()
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool_x:
        pending = set()
        for row in rows:
            if guard is not None:
                stop = guard()
                if stop:
                    yield {'action': 'stopped', 'reason': stop}
                    break
            pending.add(pool_x.submit(_prepare, row, apply, strict=pool is not None))
            if len(pending) >= max(1, jobs):
                # whichever encode finishes first frees its slot: waiting on the oldest left the other slot idle
                # behind one long video (#309, 12-06: one slot busy for 8 minutes, the other waiting)
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for f in done:
                    yield from _attach(conn, f.result(), apply)
        for f in pending:
            yield from _attach(conn, f.result(), apply)


def _prepare(row, apply, strict):
    """Check the original and (with apply) encode its view; returns what _attach needs, or a skip."""
    pid, sha, mime = row
    source = files.content_path(pid, mime)
    expected = bytes(sha) if sha else None
    try:
        ok = bool(expected) and digest(source) == expected
    except OSError as e:          # the original cannot be read now (its disk detached): skip, the alarm stays
        return {'post_id': pid, 'action': 'skipped', 'reason': f'original_unreadable: {e.strerror or e}'}
    if not ok:
        if strict:
            raise ValueError(f'post {pid}: original hash mismatch')
        return {'post_id': pid, 'action': 'skipped', 'reason': 'original_hash_mismatch'}
    if not apply:
        return {'post_id': pid, 'action': 'would_attach', 'original_bytes': source.stat().st_size}
    root = renditions.ROOT
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < (2 << 30) + source.stat().st_size * 10:
        raise RuntimeError('insufficient free space for video view')
    try:
        with tempfile.TemporaryDirectory(prefix='.video-view-', dir=root) as temp:
            output = Path(temp) / 'view.mp4'
            video_view.encode(source, output)
            if digest(source) != expected:
                raise ValueError(f'post {pid}: original changed during encode')
            stored = renditions.store_video(output)
    except video_view.DurationUnavailable:
        return {'post_id': pid, 'action': 'skipped', 'reason': 'duration_unavailable'}
    return {'post_id': pid, 'action': 'encoded', 'expected': expected, 'mime': mime, 'stored': stored}


def _attach(conn, prep, apply):
    if prep['action'] != 'encoded':
        yield prep
        return
    pid, expected, mime, stored = prep['post_id'], prep['expected'], prep['mime'], prep['stored']
    with conn, conn.cursor() as c:
        c.execute('SELECT sha256,"mime-type" FROM post WHERE id=%s FOR UPDATE', (pid,))
        current = c.fetchone()
        if not current or bytes(current[0]) != expected or current[1] != mime:
            raise ValueError(f'post {pid}: identity changed during encode')
        c.execute("SELECT recipe FROM post_rendition WHERE post_id=%s AND kind='view'", (pid,))
        have = c.fetchone()
        if have and (have[0] or '').startswith(MOVING):     # a still view is replaced; a moving one kept
            result = {'post_id': pid, 'action': 'concurrent_view_preserved'}
        else:
            obj, ref = renditions.attach_params(pid, 'view', stored, video_view.RECIPE)
            c.execute(renditions.psycopg(renditions.UPSERT_OBJECT), obj)
            c.execute(renditions.psycopg(renditions.ATTACH), ref)
            c.execute('UPDATE post SET version=version+1 WHERE id=%s', (pid,))
            result = {'post_id': pid, 'action': 'attached', 'original_sha256': expected.hex(),
                      'view_sha256': stored.sha256.hex(), 'view_bytes': stored.byte_size,
                      'width': stored.width, 'height': stored.height}
    yield result


def main():
    import psycopg2
    install_api_key_opener()
    ap = argparse.ArgumentParser(description=__doc__)
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument('--pool', type=int)
    which.add_argument('--all-missing', action='store_true', help='every shown video without a moving view (#309)')
    which.add_argument('--post-ids-file', help='make views for exactly these posts: one post id per line')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--limit', type=int, help='with --all-missing: at most this many posts')
    ap.add_argument('--jobs', type=int, default=1, help='encodes at once (at most 2, #309)')
    ap.add_argument('--api', default='http://127.0.0.1:8001/api/build',
                    help='a cheap kura-api route; the run stops when it answers slower than --max-api-ms')
    ap.add_argument('--max-api-ms', type=float, default=40.0)
    a = ap.parse_args()
    if a.jobs > 2:
        ap.error('--jobs is at most 2')
    guard = None
    if a.apply and (a.all_missing or a.post_ids_file):
        def guard():
            ms = api_ms(a.api)
            return f'kura-api answered in {ms:.0f} ms (over {a.max_api_ms:.0f})' if ms > a.max_api_ms else None
    post_ids = None
    if a.post_ids_file:
        post_ids = [int(x) for x in Path(a.post_ids_file).read_text().split()]
        if not post_ids:
            ap.error('--post-ids-file: no post ids')
    url = os.environ['DATABASE_URL'].replace('postgresql+asyncpg://', 'postgresql://')
    conn = psycopg2.connect(url)
    try:
        for result in run(conn, None if a.all_missing else a.pool, a.apply, a.limit, a.jobs, guard, post_ids):
            print(json.dumps(result), flush=True)
    finally:
        conn.close()

if __name__ == '__main__': main()
