"""A running tagger learning job stops when LoRA training raises its flag (primary-cc-2 2026-12-05, trainer 15:45-16:01)."""
from __future__ import annotations

from pathlib import Path

import pytest

from tagger import dedicated_protocol as p
from tagger import remote_learning as r

REPO = Path(__file__).resolve().parents[1]


def test_trainer_declares_the_training_flag_as_a_stop_flag():
    worker = r.profile(REPO / "tagger/deploy/learning-workers/trainer.json")
    # The flag lives under the worker's own home (its venv python is
    # <home>/.local/share/kura-tagger/<venv>/bin/python); do not hardcode a user.
    home = Path(worker["python"]).parents[5]
    assert worker["stop_while"] == [str(home / ".local/state/kura-tagger/lora-training-yield")]
    r.profile(REPO / "tagger/deploy/learning-workers/primary.json")      # still valid without stop_while


def test_a_raised_stop_flag_is_reported_and_the_job_is_thawed_then_stopped(monkeypatch):
    calls = []
    monkeypatch.setattr(r, "ssh", lambda worker, args, **kw: calls.append(args) or "/f/lora-training-yield\n")
    worker = {"host": "trainer", "stop_while": ["/f/lora-training-yield"]}
    assert r.stop_flag_raised(worker) == "/f/lora-training-yield"
    r.stop_for_priority(worker, "kura-learning-abc.service")
    assert calls[-1][:2] == ["sh", "-c"] and "thaw" in calls[-1][2] and calls[-1][2].index("thaw") < calls[-1][2].index("stop")
    assert calls[-1][-1] == "kura-learning-abc.service"


def test_no_stop_flags_means_no_check(monkeypatch):
    monkeypatch.setattr(r, "ssh", lambda *a, **k: pytest.fail("no ssh without stop flags"))
    assert r.stop_flag_raised({"host": "primary"}) is None


def test_an_unsafe_stop_flag_path_is_refused(tmp_path):
    import json
    doc = json.loads((REPO / "tagger/deploy/learning-workers/trainer.json").read_text())
    doc["stop_while"] = ["../etc/passwd"]
    path = tmp_path / "w.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(p.ProtocolError):
        r.profile(path)


def test_trainer_jobs_work_in_a_temporary_place_on_disk():
    """owner 2026-12-05: what is not kept is made in a temporary place from the start (#130). A worker's job directory
    is scratch: its results are copied to primary's received/ when the job ends. It is on disk under /var/tmp (#528), not in
    the runtime directory: that tmpfs is 9.2 GB on trainer and a job needs ~17.8 GB free — from 12-05 every
    measurement there was turned away ('less than ... bytes free') and the GPU stood idle (12-07)."""
    worker = r.profile(REPO / "tagger/deploy/learning-workers/trainer.json")
    assert worker["root"].startswith("/var/tmp/")
