"""trainer as a measurement worker (kuralead 2026-12-01): LoRA training > measurement > vision judge > tagger."""
import pytest

from tagger import gpu_yield, remote_learning as r


def test_learning_flag_may_name_several_files(tmp_path):
    own, lora = tmp_path / "learning-yield", tmp_path / "lora-training-yield"
    env = {gpu_yield.ENV_LEARNING_FLAG: f"{own}:{lora}"}
    assert gpu_yield.yield_reason(env, busy=lambda u: False) is None
    lora.write_text("x")
    assert gpu_yield.yield_reason(env, busy=lambda u: False) == "learning"
    lora.unlink(); own.write_text("x")
    assert gpu_yield.yield_reason(env, busy=lambda u: False) == "learning"
    assert gpu_yield._flags(env) == [str(own), str(lora)]


def test_the_job_raises_its_own_flag_first(monkeypatch, tmp_path):
    nodes = tmp_path / "tagger/deploy"; nodes.mkdir(parents=True)
    (nodes / "nodes.json").write_text('{"nodes": {"trainer": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG":'
                                      ' "/h/learning-yield:/h/lora-training-yield"}}}}')
    monkeypatch.setattr(r, "REPO", tmp_path)
    monkeypatch.setenv("KURA_NODES_DECLARATION", str(nodes / "nodes.json"))   # #188
    assert r.learning_yield_flag("trainer") == "/h/learning-yield"


def test_a_lora_window_makes_measurement_wait_and_the_judge_is_stopped(monkeypatch):
    calls = []

    def fake_ssh(worker, args, *, timeout=60):
        calls.append(args)
        return worker["raised"] if args[0] == "sh" else ""

    monkeypatch.setattr(r, "ssh", fake_ssh)
    w = {"host": "trainer", "wait_while": ["/h/lora-training-yield"], "stop_units": ["trainer-vision-judge.service"]}
    with pytest.raises(r.NotForThisWorker, match="lora-training-yield holds the GPU"):
        r.require_free_of_priority(dict(w, raised="/h/lora-training-yield\n"))
    r.require_free_of_priority(dict(w, raised=""))
    r.stop_lower_priority(w)
    assert calls[-1] == ["systemctl", "--user", "stop", "trainer-vision-judge.service"]
    r.require_free_of_priority({"host": "p52"})          # no declared priority: nothing asked
    assert len(calls) == 3
