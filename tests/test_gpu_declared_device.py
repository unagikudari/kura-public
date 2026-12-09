"""A node keeps its GPU or says so (research note 2026-11-29: onnxruntime 1.23 removed the ROCm
EP; CUDA 13 dropped Pascal). Bounds keep pip from upgrading past the GPU; the worker refuses to
tag on a device other than the one nodes.json declares."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import tagger_deploy as deploy  # noqa: E402

DECL = json.loads((REPO / "tagger/deploy/nodes.json").read_text())


def test_nodeb_and_p52_are_bounded_where_they_would_lose_the_gpu():
    assert DECL["nodes"]["nodeb"]["venv_bounds"]["onnxruntime-rocm"] == "<1.23"
    assert "+cu12" in DECL["nodes"]["p52"]["venv_bounds"]["torch"]
    files = deploy.render(DECL, "nodeb")
    constraints = files[".local/share/kura-tagger/venv-rocm/kura-constraints.txt"]
    assert "onnxruntime-rocm<1.23\n" in constraints
    assert f"constraint = {DECL['nodes']['nodeb']['home']}/.local/share/kura-tagger/venv-rocm/kura-constraints.txt" in files[
        ".local/share/kura-tagger/venv-rocm/pip.conf"]
    for host in ("nodeb", "nodec", "desk", "p52"):
        assert DECL["nodes"][host]["env"]["KURA_TAGGER_DEVICE"] == "cuda"


def test_bounds_are_measured_in_the_venv():
    seen = []

    def run(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(["onnxruntime-rocm 1.23.0 is outside <1.23"]), "")
    node = {"venv": "/v", "venv_bounds": {"onnxruntime-rocm": "<1.23"}}
    assert deploy.check_bounds(node, run=run) == ["onnxruntime-rocm 1.23.0 is outside <1.23"]
    assert seen[0][0] == "/v/bin/python" and json.loads(seen[0][-1]) == {"onnxruntime-rocm": "<1.23"}
    assert deploy.check_bounds({"venv": "/v"}, run=run) == []


def test_the_real_check_runs_against_a_venv(tmp_path):
    pytest.importorskip("packaging")
    node = {"venv": str(Path(sys.executable).parent.parent), "venv_bounds": {"packaging": ">=1", "pytest": "<1"}}
    problems = deploy.check_bounds(node)
    assert len(problems) == 1 and problems[0].startswith("pytest ") and "outside <1" in problems[0]


def test_the_worker_unit_stays_stopped_on_a_device_mismatch():
    template = (REPO / "tagger/systemd/kura-tagger@.service").read_text()
    assert "RestartPreventExitStatus=78" in template


def test_a_declared_gpu_without_one_stops_the_worker(monkeypatch):
    torch = pytest.importorskip("torch")
    from tagger import nodec_autotag_worker as w
    monkeypatch.setattr(w, "_device", lambda: "cpu")
    monkeypatch.setenv("KURA_TAGGER_DEVICE", "cuda")
    with pytest.raises(SystemExit) as stop:
        w._resolve_device()
    assert stop.value.code == w.DEVICE_MISMATCH_EXIT == 78
    monkeypatch.setenv("KURA_TAGGER_DEVICE", "cpu")
    w._resolve_device()
    assert w.DEVICE == "cpu"
