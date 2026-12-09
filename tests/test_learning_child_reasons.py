"""A failed learning child says why (2026-11-29: p52's failures logged only outcome=failed)."""
import subprocess

from tagger import learn, remote_learning as remote


def test_ssh_that_cannot_connect_is_unreachable_not_failed():
    assert remote.unreachable(subprocess.CalledProcessError(255, ["ssh", "-o", "x", "p52", "true"]))
    assert remote.unreachable(subprocess.TimeoutExpired(["rsync"], 600))
    assert not remote.unreachable(subprocess.CalledProcessError(1, ["ssh", "p52", "cat", "x"]))
    assert not remote.unreachable(ValueError("x"))


def test_measure_end_carries_the_childs_reason(monkeypatch, capsys):
    class Done:
        returncode = 1
        stdout = '{"outcome": "failed", "reason": "CalledProcessError", "detail": "rsync exit 23", "registration": null}'
    monkeypatch.setattr(learn.subprocess, "run", lambda *a, **k: Done())
    args = type("A", (), {"tagger_python": "python", "remote_config": "/x"})()
    out = learn.run_child("food", 8896, 60, args)
    assert out["reason"] == "CalledProcessError"
    line = [l for l in capsys.readouterr().out.splitlines() if "measure.end" in l][0]
    assert "reason=CalledProcessError" in line and "detail=rsync exit 23" in line


def test_evos_copy_of_a_transient_refusal_moves_aside_for_the_real_result(tmp_path):
    """2026-11-29: smegma 8926 trained 47 min after its relaunch, then could not record the result."""
    import json
    job = "a" * 64
    old = {"outcome": "refused", "phase": "preflight", "reason": "gpu_memory_unavailable", "job_sha256": job}
    (tmp_path / "received-job-result.json").write_text(json.dumps(old))
    assert remote.archive_transient_received(tmp_path, job)
    assert not (tmp_path / "received-job-result.json").exists()
    assert len(list(tmp_path.glob("received-job-result.preflight-*.json"))) == 1


def test_a_real_received_result_is_never_moved(tmp_path):
    import json
    job = "a" * 64
    for doc in ({"outcome": "succeeded", "job_sha256": job},
                {"outcome": "refused", "phase": "preflight", "reason": "gpu_memory_unavailable", "job_sha256": "b" * 64},
                {"outcome": "refused", "phase": "training", "reason": "gpu_memory_unavailable", "job_sha256": job}):
        (tmp_path / "received-job-result.json").write_text(json.dumps(doc))
        assert not remote.archive_transient_received(tmp_path, job)
        assert (tmp_path / "received-job-result.json").exists()


def test_out_of_gpu_memory_is_waited_out_twice_then_fails(tmp_path):
    """kuralead 2026-11-29: on a shared GPU an out-of-memory stop is a wait; the third is a failure."""
    oom = {"outcome": "refused", "phase": "learning", "reason": "OutOfMemoryError"}
    assert remote.oom_wait(tmp_path, oom, "cuda")
    assert remote.oom_wait(tmp_path, oom, "cuda")
    assert not remote.oom_wait(tmp_path, oom, "cuda")            # the third: a real failure
    assert len(list(tmp_path.glob("oom-*.json"))) == 2
    assert not remote.oom_wait(tmp_path / "x", oom, "cpu")        # no shared GPU: not a wait
    assert not remote.oom_wait(tmp_path, {"outcome": "refused", "reason": "ValueError"}, "cuda")
