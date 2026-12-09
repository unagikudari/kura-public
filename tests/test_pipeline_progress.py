"""Unattended failures and historical observations must never look successful."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.services import tagger_progress as progress
from api.tagger_core import gt_sync


from tagger import vnext_runner
@pytest.mark.parametrize('summary,code', [
    ({'_global': {'negatives_synced': 12}}, 0),
    ({'_global': {'error': 'database unavailable'}}, 1),
    ({'_global': {}, 'x:pool1': {'human_positive': 5}, 'y:pool2': {'error': ''}}, 1),
])
def test_sync_failure_stops_following_cycle_stages(monkeypatch, tmp_path, summary, code):
    # main() records its status: never into the real state directory (12-06 a run wrote 'failed: y:pool2' into the live
    # gt-sync-status.json, and the next learning pass would have skipped qualification on it — #320)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setattr(gt_sync, 'run_sync', AsyncMock(return_value=summary))
    assert gt_sync.main() == code


@pytest.mark.parametrize('mode,code', [('missing', 1), ('exception', 1), ('bad_exit', 1), ('hold', 75)])
def test_gate_fault_is_not_idle_success_and_never_measures(monkeypatch, tmp_path, mode, code):
    """A named GPU gate that is missing, fails or says hold stops the measurement
    before anything is read or measured; it is never an idle success."""
    gate = tmp_path / 'gate.py'
    if mode != 'missing':
        gate.touch()
    monkeypatch.setattr(vnext_runner, 'GPU_GATE', str(gate))
    monkeypatch.setattr(vnext_runner, 'KURA_API', 'http://192.0.2.1:1/api')
    def run(*args, **kwargs):
        if mode == 'exception':
            raise TimeoutError()
        return SimpleNamespace(returncode=75 if mode == 'hold' else 2)
    monkeypatch.setattr(vnext_runner.subprocess, 'run', run)
    def forbidden(*args, **kwargs):
        pytest.fail('failed admission must not measure')
    monkeypatch.setattr(vnext_runner, 'process_task', forbidden)
    monkeypatch.setattr('sys.argv', ['vnext_runner', '--tag', 'x', '--event', '1'])
    assert vnext_runner.main() == code


def test_no_gate_named_admits(monkeypatch):
    """One install has no GPU to share: without KURA_GPU_GATE the measurement runs."""
    monkeypatch.setattr(vnext_runner, 'GPU_GATE', '')
    assert vnext_runner.gpu_admits() == (True, 'no_gate')


NOW = datetime(2026, 9, 14, tzinfo=timezone.utc)


def snapshot(age=0):
    """The last tick's decisions as tagger_progress.read_state hands them to observe() (0266)."""
    return {'generated_at': (NOW - timedelta(seconds=age)).isoformat(),
            'tags': {'smegma': {'disposition': 'hold', 'reason': 'downstream_saturated',
                                'backlog': 10, 'backlog_max': 10}}}


@pytest.mark.parametrize('age,state', [(0, 'current'), (1920, 'current'), (1921, 'stale'), (-61, 'invalid')])
def test_snapshot_freshness(age, state):
    assert progress.observe(snapshot(age), now=NOW)['observation_state'] == state


@pytest.mark.parametrize('body', ['{', '{}', '{"generated_at":"2026-09-14", "tags":{}}',
                                 '{"generated_at":"2026-09-14T00:00:00Z", "tags":{"x":null}}'])
def test_bad_snapshot_cannot_report_current(body):
    try:
        doc = json.loads(body)
    except ValueError:
        doc = body
    got = progress.observe(doc, now=NOW)
    assert got['observation_state'] == 'invalid' and got['tags'] == {}


def test_missing_snapshot():
    assert progress.observe(None)['observation_state'] == 'missing'


def test_invalid_count_cannot_reach_html_metadata():
    doc = snapshot()
    doc['min_gt_negative'] = '<script>bad()</script>'
    got = progress.observe(doc, now=NOW)
    assert got['observation_state'] == 'invalid' and got['min_gt_negative'] is None


@pytest.mark.parametrize('control,current', [(None, False), ({'paused': True, 'halt_reason': 'operator'}, False),
                                           ({'paused': False, 'halt_reason': None}, True)])
