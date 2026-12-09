import asyncio
import json
import subprocess
import sys

from tagger import learning_job_retention as r


def _job(root, key, event, *, tag="t"):
    job = root / key
    (job / "dataset" / "images").mkdir(parents=True)
    (job / "dataset" / "images" / "1.bin").write_bytes(b"x" * 1000)
    (job / "code").mkdir()
    (job / "code" / "a.py").write_text("print()")
    (job / "baseline.pt").write_bytes(b"b" * 500)
    (job / "received").mkdir()
    (job / "received" / "result.json.bundle.pt").write_bytes(b"model")
    (job / "snapshot.json").write_text("{}")
    (job / "inputs.json").write_text(json.dumps({"tag": tag, "event": event}))
    return job


class _DB:
    def __init__(self, terminal, rejected=()):
        self.terminal = terminal
        self.rejected = set(rejected)
        self.params = None
        self.rejected_params = None

    async def execute(self, sql, params):
        if "tagger_registration_request" in str(sql):
            self.rejected_params = params
            return [(e,) for e in params["events"] if e in self.rejected]
        if "terminal" not in params:          # ledgered_events: any row, whatever its state
            return [(e,) for e in params["ids"] if e in self.terminal | getattr(self, "ledgered", set())]
        self.params = params
        return [(e,) for e in params["ids"] if e in self.terminal]


def test_only_terminal_jobs_lose_their_working_copies(tmp_path):
    done = _job(tmp_path, r.job_key("t", 7), 7)
    running = _job(tmp_path, r.job_key("t", 8), 8)
    (tmp_path / "not-a-job").mkdir()
    db = _DB({7})
    summary = asyncio.run(r.prune_finished(db, tmp_path))
    assert db.params["terminal"] == ["registered", "refused", "settled"]
    assert summary["jobs"] == 1 and summary["bytes"] >= 1500 and summary["busy"] == 0
    assert not (done / "dataset").exists() and not (done / "baseline.pt").exists() and not (done / "code").exists()
    assert (done / "received" / "result.json.bundle.pt").read_bytes() == b"model"
    assert (done / "snapshot.json").exists() and (done / "inputs.json").exists()
    assert json.loads((done / "pruned.json").read_text())["removed"] == ["baseline.pt", "code", "dataset"]
    assert (running / "dataset").exists() and (running / "baseline.pt").exists()


def test_a_job_whose_controller_holds_the_lock_is_left_alone(tmp_path):
    import fcntl

    job = _job(tmp_path, "c" * 24, 9)
    with open(job / "controller.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert r.prune_dir(job) is None
    assert (job / "dataset").exists()


def test_jobs_without_readable_inputs_are_not_touched(tmp_path):
    job = _job(tmp_path, r.job_key("t", 10), 10)
    (job / "inputs.json").write_text("{broken")
    summary = asyncio.run(r.prune_finished(_DB({10}), tmp_path))
    assert summary["jobs"] == 0 and (job / "dataset").exists()


def test_worker_script_keeps_results_and_skips_locked_jobs(tmp_path):
    import fcntl

    for key in ("e" * 24, "f" * 24):
        job = tmp_path / key
        (job / "dataset").mkdir(parents=True)
        (job / "dataset" / "x").write_bytes(b"x" * 100)
        (job / "baseline.pt").write_bytes(b"b")
        (job / "result").mkdir()
        (job / "result" / "result.json.bundle.pt").write_bytes(b"m")
    with open(tmp_path / ("f" * 24) / "job.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = subprocess.check_output([sys.executable, "-c", r.REMOTE_SCRIPT, str(tmp_path), "e" * 24, "f" * 24,
                                       "0" * 24], text=True)
    assert json.loads(out) == {"jobs": 1, "bytes": 101, "failed": []}
    assert not (tmp_path / ("e" * 24) / "dataset").exists()
    assert (tmp_path / ("e" * 24) / "result" / "result.json.bundle.pt").exists()
    assert (tmp_path / ("f" * 24) / "dataset").exists()


def test_worker_keys_are_validated(monkeypatch):
    calls = []
    monkeypatch.setattr("tagger.remote_learning.ssh", lambda w, a, timeout: calls.append(a) or '{"jobs":0,"bytes":0}')
    assert r.prune_worker({"python": "p", "root": "/r"}, ["../../etc"]) == {"jobs": 0, "bytes": 0}
    assert not calls
    r.prune_worker({"python": "p", "root": "/r"}, ["a" * 24, "bad"])
    assert calls[0][-1] == "a" * 24 and "bad" not in calls[0]


def test_a_directory_not_named_after_its_job_is_not_touched(tmp_path):
    job = _job(tmp_path, "9" * 24, 7)  # copied/renamed: name is not job_key("t", 7)
    assert r.identity(job) is None
    assert asyncio.run(r.prune_finished(_DB({7}), tmp_path))["jobs"] == 0 and (job / "dataset").exists()


def test_one_failing_directory_does_not_stop_the_others(tmp_path, monkeypatch):
    first, second = _job(tmp_path, r.job_key("t", 1), 1), _job(tmp_path, r.job_key("t", 2), 2)
    real = r.prune_dir

    def flaky(job_dir, *a, **kw):
        if job_dir == first:
            raise PermissionError("read-only")
        return real(job_dir, *a, **kw)
    monkeypatch.setattr(r, "prune_dir", flaky)
    summary = asyncio.run(r.prune_finished(_DB({1, 2}), tmp_path))
    assert summary["failed"][0][:2] == [first.name, "PermissionError"]
    assert summary["jobs"] == 1 and not (second / "dataset").exists()


