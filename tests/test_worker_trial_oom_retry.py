"""A worker trial that ran out of GPU memory is retried, not reported failed forever (kuralead 2026-12-05:
nodeb's trial of registration 2062 failed on 12-02 and every qualification pass since exited 1)."""
from __future__ import annotations

import json
from pathlib import Path

from tagger import worker_trial_dispatch as d

SHA = "a" * 64
SUB = {"host": "nodeb", "unit": f"kura-worker-trial-{SHA[:24]}.service",
       "directory": f"/home/tester/.local/state/kura-tagger/worker-trials/{SHA}", "state": "submitted"}
OOM = {"state": "failed", "result": "exit-code", "failure": {"kind": "OutOfMemoryError", "reason": "HIP out of memory"}}


def _marker(tmp_path):
    m = tmp_path / "trial-submissions" / (SHA + ".json")
    m.parent.mkdir()
    m.write_text("{}")
    return m


def test_out_of_memory_resets_the_unit_and_redispatches_three_times(tmp_path):
    marker, calls = _marker(tmp_path), []
    run = lambda worker, args: calls.append((worker["host"], args)) or ""
    for attempt in (1, 2, 3):
        assert d.retry_out_of_memory(marker, SUB, OOM, command=run) == attempt
        assert not marker.exists()
        marker.write_text("{}")                      # the next tick dispatched again
    assert d.retry_out_of_memory(marker, SUB, OOM, command=run) is None   # the fourth failure stands
    assert calls[0] == ("nodeb", ["systemctl", "--user", "reset-failed", SUB["unit"]])
    assert calls[1] == ("nodeb", ["rm", "-rf", "--", SUB["directory"]])
    assert len(list(marker.parent.glob(SHA + ".oom-*.json"))) == 3


def test_other_failures_and_unexpected_paths_are_not_retried(tmp_path):
    marker, calls = _marker(tmp_path), []
    run = lambda worker, args: calls.append(args) or ""
    other = {"state": "failed", "result": "exit-code", "failure": {"kind": "ValueError", "reason": "x"}}
    assert d.retry_out_of_memory(marker, SUB, other, command=run) is None
    assert d.retry_out_of_memory(marker, dict(SUB, directory="/"), OOM, command=run) is None
    assert d.retry_out_of_memory(marker, dict(SUB, unit="sshd.service"), OOM, command=run) is None
    assert calls == [] and marker.exists()


def test_nodeb_trials_wait_for_its_worker_to_yield():
    decl = json.loads((Path(__file__).resolve().parents[1] / "tagger/deploy/nodes.json").read_text())
    from tagger.trial_inventory import trial_node
    node = trial_node(decl, "nodeb", "wd14", {})
    assert node["trial_requires_yield"] is True
    assert d.yield_flag("nodeb", node) == Path(node["home"]) / ".local/state/kura-tagger/worker-trials/nodeb-worker-yield"
