"""Display membership and totals do not share the large tagging row's lifecycle."""
from pathlib import Path
from sqlalchemy import BigInteger, Boolean, Column, Integer, MetaData, String, Table, text

SCHEMA=Path(__file__).with_name('post_listing_v1.sql')
# Replica gets its row shape before publication changes; origin-only triggers
# maintain it on the canonical writer. Subscriber applies the published rows.
_statements=SCHEMA.read_text().split('-- statement-break')
REPLICA_DDL=';\n'.join(s.strip().rstrip(';') for s in (_statements[0],_statements[3],_statements[4]))+';'


# Visibility lives on the listing row (0218, #150): hidden_only (every pool of the post is hidden) and
# hidden_by_tag (a tag whose tag_policy hides it from listings) are kept by triggers when their inputs change.
# Reads never rebuild them. Totals are counted from the partial index of visible rows (~30 ms for 1.36 M rows); a
# shared counter row would make independent post writers wait on one lock.
VISIBILITY_SCHEMA=Path(__file__).with_name('post_listing_v2.sql')
_visibility=VISIBILITY_SCHEMA.read_text().split('-- statement-break')
# The replica needs the row shape of the published tables only: the two columns and tag_policy.
VISIBILITY_REPLICA_DDL=';\n'.join(s.strip().rstrip(';') for s in _visibility[:2])+';'

# Archived originals (0229): a censored twin kept but not listed, kept by triggers on post_archive and the
# archive_censored_twins switch, read like the two flags above.
ARCHIVE_SCHEMA=Path(__file__).with_name('post_listing_v3.sql')
ARCHIVE_REPLICA_DDL=ARCHIVE_SCHEMA.read_text().split('-- statement-break')[0].strip()

listing=Table('post_listing', MetaData(), Column('post_id', Integer, primary_key=True), Column('safety', String),
              Column('file_size', BigInteger), Column('hidden_only', Boolean), Column('hidden_by_tag', Boolean),
              Column('archived', Boolean), schema='public')


async def totals(db,safe=False):
    """Visible posts and their size, from the partial indexes of visible rows (index-only)."""
    result=(await db.execute(text("""SELECT count(*) AS count,coalesce(sum(file_size),0) AS bytes
      FROM public.post_listing WHERE NOT hidden_only AND NOT hidden_by_tag AND NOT archived"""+(" AND safety='safe'" if safe else '')))).one()
    return int(result.count),int(result.bytes)


async def rebuild(db):
    # Lock the owning rows before the projection. Existing writers finish first;
    # subsequent inserts/attribute updates wait and cannot be lost during seed.
    await db.execute(text("SET LOCAL lock_timeout='2s'"))
    await db.execute(text("SET LOCAL statement_timeout='30s'"))
    await db.execute(text('LOCK TABLE public.post IN SHARE MODE'))
    await db.execute(text('TRUNCATE public.post_listing'))
    result=await db.execute(text("INSERT INTO public.post_listing SELECT id,safety,file_size FROM public.post WHERE status='ok'"))
    return {'rows':result.rowcount}


# ── totals without the scan on every request (kuralead 2026-12-04: /api/posts spent 64–68 ms of its 84–93 ms here) ──
# One scan (both the full and the safe totals) is shared by every API worker through STATE and redone in the
# background at most every TOTALS_MAX_AGE_S; no request waits for it after the first. The listing's own change counter
# (pg_stat n_tup_ins/upd/del of post_listing, ~0.1 ms, flushed by PostgreSQL within about a second of a commit) says
# whether anything changed since the snapshot: then the answer is marked approximate (the grid shows 「約」) and a
# refresh starts at once, so an owner's own delete or upload is counted again within a second or two.
import asyncio as _asyncio
import fcntl as _fcntl
import json as _json
import os as _os
import time as _time

