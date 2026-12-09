"""Learning jobs get the GPU back from the node's tagger worker, and a node without room
defers a job instead of refusing it forever (2026-11-29: five nodeb jobs refused for GPU memory)."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tagger import gpu_yield, offline_learning_job as job_mod, remote_learning as remote


def test_a_transient_preflight_refusal_records_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(job_mod, "validate", lambda job: None)
    job = {"sha256": "j", "snapshot_sha256": "s", "dataset_sha256": "d", "min_free_ram_bytes": 10**18,
           "runtime_s": 60, "device": "cpu", "threads": 1}
    docs = {"job.json": job, "snapshot.json": {"sha256": "s"}, "dataset.json": {"sha256": "d"}}
    p = SimpleNamespace(SCHEMA="x", read_verified=lambda path, schema=None: docs[Path(path).name],
                        write_once=lambda *a, **k: pytest.fail("a transient refusal must not be recorded"))
    with pytest.raises(job_mod.TransientRefusal, match="memory_unavailable"):
        job_mod._execute_locked(tmp_path, p, run=None)
    assert not (tmp_path / "job-result.json").exists()


def test_the_job_exits_75_on_a_transient_refusal(monkeypatch, capsys):
    monkeypatch.setattr(job_mod, "execute", lambda root: (_ for _ in ()).throw(job_mod.TransientRefusal("gpu_memory_unavailable")))
    monkeypatch.setattr("sys.argv", ["x", "--job-dir", "/j"])
    assert job_mod.main() == job_mod.TRANSIENT_EXIT == 75
    assert json.loads(capsys.readouterr().out)["outcome"] == "deferred"


def test_the_worker_yields_to_a_learning_job(tmp_path):
    flag = tmp_path / "learning-yield"
    env = {gpu_yield.ENV_LEARNING_FLAG: str(flag)}
    assert gpu_yield.yield_reason(env) is None
    flag.write_text("1")
    assert gpu_yield.yield_reason(env) == "learning" and "learning job" in gpu_yield.REASONS["learning"]


def test_a_node_declares_its_learning_flag(tmp_path, monkeypatch):
    # its own declaration (#384): the real one is the ops repository's, rewritten by every checkout-pull tick, and
    # asserting its contents made this test red whenever it was read mid-write or changed
    import json
    decl = tmp_path / "nodes.json"
    decl.write_text(json.dumps({"nodes": {
        "nodeb": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG": "/state/kura-tagger/learning-yield:/state/other"}},
        "gpu": {"instances": {"wd14": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG": "/state/gpu-yield"}}}},
        "bad": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG": "relative/flag"}},
        "p52": {}}}))
    monkeypatch.setenv("KURA_NODES_DECLARATION", str(decl))
    assert remote.learning_yield_flag("nodeb") == "/state/kura-tagger/learning-yield"     # the first of several: its own
    assert remote.learning_yield_flag("gpu") == "/state/gpu-yield"                       # an instance's setting
    assert remote.learning_yield_flag("bad") is None                                     # only absolute paths
    assert remote.learning_yield_flag("p52") is None
    assert remote.learning_yield_flag("unknown") is None


def test_the_dispatcher_waits_for_the_worker_to_leave(monkeypatch):
    calls, answers = [], iter(["", "", "yielded"])

    def ssh(worker, args, **kw):
        calls.append(args)
        return next(answers) if "probe" in args else ""
    monkeypatch.setattr(remote, "ssh", ssh)
    assert remote.raise_learning_yield({"host": "nodeb"}, "/f", sleep=lambda s: None) is True
    assert calls[0][-1] == "/f" and sum("probe" in c for c in calls) == 3
    calls.clear(); answers = iter(["stopped"])
    assert remote.raise_learning_yield({"host": "nodeb"}, "/f", sleep=lambda s: None) is True  # no worker running
    clock = iter(range(0, 10000, 400))
    answers = iter([""] * 100)
    assert remote.raise_learning_yield({"host": "nodeb"}, "/f", sleep=lambda s: None,
                                       clock=lambda: next(clock), wait_s=600) is False


def test_a_resource_wait_is_its_own_state_with_its_reason(tmp_path, monkeypatch):
    from tagger import learning_status as status
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    status.write("smegma", 8926, "waiting_resources", fresh_for_s=900, reason="gpu_memory_unavailable on nodeb")
    doc = status.read()
    assert doc["state"] == "waiting_resources" and doc["reason"] == "gpu_memory_unavailable on nodeb"
    assert "資源待ち" in doc["label"]


def test_fleet_health_names_a_learning_resource_wait():
    from api.services.lifecycle_health import render
    report = {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
              "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
              "checkout_lag": {"state": "current", "nodes": []},
              "learning_progress": {"tag": "smegma", "event": 8926, "state": "waiting_resources",
                                    "label": "資源待ち（学習ノードの GPU / メモリが空くのを待っている）",
                                    "reason": "gpu_memory_unavailable on nodeb"}}
    html = render(report, str)
    assert "学習の進行" in html and "gpu_memory_unavailable on nodeb" in html


def test_the_dispatcher_reads_why_a_job_deferred(monkeypatch):
    def ssh(worker, args, **kw):
        if args[:3] == ["systemctl", "--user", "show"]:
            return "ExecMainStatus=75"
        return 'noise\n{"outcome": "deferred", "reason": "gpu_memory_unavailable", "phase": "preflight"}'
    monkeypatch.setattr(remote, "ssh", ssh)
    assert remote._transient_reason({"host": "nodeb"}, "u") == "gpu_memory_unavailable"
    monkeypatch.setattr(remote, "ssh", lambda w, a, **k: "ExecMainStatus=1")
    assert remote._transient_reason({"host": "nodeb"}, "u") is None
