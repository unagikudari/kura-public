"""kuralead 2026-11-30: 11 jobs ran out of GPU memory three times on p52 (4 GB). The p52 controller no longer takes
them; another worker moves the old job record aside and prepares its own."""
import json

from tagger import dedicated_protocol as p
from tagger import remote_learning as r


def test_exhausted_host_is_recorded_once_and_read_back(tmp_path):
    assert r.oom_exhausted_hosts(tmp_path) == set()
    r.record_oom_exhausted(tmp_path, "p52")
    r.record_oom_exhausted(tmp_path, "p52")
    assert r.oom_exhausted_hosts(tmp_path) == {"p52"}
    (tmp_path / r.OOM_EXHAUSTED).write_text(json.dumps({"schema": "tagger-oom-exhausted/1", "hosts": ["x"]}))
    assert r.oom_exhausted_hosts(tmp_path) == set()          # unverified record: nothing is excluded


def test_another_worker_moves_the_old_job_aside(tmp_path):
    for name in ("job.json", "received-job-result.json", "launch-attempt-1.json", "oom-1.json", "snapshot.json"):
        (tmp_path / name).write_text("{}")
    r.record_oom_exhausted(tmp_path, "p52")
    assert r.move_job_to(tmp_path, {"host": "p52"}) is False
    assert r.move_job_to(tmp_path, {"host": "nodeb"}, now=lambda: 7) is True
    aside = tmp_path / "moved-7"
    assert sorted(p.name for p in aside.iterdir()) == [
        "job.json", "launch-attempt-1.json", "oom-1.json", "received-job-result.json"]
    assert (tmp_path / "snapshot.json").exists() and not (tmp_path / "job.json").exists()
    assert r.move_job_to(tmp_path, {"host": "nodeb"}) is False   # nothing left to move


def test_no_disk_room_on_the_worker_is_a_wait_not_a_failure():
    import inspect
    src = inspect.getsource(r._dispatch_locked)
    assert "raise NotForThisWorker(f\"{worker['host']} has less than" in src


def test_a_worker_whose_gpu_is_gone_waits(monkeypatch):
    """nodeb 2026-11-30 11:13: its Thunderbolt GPU dropped off; a job sent there would fail and count against the tag."""
    import subprocess
    import pytest
    calls = []

    def fake_ssh(worker, args, *, timeout=60):
        calls.append(args)
        raise subprocess.CalledProcessError(worker["rc"], args)

    monkeypatch.setattr(r, "ssh", fake_ssh)
    with pytest.raises(r.NotForThisWorker, match="nodeb has no GPU now"):
        r.require_device({"host": "nodeb", "python": "py", "device": "cuda", "rc": r.GPU_ABSENT})
    with pytest.raises(subprocess.CalledProcessError):          # anything else is still an error, not a wait
        r.require_device({"host": "nodeb", "python": "py", "device": "cuda", "rc": 1})
    r.require_device({"host": "p", "python": "py", "device": "cpu", "rc": 1})
    assert len(calls) == 2                                       # a CPU worker is not asked


def test_a_job_frozen_to_an_exhausted_worker_is_handed_over_with_its_frozen_gt(tmp_path, monkeypatch):
    """kuralead 2026-12-01: the 12 jobs p52 gave up on stayed `measuring` for good — inputs.json still named p52, so
    every other worker skipped them (other_worker) and dispatch refused the change ('dispatch input changed')."""
    p52 = {"host": "p52", "device": "cuda"}
    trainer = {"host": "trainer", "device": "cuda"}
    monkeypatch.setattr(r, "job_root", lambda tag, event: tmp_path)
    r.p.write_once(tmp_path / "inputs.json", {"schema": "tagger-dispatch-inputs/1", "tag": "t", "event": 5,
                                              "gt": {"g": 1}, "baseline": None, "floor": {"f": 2}, "worker": p52})
    (tmp_path / "job.json").write_text("{}")
    assert r.assigned_worker_matches("t", 5, trainer) is False       # p52 has not given up yet
    r.record_oom_exhausted(tmp_path, "p52")
    assert r.assigned_worker_matches("t", 5, trainer) is True
    assert r.assigned_worker_matches("t", 5, p52) is True              # frozen worker still matches itself …
    assert r.move_job_to(tmp_path, trainer, now=lambda: 9) is True
    assert not (tmp_path / "inputs.json").exists()
    prior = r.moved_inputs(tmp_path)
    assert prior["gt"] == {"g": 1} and prior["floor"] == {"f": 2} and prior["worker"] == p52