def test_live_pause_overrides_fresh_snapshot(monkeypatch, control, current):
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: control))
    db = SimpleNamespace(execute=AsyncMock(return_value=result))
    monkeypatch.setattr(progress, 'read_state', AsyncMock(return_value=progress.observe(snapshot(), now=NOW)))
    got = asyncio.run(progress.progress(db, now=NOW))
    assert got['current'] is current
    assert got['execution_state'] == 'unobserved'
    assert got['scope'] == 'automatic_reconciler' and not got['includes_dedicated_jobs']
    assert 'smegma' in got['tags']  # historical evidence is retained, not relabelled


def test_all_dispositions_have_explanations():
    assert '10/10' in progress.describe_decision({'disposition': 'hold', 'reason': 'downstream_saturated', 'backlog': 10, 'backlog_max': 10})
    for disposition in ['decision_defer', 'dispatch_failed', 'new_kind']:
        assert 'new_reason' in progress.describe_decision({'disposition': disposition, 'reason': 'new_reason'})
    assert '実行未確認' in progress.describe_decision({'disposition': 'in_flight'})


@pytest.mark.parametrize('paused,age,notice', [
    (True, 0, '自動処理停止: operator'),
    (False, 1921, '自動学習の状態: 更新が古い'),
])
def test_dashboard_keeps_snapshot_only_tags_when_not_current(monkeypatch, tmp_path, paused, age, notice):
    from collections import defaultdict
    from api.routers.pools import tagger_dashboard
    from api.services import tagger_situation
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'run'))   # the tag table's cache file (#108) stays here

    # No tag exists in any database result. Only the historical snapshot knows it.
    class EmptyResult:
        def scalars(self): return self
        def __iter__(self): return iter(())
        def mappings(self): return self
        def all(self): return []
        def first(self): return None
        def scalar(self): return 0
        def scalar_one(self): return 0
        def one(self): return defaultdict(int)

    db = SimpleNamespace(execute=AsyncMock(return_value=EmptyResult()))
    control_db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        mappings=lambda: SimpleNamespace(one_or_none=lambda: {'paused': paused, 'halt_reason': 'operator'}))))
    monkeypatch.setattr(progress, 'read_state', AsyncMock(return_value=progress.observe(snapshot(age), now=NOW)))
    observed = asyncio.run(progress.progress(control_db, now=NOW))
    monkeypatch.setattr(progress, 'progress', AsyncMock(return_value=observed))
    monkeypatch.setattr(tagger_situation, 'sweep_coverage', AsyncMock(return_value={
        'processed': 0, 'total_posts': 0, 'pct': 0, 'remaining': 0}))
    monkeypatch.setattr(tagger_situation, 'queue_state', AsyncMock(return_value={'queued': 0}))
    monkeypatch.setattr(tagger_situation, 'character_coverage', AsyncMock(return_value={
        'covered': 0, 'total_posts': 0, 'applied_24h': {}, 'pixai_hosts': []}))
    response = asyncio.run(tagger_dashboard(raw=True, db=db))
    html = response.body.decode()
    import re
    # Where the time went, per section (#152): every section is named, all of it adds up.
    timing = dict(part.split(';dur=') for part in response.headers['server-timing'].split(', '))
    assert {'tagger_config', 'unified_table', 'held', 'html'} <= set(timing) and all(float(v) >= 0 for v in timing.values())
    # #152: the frame answers without the tag table and the lifecycle panel; part=tags brings the rows
    # and the overview built from them, which the frame's loader puts in place.
    frame = asyncio.run(tagger_dashboard(raw=True, db=db, part='frame')).body.decode()
    assert "data-tag='smegma'" not in frame and 'data-tagger-part=overview' in frame
    assert 'data-tagger-part=lifecycle' in frame and "part('tags')" in frame and 'id=tb' in frame
    assert 'data-tagger-category=overview' in frame   # the embedding page's "loaded" check
    tags = asyncio.run(tagger_dashboard(raw=True, db=db, part='tags')).body.decode()
    assert tags.startswith('<template data-part=overview>') and "data-tag='smegma'" in tags
    assert re.search(r'<template data-part=count>\d+</template>$', tags) and '<!doctype' not in tags
    assert 'experiment-observation' not in tags   # the strip stays in the frame (the parent refreshes it there)
    # #94: the same rows as JSON for the dashboards' DataTable — the values to sort on and the very cells above
    import json as _json
    tj = _json.loads(asyncio.run(tagger_dashboard(raw=True, db=db, part='tags', format='json')).body)
    smeg = next(r for r in tj['rows'] if r['tag'] == 'smegma')
    assert tj['count'] == len(tj['rows']) and set(smeg['html']) == {'state', 'reap', 'eval', 'rounds', 'drive'}
    assert notice in smeg['html']['drive'] and smeg['group'] in {g['key'] for g in tj['groups']}
    assert smeg['group_label'] and isinstance(smeg['st'], list) and tj['css']
    assert 'overview_html' in tj and 'lifecycle_html' in tj   # 概要's 詳細 without the iframe (#94)
    # #94 step 3: 自動化・保留中・処理実績 as values for the dashboards' build
    ops = _json.loads(asyncio.run(tagger_dashboard(raw=True, db=db, part='frame', format='json')).body)
    assert set(ops) == {'automation', 'held', 'activity', 'settings', 'deploy_html', 'experiment_html'}
    assert isinstance(ops['settings'], list) and '配備構成の内訳' in ops['deploy_html']
    assert {'sweep_pct', 'remaining', 'pending', 'done_1h', 'reap_24h', 'reap_tags', 'character'} <= set(ops['automation'])
    assert isinstance(ops['held'], list) and isinstance(ops['activity'], list)
    import re
    row = next(r for r in re.findall(r'<tr\b[^>]*>.*?</tr>', html, re.S) if "data-tag='smegma'" in r)
    assert notice in row
    assert '10/10' not in row  # old decision is not advertised as current
    assert '＋正例 あと' not in row


