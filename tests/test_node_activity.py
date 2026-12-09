"""Node activity (owner 2026-12-03): images per minute per node in 5-minute steps and the state now — a node that
reports but tags nothing (tonight's trainer, yielding behind the judge) is 'stopped' and red, with since when."""
from datetime import datetime, timedelta, timezone

from api.services.node_activity import shape

NOW = datetime(2026, 12, 3, 14, 0, 30, tzinfo=timezone.utc)


def node(host, liveness='active'):
    return dict(host=host, description=host + ' role', release_id=15, verified=True,
                reported_at=NOW - timedelta(minutes=1), liveness=liveness)


def at(minutes_ago, host, n):
    t = NOW - timedelta(minutes=minutes_ago)
    return dict(host=host, bucket=int(t.timestamp()) // 300, images=n, last_at=t)


def test_states_series_and_since():
    rows = ([at(m, 'primary', 100) for m in range(0, 24 * 60, 5)]                       # steady 20/min
            + [at(m, 'trainer', 100) for m in range(180, 24 * 60, 5)]              # nothing for the last 3 h
            + [at(0, 'nodeb', 10)] + [at(m, 'nodeb', 100) for m in range(20, 600, 5)]  # far under its own pace now
            + [at(3, 'ghost', 5)])
    out = shape([node('primary'), node('trainer'), node('nodeb'), node('nodec', 'dead'), node('desk', 'missing')], rows, NOW)
    by = {n['host']: n for n in out['nodes']}
    assert len(out['starts']) == 288 and all(len(n['series']) == 288 for n in out['nodes'])
    assert by['primary']['state'] == 'working' and by['primary']['per_min_now'] == 20.0 and by['primary']['images_window'] == 28800
    p = by['trainer']
    assert p['state'] == 'stopped' and p['per_min_now'] == 0
    assert datetime.fromisoformat(p['idle_from']) <= NOW - timedelta(minutes=175)      # stopped about 3 h ago
    assert datetime.fromisoformat(p['idle_from']) > NOW - timedelta(minutes=190)
    assert by['nodeb']['state'] == 'slow' and 19 < by['nodeb']['per_min_pace'] <= 20
    assert by['nodec']['state'] == 'silent' and by['nodec']['idle_all_window']
    assert by['desk']['state'] == 'missing'
    assert by['ghost']['liveness'] == 'unexpected'                                      # reports images, not registered
    assert [n['host'] for n in out['nodes']][:2] == ['nodec', 'trainer']               # the red ones first


def test_the_query_runs_on_the_real_schema():
    """The window is found from the primary key and only that id range is read; rows outside it and human edits are
    not counted."""
    import asyncio, subprocess, sys
    from pathlib import Path
    from urllib.parse import urlsplit, parse_qs
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    sys.path.insert(0, str(Path(__file__).parent))
    from full_schema import cluster, load
    from api.services import node_activity
    with cluster() as c:
        u = load(*c); v = urlsplit(u); q = parse_qs(v.query)
        sql = """INSERT INTO post(id,creation_time,safety,type,checksum,"mime-type",version,status) VALUES (1,now(),'safe','image','x','image/png',1,'ok');
          INSERT INTO tagger_expected_worker(host,profile,description) VALUES ('primary','full','canonical'),('trainer','wd14','gpu');
          INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,host,created_at) VALUES
            (1,'script','w','auto_tag','trainer', now() - interval '30 hours');
          INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,host,created_at)
            SELECT 1,'script','w','auto_tag','primary', now() - ((59 - g) || ' minutes')::interval FROM generate_series(0, 59) g;
          INSERT INTO post_tag_audit(post_id,actor_type,actor_id,source,host,created_at) VALUES
            (1,'human','owner','manual',NULL, now());"""
        subprocess.run(['/usr/lib/postgresql/18/bin/psql', '-h', q['host'][0], '-p', q['port'][0], '-U', 'postgres', '-d',
                        v.path.lstrip('/'), '-XAtq', '-v', 'ON_ERROR_STOP=1', '-c', sql], check=True, capture_output=True)

        async def go():
            engine = create_async_engine(u); s = async_sessionmaker(engine, expire_on_commit=False)
            try:
                async with s() as db:
                    async with db.begin():
                        return await node_activity.read(db)
            finally:
                await engine.dispose()
        out = asyncio.run(go())
    by = {n['host']: n for n in out['nodes']}
    assert by['primary']['images_window'] == 60 and 0.7 <= by['primary']['per_min_now'] <= 1.0   # the current step is partly over
    assert by['trainer']['images_window'] == 0 and by['trainer']['state'] == 'missing'


def test_requests_never_wait_and_one_refresh_serves_every_worker(tmp_path, monkeypatch):
    """No request waits for the scan (the 40 ms target): before the first answer the API says warming; one refresh
    writes the shared file under a lock, and every worker reads that file."""
    import asyncio, time as _time
    from api.services import node_activity as na
    scans = []

    async def fake_read(db):
        scans.append(1); await asyncio.sleep(0.05)
        return {"nodes": [{"host": "primary"}], "hours": 24}
    monkeypatch.setattr(na, "read", fake_read)

    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        def begin(self): return self
    path = tmp_path / "node-activity.json"

    async def go():
        t = _time.perf_counter()
        first = await na.cached(Session, path)
        assert first["warming"] and _time.perf_counter() - t < 0.02          # answered at once
        na._task["task"] = None                                              # a second worker, its own process state
        await na.cached(Session, path)                                       # its refresh finds the lock taken
        await asyncio.sleep(0.2)
        assert len(scans) == 1 and path.exists()
        t = _time.perf_counter()
        second = await na.cached(Session, path)
        assert second["nodes"] == [{"host": "primary"}] and _time.perf_counter() - t < 0.02 and "query_ms" in second
        assert len(scans) == 1                                              # fresh: no new scan
    asyncio.run(go())