def test_a_job_moved_away_from_a_worker_loses_its_copy_there_only(tmp_path, monkeypatch):
    """kuralead 2026-11-30: jobs that ran out of GPU memory on p52 moved to nodeb; p52's copies are pruned, primary's stay."""
    from tagger import remote_learning
    moved = _job(tmp_path, r.job_key("t", 9), 9)
    remote_learning.record_oom_exhausted(moved, "p52")
    other = _job(tmp_path, r.job_key("t", 10), 10)
    sent = []
    monkeypatch.setattr(r, "prune_worker", lambda worker, keys, bundles=(): sent.append((worker["host"], keys)) or {"jobs": len(keys)})
    summary = asyncio.run(r.prune_finished(_DB(set()), tmp_path, worker={"host": "p52"}))
    assert sent == [("p52", [moved.name])] and summary["moved"] == 1
    assert (moved / "dataset").exists() and (other / "dataset").exists()      # primary keeps both: nodeb needs them
    sent.clear()
    asyncio.run(r.prune_finished(_DB(set()), tmp_path, worker={"host": "nodeb"}))
    assert sent == []


def _result(job, *, side="received"):
    (job / side / "features" / "c").mkdir(parents=True, exist_ok=True)
    (job / side / "features" / "c" / "x.pt").write_bytes(b"f" * 400)
    (job / side / "result.json.bundle.pt").write_bytes(b"model")


def test_a_finished_job_loses_its_feature_cache_but_keeps_its_bundle(tmp_path):
    """kuralead 2026-12-05 #121: trainer's / reached 97% on finished jobs' results."""
    job = _job(tmp_path, r.job_key("t", 7), 7)
    _result(job)
    db = _DB({7})
    summary = asyncio.run(r.prune_finished(db, tmp_path))
    assert summary["bytes"] >= 1900 and not (job / "received" / "features").exists()
    assert (job / "received" / "result.json.bundle.pt").exists()
    assert db.rejected_params == {"events": [7], "days": r.REJECTED_KEEP_DAYS}


def test_a_long_rejected_job_loses_its_bundle_here_and_on_the_worker(tmp_path, monkeypatch):
    stale, kept = _job(tmp_path, r.job_key("t", 7), 7), _job(tmp_path, r.job_key("t", 8), 8)
    calls = []
    monkeypatch.setattr("tagger.remote_learning.ssh",
                        lambda w, a, timeout: calls.append(a) or '{"jobs":0,"bytes":0}')
    summary = asyncio.run(r.prune_finished(_DB({7, 8}, rejected={7}), tmp_path,
                                           worker={"host": "w", "python": "p", "root": "/r"}))
    assert not (stale / "received" / "result.json.bundle.pt").exists()
    assert (kept / "received" / "result.json.bundle.pt").exists()
    args = calls[0][4:]
    assert r.job_key("t", 7) + "+bundle" in args and r.job_key("t", 8) in args
    assert summary["worker"] == {"jobs": 0, "bytes": 0}


def test_the_worker_script_drops_features_always_and_the_bundle_only_when_told(tmp_path):
    for key in ("a" * 24, "b" * 24):
        job = tmp_path / key
        _result(job, side="result")
    out = subprocess.check_output([sys.executable, "-c", r.REMOTE_SCRIPT, str(tmp_path),
                                   "a" * 24 + "+bundle", "b" * 24], text=True)
    assert json.loads(out)["jobs"] == 2
    for key in ("a" * 24, "b" * 24):
        assert not (tmp_path / key / "result" / "features").exists()
    assert not (tmp_path / ("a" * 24) / "result" / "result.json.bundle.pt").exists()
    assert (tmp_path / ("b" * 24) / "result" / "result.json.bundle.pt").exists()


def test_the_worker_script_records_what_it_removed(tmp_path):
    """kuralead 2026-12-05 #121: the list of what went stays in pruned.json, on the worker too."""
    job = tmp_path / ("c" * 24)
    _result(job, side="result")
    subprocess.check_output([sys.executable, "-c", r.REMOTE_SCRIPT, str(tmp_path), "c" * 24 + "+bundle"], text=True)
    record = json.loads((job / "pruned.json").read_text())
    assert record["removed"] == ["result/features", "result/result.json.bundle.pt"] and record["bytes"] == 405



def test_a_finished_job_from_before_the_ledger_loses_its_working_copy(tmp_path):
    """12-05: four primary jobs of 11-17 (10.5 GB) had no tagger_learning_execution row, so nothing could ever call them
    terminal. A job whose result came back and that sat for the keep window is finished; its result and bundle stay."""
    import os, time
    old = _job(tmp_path, r.job_key("t", 7996), 7996)
    (old / "received-job-result.json").write_text('{"state": "rejected"}')
    past = time.time() - (r.REJECTED_KEEP_DAYS + 1) * 86400
    os.utime(old / "received-job-result.json", (past, past))
    fresh = _job(tmp_path, r.job_key("t", 8000), 8000)
    (fresh / "received-job-result.json").write_text("{}")             # came back today: kept for now
    no_result = _job(tmp_path, r.job_key("t", 8001), 8001)            # no result: maybe still running
    running = _job(tmp_path, r.job_key("t", 8002), 8002)
    (running / "received-job-result.json").write_text("{}")
    os.utime(running / "received-job-result.json", (past, past))
    db = _DB(set()); db.ledgered = {8002}                              # has a ledger row (not terminal): its state decides
    summary = asyncio.run(r.prune_finished(db, tmp_path))
    assert summary["jobs"] == 1
    assert not (old / "dataset").exists() and (old / "received" / "result.json.bundle.pt").exists()
    assert (fresh / "dataset").exists() and (no_result / "dataset").exists() and (running / "dataset").exists()
