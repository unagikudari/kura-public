"""Interrupted remote learning attempts are concluded and the next job resumes (2026-11-29).

smegma (event 8215) stopped at 9,308/12,499 features when its unit hit RuntimeMaxSec; the cycle
never resumes a started stage in place, and the failed unit made every retry end with "remote
job stopped without result" (11 failures). Now: the attempt is recognised as interrupted, the
next job is offered its verified features, and its deadline follows the measured rate.
"""
import json
from pathlib import Path

import pytest

from tagger import dedicated_protocol as p
from tagger import remote_learning as remote

WORKER = dict(host='nodeb', root='/jobs', python='/venv/python', device='cuda', threads=4,
              memory_bytes=12 * 1024**3, runtime_s=7200, min_free_ram_bytes=5 * 1024**3, gpu_fraction=.35)
JOURNAL = "\n".join([
    "1700000000.000000 nodeb python[11]:   dedicated frozen media contract 2/12499",  # an earlier run
    "1700009000.000000 nodeb python[42]:   dedicated frozen media contract 9000/12499",
    "1700009050.000000 nodeb python[42]:   dedicated frozen media contract 9100/12499",
    "1700009154.000000 nodeb python[42]:   dedicated frozen media contract 9308/12499",
    "1700009155.000000 nodeb systemd[1]: kura-learning-x.service: Failed with result 'timeout'.",
])


def fake_ssh(listing, active='inactive', journal=JOURNAL, calls=None):
    def ssh(worker, args, **kw):
        if calls is not None:
            calls.append(args)
        if args[0] == 'ls':
            return "\n".join(listing)
        if args[0] == 'systemctl' and args[2] == 'show':
            return f"ActiveState={active}\nResult=timeout"
        if args[0] == 'journalctl':
            return journal
        return ''
    return ssh


def test_progress_is_read_from_the_last_invocation():
    done, total, rate = remote.extraction_progress(JOURNAL)
    assert (done, total) == (9308, 12499)
    assert rate == pytest.approx(154 / 308)


def test_a_started_stage_without_its_output_on_a_stopped_unit_is_interrupted(monkeypatch):
    monkeypatch.setattr(remote, 'ssh', fake_ssh(['cycle-plan.json', 'measure-started.json', 'features']))
    info = remote.interruption(WORKER, Path('/jobs/k'), 'kura-learning-k')
    assert info['stage'] == 'measure' and info['unit_result'] == 'timeout'
    assert (info['features_done'], info['features_total']) == (9308, 12499)


@pytest.mark.parametrize('listing,active', [
    (['measure-started.json'], 'active'),                    # still running: not over
    (['measure-started.json', 'result.json'], 'inactive'),   # measure finished
    (['cycle-plan.json'], 'inactive'),                       # nothing started: relaunchable
])
def test_not_interrupted(monkeypatch, listing, active):
    monkeypatch.setattr(remote, 'ssh', fake_ssh(listing, active))
    assert remote.interruption(WORKER, Path('/jobs/k'), 'u') is None


def test_qualification_interrupted_after_measure_finished(monkeypatch):
    monkeypatch.setattr(remote, 'ssh', fake_ssh(
        ['measure-started.json', 'result.json', 'qualification-started.json'], journal=''))
    info = remote.interruption(WORKER, Path('/jobs/k'), 'u')
    assert info['stage'] == 'qualification' and info['features_done'] is None


def test_an_attempt_without_progress_beyond_its_seed_is_not_concluded_again(monkeypatch):
    monkeypatch.setattr(remote, 'ssh', fake_ssh(['measure-started.json']))
    assert remote.interruption(WORKER, Path('/jobs/k'), 'u', predecessor_done=9308) is None
    assert remote.interruption(WORKER, Path('/jobs/k'), 'u', predecessor_done=9000)['features_done'] == 9308


def test_deadline_follows_the_measured_rate_within_the_caps():
    previous = dict(features_done=9308, seconds_per_image=0.65)
    # base 7200 + (12499-9308)*0.65*1.25 = 9793 > the image-count formula? no: 15699 wins
    assert remote.interrupted_runtime_s(7200, 12499, previous, 21600) == 15699
    slow = dict(features_done=1000, seconds_per_image=1.3)
    assert remote.interrupted_runtime_s(7200, 12499, slow, 21600) == 21600
    assert remote.interrupted_runtime_s(7200, 12499, previous, 7200) == 7200   # the lease budget
    assert remote.interrupted_runtime_s(7200, 3000, None, 21600) == 7200