def test_the_hand_over_takes_the_old_dispatch_intent_along(tmp_path):
    # nodeb 2026-12-01 20:27: the intent stayed behind, and the new worker's job was refused as 'dispatch intent changed'.
    p.write_once(tmp_path / "job.json", {"schema": "tagger-offline-job/1", "tag": "t", "event": 1})
    p.write_once(tmp_path / "dispatch-intent.json", {"schema": "tagger-dispatch-intent/1", "job_sha256": "x", "unit": "u"})
    r.record_oom_exhausted(tmp_path, "p52")
    assert r.move_job_to(tmp_path, {"host": "nodeb"}, now=lambda: 7) is True
    assert (tmp_path / "moved-7" / "dispatch-intent.json").exists()
    assert not (tmp_path / "dispatch-intent.json").exists()


def test_an_intent_left_behind_by_an_earlier_hand_over_joins_its_job(tmp_path):
    aside = tmp_path / "moved-7"
    aside.mkdir()
    old = p.write_once(aside / "job.json", {"schema": "tagger-offline-job/1", "tag": "t", "event": 1})
    p.write_once(tmp_path / "job.json", {"schema": "tagger-offline-job/1", "tag": "t", "event": 1, "worker": "nodeb"})
    p.write_once(tmp_path / "dispatch-intent.json",
                 {"schema": "tagger-dispatch-intent/1", "job_sha256": old["sha256"], "unit": "u"})
    assert r.put_moved_intent_aside(tmp_path) is True
    assert (aside / "dispatch-intent.json").exists() and not (tmp_path / "dispatch-intent.json").exists()
    assert r.put_moved_intent_aside(tmp_path) is False


def test_the_current_jobs_own_intent_stays(tmp_path):
    (tmp_path / "moved-7").mkdir()
    p.write_once(tmp_path / "moved-7" / "job.json", {"schema": "tagger-offline-job/1", "tag": "t", "event": 1})
    cur = p.write_once(tmp_path / "job.json", {"schema": "tagger-offline-job/1", "tag": "t", "event": 2})
    p.write_once(tmp_path / "dispatch-intent.json",
                 {"schema": "tagger-dispatch-intent/1", "job_sha256": cur["sha256"], "unit": "u"})
    assert r.put_moved_intent_aside(tmp_path) is False
    assert (tmp_path / "dispatch-intent.json").exists()


def test_a_job_never_sent_to_its_worker_is_handed_over_after_an_hour(tmp_path, monkeypatch):
    """2026-12-03: no_humans was frozen for p52 30 s before measurement moved to trainer and stayed 'measuring' for
    2.5 days — p52 never ran it, so the out-of-memory hand-over did not apply and every worker skipped it."""
    import os, time
    p52 = {"host": "p52", "device": "cuda"}
    trainer = {"host": "trainer", "device": "cuda"}
    monkeypatch.setattr(r, "job_root", lambda tag, event: tmp_path)
    r.p.write_once(tmp_path / "inputs.json", {"schema": "tagger-dispatch-inputs/1", "tag": "t", "event": 5,
                                              "gt": {"g": 1}, "baseline": None, "floor": {"f": 2}, "worker": p52})
    assert r.assigned_worker_matches("t", 5, trainer) is False          # fresh: its own worker may still send it
    old = time.time() - r.UNSENT_HANDOVER_S - 60
    os.utime(tmp_path / "inputs.json", (old, old))
    assert r.assigned_worker_matches("t", 5, trainer) is True
    (tmp_path / "dispatch-intent.json").write_text("{}")                   # once sent, it stays with its worker
    assert r.assigned_worker_matches("t", 5, trainer) is False
    (tmp_path / "dispatch-intent.json").unlink()
    assert r.move_job_to(tmp_path, trainer, now=lambda: 9) is True
    prior = r.moved_inputs(tmp_path)
    assert prior["gt"] == {"g": 1} and prior["worker"] == p52



def test_a_job_frozen_with_an_older_profile_of_the_same_host_is_handed_over(tmp_path, monkeypatch):
    """12-05 bar_censor: the same host, an edited profile — the job moves to the current profile, GT etc. kept."""
    from tagger import remote_learning as r
    old = {"host": "trainer", "root": "/old"}
    new = {"host": "trainer", "root": "/run/user/1000/kura-offline-jobs"}
    monkeypatch.setattr(r.p, "read_verified", lambda path, schema: {"tag": "t", "event": 1, "worker": old, "gt": [], "baseline": None, "floor": None})
    (tmp_path / "inputs.json").write_text("{}")
    assert r.profile_changed(tmp_path, new) is True
    assert r.profile_changed(tmp_path, old) is False
    assert r.profile_changed(tmp_path, {"host": "p52"}) is False      # another host is move_job_to's own rule (OOM)
