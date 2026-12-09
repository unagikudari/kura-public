"""kuralead 2026-12-04 (owner 「空いているなら primary も使っていいぞ」「学習の優先度は tagger より上」): primary measures on its own
iGPU. primary holds no ssh key for itself, so a worker on this host is reached locally; a job waits while the owner's
ComfyUI generates; primary's GPU worker yields to the job through its instance's learning flag."""
import json
import subprocess

import pytest

from tagger import remote_learning as r


def test_a_worker_on_this_host_runs_without_ssh():
    assert r.localize(["ssh", "-o", "BatchMode=yes", "primary", "echo hi"], here="primary") == ["sh", "-c", "echo hi"]
    assert r.localize(["ssh", "-o", "BatchMode=yes", "trainer", "echo hi"], here="primary")[0] == "ssh"
    assert r.localize(["rsync", "-e", r.RSYNC_SSH, "-a", "/a/", "primary:/b/"], here="primary") == ["rsync", "-a", "/a/", "/b/"]
    assert r.localize(["rsync", "-e", r.RSYNC_SSH, "-a", "primary:/b/x", "/c"], here="primary") == ["rsync", "-a", "/b/x", "/c"]
    assert r.localize(["rsync", "-e", r.RSYNC_SSH, "-a", "/a/", "trainer:/b/"], here="primary")[1] == "-e"


def test_the_primary_profile_is_valid_and_waits_for_comfyui(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "tagger/deploy/learning-workers"
    for name in ("primary.json", "trainer.json"):
        doc = r.profile(root / name)
        assert doc["wait_comfyui"] == "http://127.0.0.1:8188"
    bad = tmp_path / "bad.json"          # not beside the real profiles: other tests read that directory (#386)
    bad.write_text(json.dumps(dict(json.loads((root / "primary.json").read_text()), wait_comfyui="http://evil:1")))
    with pytest.raises(r.p.ProtocolError):
        r.profile(bad)


def test_a_busy_comfyui_makes_the_job_wait(monkeypatch):
    replies = {"queue": json.dumps({"queue_running": [[1]], "queue_pending": []})}
    monkeypatch.setattr(r, "ssh", lambda worker, args, timeout=60: replies["queue"])
    with pytest.raises(r.NotForThisWorker, match="ComfyUI"):
        r.require_free_of_priority({"host": "primary", "wait_comfyui": "http://127.0.0.1:8188"})
    replies["queue"] = json.dumps({"queue_running": [], "queue_pending": []})
    r.require_free_of_priority({"host": "primary", "wait_comfyui": "http://127.0.0.1:8188"})
    replies["queue"] = ""                       # ComfyUI not running: not a reason to wait
    r.require_free_of_priority({"host": "primary", "wait_comfyui": "http://127.0.0.1:8188"})


def test_evos_learning_flag_comes_from_its_gpu_instance(tmp_path, monkeypatch):
    # its own declaration (#386): the real one is the ops repository's, rewritten by every checkout-pull tick
    decl = tmp_path / "nodes.json"
    decl.write_text(json.dumps({"nodes": {
        "igpu-node": {"instances": {"wd14": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG": "/state/learning-yield"}}}},
        "trainer": {"env": {"KURA_TAGGER_YIELD_LEARNING_FLAG": "/state/learning-yield"}}}}))
    monkeypatch.setenv("KURA_NODES_DECLARATION", str(decl))
    assert r.learning_yield_flag("igpu-node") == "/state/learning-yield"    # from its GPU instance
    assert r.learning_yield_flag("trainer") == "/state/learning-yield"      # from the node


def test_growing_swap_holds_the_measurement(tmp_path, monkeypatch):
    """kawalead 2026-12-04: zram +2 GB in 15 min, or swap-in above 10 MB/s twice in a row, and the job waits."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    w = {"host": "primary", "memory_pressure": {"zram_growth_bytes_15m": 2 * 1024**3, "swapin_bytes_s": 10 * 1024**2}}
    G = 1024**3
    assert r.under_memory_pressure(w, now=0, read=lambda: (10 * G, 0)) is None
    assert r.under_memory_pressure(w, now=300, read=lambda: (10.5 * G, 1 * 1024**2)) is None
    assert r.under_memory_pressure(w, now=900, read=lambda: (13 * G, 2 * 1024**2)) .startswith("zram grew 3.0 GB")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "b"))
    assert r.under_memory_pressure(w, now=0, read=lambda: (1 * G, 0)) is None
    assert r.under_memory_pressure(w, now=60, read=lambda: (1 * G, 60 * 20 * 1024**2)) is None      # one fast interval
    assert "swap-in" in r.under_memory_pressure(w, now=120, read=lambda: (1 * G, 120 * 20 * 1024**2))
    assert r.under_memory_pressure({"host": "x"}, now=0, read=lambda: (0, 0)) is None