def test_the_tag_table_json_is_served_from_its_file_and_rebuilt_when_stale(monkeypatch, tmp_path):
    """#108: the file answers at once; older than TAGS_CACHE_FRESH_S it still answers and asks for one rebuild;
    no file -> None (the request builds it); the name carries the build so new code never reads an old shape."""
    import os, time
    from api.routers import pools
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    asked = []
    monkeypatch.setattr(pools, '_tags_cache_refresh_soon', lambda path: asked.append(path))
    assert pools._tags_cache_serve() is None
    pools._tags_cache_write('{"rows": []}')
    path = pools._tags_cache_path()
    from api import build_info
    assert build_info.COMMIT[:12] in path.name
    stale = path.parent / 'tags-0123456789ab.json'; stale.write_text('{}')
    pools._tags_cache_write('{"rows": []}')
    assert not stale.exists()                      # an earlier build's answer goes when this one is written
    r = pools._tags_cache_serve()
    assert r.body == b'{"rows": []}' and int(r.headers['x-kura-cache-age']) <= 1 and asked == []
    old = time.time() - pools.TAGS_CACHE_FRESH_S - 5
    os.utime(path, (old, old))
    r = pools._tags_cache_serve()
    assert r.body == b'{"rows": []}' and asked == [path]


def test_a_threshold_change_names_who_made_it_and_answers_json(monkeypatch):
    """#94 step 4: the settings table posts with the signed-in user's token; the change says who, and a JSON caller
    gets JSON instead of the frame's redirect."""
    from starlette.requests import Request
    from api.routers import pools
    from api.tagger_core import config
    seen = {}

    async def fake_set(db, key, value, updated_by):
        seen.update(key=key, value=value, by=updated_by)
    monkeypatch.setattr(config, 'set_config', fake_set)
    key = next(iter(config.DEFAULTS))

    def req(accept):
        scope = {'type': 'http', 'method': 'POST', 'path': '/api/tagger-config', 'headers': [(b'accept', accept.encode())],
                 'state': {'kura_authenticated_user': SimpleNamespace(name='kura-cc-web')}}
        return Request(scope)
    out = asyncio.run(pools.set_tagger_config(req('application/json'), key=key, value=0.5, db=None))
    assert out == {'key': key, 'value': 0.5, 'updated_by': 'kura-cc-web (tagger-dashboard)'} and seen['by'] == out['updated_by']
    redirect = asyncio.run(pools.set_tagger_config(req('text/html'), key=key, value=0.5, db=None))
    assert redirect.status_code == 303


def test_the_dashboard_json_writes_numerics_as_numbers():
    import json
    from decimal import Decimal
    from datetime import datetime, timezone
    from api.routers.pools import _json_default
    out = json.loads(json.dumps({"a": Decimal("1E+4"), "b": Decimal("0.85"), "t": datetime(2026, 12, 5, tzinfo=timezone.utc)},
                                default=_json_default))
    assert out == {"a": 10000, "b": 0.85, "t": "2026-12-05T00:00:00+00:00"}