TOTALS_MAX_AGE_S = 30
TOTALS_STATE = Path(_os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'kura' / 'post-listing-totals.json'
_TOTALS_SQL = text("""SELECT count(*) AS n, coalesce(sum(file_size),0) AS bytes,
       count(*) FILTER (WHERE safety='safe') AS safe_n, coalesce(sum(file_size) FILTER (WHERE safety='safe'),0) AS safe_bytes
  FROM public.post_listing WHERE NOT hidden_only AND NOT hidden_by_tag AND NOT archived""")
_CHANGES_SQL = text("""SELECT coalesce(n_tup_ins+n_tup_upd+n_tup_del,0) FROM pg_stat_all_tables
  WHERE schemaname='public' AND relname='post_listing'""")
_totals_task: dict = {'task': None}


def _read_totals(path):
    try:
        return _json.loads(path.read_text())
    except (OSError, ValueError):
        return None


async def _scan_totals(db):
    changes = (await db.execute(_CHANGES_SQL)).scalar() or 0     # before the scan: a change during it marks it stale
    r = (await db.execute(_TOTALS_SQL)).one()
    return {'n': int(r.n), 'bytes': int(r.bytes), 'safe_n': int(r.safe_n), 'safe_bytes': int(r.safe_bytes),
            'changes': int(changes), 'written_at': _time.time()}


async def _refresh_totals(session_factory, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'a') as lock:
        try:
            _fcntl.flock(lock, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            return
        async with session_factory() as db:
            value = await _scan_totals(db)
        tmp = path.with_suffix(f'.{_os.getpid()}.tmp')
        tmp.write_text(_json.dumps(value))
        _os.replace(tmp, path)


async def totals_cached(db, safe=False, *, session_factory=None, path=None):
    """(count, bytes, approximate). Exact (False) when nothing changed since the shared snapshot; otherwise the
    snapshot's numbers, marked approximate, and a background refresh is started. No snapshot yet: counted now."""
    path = path or TOTALS_STATE
    value = _read_totals(path)
    changes = (await db.execute(_CHANGES_SQL)).scalar() or 0
    if value is None:
        value = await _scan_totals(db)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f'.{_os.getpid()}.tmp'); tmp.write_text(_json.dumps(value)); _os.replace(tmp, path)
        except OSError:
            pass
    moved = int(changes) != value['changes']
    if (moved or _time.time() - value['written_at'] > TOTALS_MAX_AGE_S) and session_factory is not None \
            and (_totals_task['task'] is None or _totals_task['task'].done()):
        _totals_task['task'] = _asyncio.create_task(_refresh_totals(session_factory, path))
    n, b = (value['safe_n'], value['safe_bytes']) if safe else (value['n'], value['bytes'])
    return n, b, moved


# ── search totals the same way (kuralead 2026-12-05: /api/posts?query=1girl spent 771 ms of 850 counting) ──────────
# The single-tag fast path (posts._fast_total_single_tag) stands aside whenever any pool is hidden, which is always on
# primary, and the full count of a large tag is a scan of its posts. A search's total is kept like the listing's: one
# snapshot per (query, safe) shared by the API workers, exact while none of the tables a search reads has changed
# since, otherwise the snapshot's numbers marked approximate (「約」) with a refresh started at once in the background.
# The first search of a query counts in the request, as before. A search whose count took under QUERY_SLOW_MS (a pool
# page, a small tag) is counted exactly on every request instead: the tagger's writes move the counter all the time,
# and 「約」 on a count that costs a few ms would be a loss.
QUERY_SLOW_MS = 50
QUERY_TOTALS_DIR = TOTALS_STATE.parent / 'post-listing-query-totals'
QUERY_TOTALS_KEEP = 256
_SEARCH_TABLES = ('post_listing', 'post', 'post_tag', 'tag', 'tag_name', 'tag_implication', 'pool', 'pool_post',
                  'tag_policy')
_SEARCH_CHANGES_SQL = text("""SELECT coalesce(sum(n_tup_ins+n_tup_upd+n_tup_del),0) FROM pg_stat_all_tables
  WHERE schemaname='public' AND relname = ANY(:tables)""").bindparams(tables=list(_SEARCH_TABLES))
_query_tasks: dict = {}


def _query_path(directory, query, safe):
    import hashlib
    return directory / (hashlib.sha256(_json.dumps([query, bool(safe)]).encode()).hexdigest()[:32] + '.json')


async def _scan_query(db, count):
    changes = (await db.execute(_SEARCH_CHANGES_SQL)).scalar() or 0
    t0 = _time.perf_counter()
    n, b = await count(db)
    return {'n': int(n), 'bytes': int(b), 'changes': int(changes), 'written_at': _time.time(),
            'ms': round((_time.perf_counter() - t0) * 1000, 1)}


def _write_query(path, value):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f'.{_os.getpid()}.tmp'); tmp.write_text(_json.dumps(value)); _os.replace(tmp, path)
        files = sorted(path.parent.glob('*.json'), key=lambda p: p.stat().st_mtime)
        for old in files[:-QUERY_TOTALS_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


async def _refresh_query(session_factory, path, count):
    with open(path.with_suffix('.lock'), 'a') as lock:
        try:
            _fcntl.flock(lock, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            return
        async with session_factory() as db:
            value = await _scan_query(db, count)
        _write_query(path, value)
    path.with_suffix('.lock').unlink(missing_ok=True)


async def query_totals_cached(db, query, safe, count, *, session_factory=None, directory=None):
    """(count, bytes, approximate) of a search. `count(db)` returns (count, bytes) for it; it runs in the request only
    when there is no snapshot yet, otherwise in a background refresh with its own session."""
    path = _query_path(directory or QUERY_TOTALS_DIR, query, safe)
    value = _read_totals(path)
    changes = (await db.execute(_SEARCH_CHANGES_SQL)).scalar() or 0
    if value is None or value.get('ms', 0) < QUERY_SLOW_MS:
        fresh = await _scan_query(db, count)
        if value is None or fresh['ms'] >= QUERY_SLOW_MS:      # a cheap search is not rewritten on every request
            _write_query(path, fresh)
        return fresh['n'], fresh['bytes'], False
    moved = int(changes) != value['changes']
    task = _query_tasks.get(path)
    if (moved or _time.time() - value['written_at'] > TOTALS_MAX_AGE_S) and session_factory is not None \
            and (task is None or task.done()):
        _query_tasks[path] = _asyncio.create_task(_refresh_query(session_factory, path, count))
        for k in [k for k, t in _query_tasks.items() if t.done()]:
            del _query_tasks[k]
    return value['n'], value['bytes'], moved