def test_predecessor_is_the_newest_interrupted_attempt_of_the_tag_on_the_worker(tmp_path):
    jobs = tmp_path / 'learning-jobs'
    for name, tag, host, event in [('a', 'smegma', 'nodeb', 8215), ('b', 'smegma', 'nodeb', 8100),
                                   ('c', 'smegma', 'p52', 8300), ('d', 'other', 'nodeb', 8400)]:
        (jobs / name).mkdir(parents=True)
        p.write_once(jobs / name / 'interrupted.json', dict(
            schema='tagger-interrupted-attempt/1', tag=tag, host=host, event=event, features_done=1))
    (jobs / 'new').mkdir()
    assert remote.predecessor('smegma', 'nodeb', jobs / 'new')['event'] == 8215
    assert remote.predecessor('smegma', 'nodeb', jobs / 'a')['event'] == 8100


def test_probe_concludes_an_event_in_back_off_once(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    root = remote.job_root('smegma', 8215)
    root.mkdir(parents=True)
    p.write_once(root / 'inputs.json', {'schema': 'tagger-dispatch-inputs/1', 'worker': WORKER})
    p.write_once(root / 'dispatch-intent.json', {'schema': 'tagger-dispatch-intent/1', 'job_sha256': 'j',
                                                 'unit': 'kura-learning-' + root.name})
    calls = []
    ssh = fake_ssh(['measure-started.json'], calls=calls)

    def with_receipt(worker, args, **kw):
        if args[0] == 'cat':
            return json.dumps({'outcome': 'refused', 'reason': 'ProtocolError'})
        return ssh(worker, args, **kw)
    monkeypatch.setattr(remote, 'ssh', with_receipt)
    info = remote.probe_interrupted('smegma', 8215)
    assert info['features_done'] == 9308 and info['receipt_reason'] == 'ProtocolError'
    assert ['systemctl', '--user', 'reset-failed', 'kura-learning-' + root.name] in calls
    assert p.read_verified(root / 'interrupted.json')['event'] == 8215
    calls.clear()
    assert remote.probe_interrupted('smegma', 8215)['event'] == 8215 and not calls  # recorded, no ssh


def test_probe_is_throttled_and_ignores_jobs_never_launched(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setattr(remote, 'ssh', lambda *a, **k: pytest.fail('no ssh expected'))
    assert remote.probe_interrupted('smegma', 1) is None          # no job at all
    root = remote.job_root('smegma', 2)
    root.mkdir(parents=True)
    assert remote.probe_interrupted('smegma', 2) is None          # never launched
    (root / 'dispatch-intent.json').write_text('{}')
    (root / 'interruption-probe').touch()
    assert remote.probe_interrupted('smegma', 2) is None          # probed within the hour


def test_seed_offers_only_matching_identity_and_requested_images(tmp_path, monkeypatch):
    torch = pytest.importorskip('torch')
    from tagger import feature_contract as fc
    ident = {'backbone_sha256': 'b', 'preprocessing': 'p'}
    torch.save({'identity': ident, 'inputs': {1: 'h1', 2: 'h2', 3: 'h3'},
                'features': {1: torch.ones(2), 2: torch.zeros(2)}}, tmp_path / 'k.pt')
    monkeypatch.setenv(fc.SEED_ENV, str(tmp_path))
    cache = fc._seeded(torch, 'k', ident, [1, 3, 9])
    assert cache['inputs'] == {1: 'h1'} and set(cache['features']) == {1}   # 3 has no feature, 2 not asked
    assert fc._seeded(torch, 'k', dict(ident, backbone_sha256='other'), [1])['features'] == {}
    assert fc._seeded(torch, 'missing', ident, [1])['features'] == {}
    monkeypatch.delenv(fc.SEED_ENV)
    assert fc._seeded(torch, 'k', ident, [1])['features'] == {}


def test_repeated_failures_are_named_on_the_dashboard_and_fleet_health():
    from api.tagger_core.dashboard_actions import learning_rows
    from api.services.lifecycle_health import render
    rows = learning_rows([], [dict(tag='smegma', state='retry', retry_after='2026-11-30T13:47:56+09:00',
                                   since=None, failures=11)], [], [], [])
    assert rows[0]['reason'] == '11 回続けて失敗（11/30 13:47 に再試行）' and rows[0]['attempts'] == 11
    once = learning_rows([], [dict(tag='x', state='retry', retry_after=None, since=None, failures=1)], [], [], [])
    assert once[0]['reason'] == '再試行待ち'
    report = {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
              "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
              "checkout_lag": {"state": "current", "nodes": []},
              "repeated_failures": [dict(tag='smegma', event_id=8215, state='retry_wait', failure_count=11,
                                         reason='child_failed', retry_after='2026-11-30', updated_at=None)]}
    html = render(report, str)
    assert '1 件の学習が 3 回以上続けて失敗しています' in html and 'smegma' in html and '11 回' in html
