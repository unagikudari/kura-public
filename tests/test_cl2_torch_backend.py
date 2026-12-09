"""cl_tagger_v2 through torch on primary's iGPU (plan C trial, 2026-11-29): admitted by a recorded
weights sha256, shadowed by CPU ORT, and sent back to CPU at the first decision flip."""
import json

import pytest  # noqa: E402
pytest.importorskip("numpy")  # the tagger venv's inference runtime, absent from the API venv
pytest.importorskip("torch")  # the tagger venv's inference runtime, absent from the API venv
import numpy as np
import pytest

from api.tagger_core import execution_receipt as receipt
from tagger import cl2_chars, cl2_torch


def body_v2(**over):
    body = {"schema": "kura.character-execution/2", "host": "primary", "profile": "wd14", "release_id": 15,
            "component_source": "cl_tagger_v2=" + "c" * 64, "backend": "torch", "device": "cuda",
            "providers": ["ROCMExecutionProvider"], "torch_version": "2.13.0+rocm7.2",
            "onnx2torch_version": "1.5.15", "pillow_version": "13.0.0", "numpy_version": "2.4.6",
            "weights_sha256": "7" * 64, "qualification_ref": None}
    return body | over


def test_the_v2_receipt_names_the_backend_and_the_admitted_weights():
    packet = receipt.make(body_v2())
    assert receipt.verify(packet, host="primary", profile="wd14", release_id=15)["body"]["weights_sha256"] == "7" * 64
    for bad in (dict(backend="onnxruntime"), dict(providers=["CPUExecutionProvider"]),
                dict(device="cpu"), dict(weights_sha256="x"), dict(torch_version="")):
        with pytest.raises(receipt.ReceiptRefused):
            receipt.make(body_v2(**bad))
    assert receipt.make(body_v2(device="cpu", providers=["CPUExecutionProvider"]))
    with pytest.raises(receipt.ReceiptRefused):
        receipt.make(body_v2() | {"extra": 1})


def test_the_v1_receipt_is_unchanged():
    v1 = {"schema": "kura.character-execution/1", "host": "nodeb", "profile": "wd14", "release_id": 15,
          "component_source": "cl_tagger_v2=" + "c" * 64, "providers": ["CPUExecutionProvider"],
          "ort_version": "1.27.0", "pillow_version": "13.0.0", "numpy_version": "2.4.6",
          "intra_op_threads": 4, "inter_op_threads": 1, "execution_mode": "sequential",
          "device_id": None, "gpu_mem_limit": None, "arena_extend_strategy": None, "qualification_ref": None}
    assert receipt.make(v1)["body"] == v1


def test_the_admitted_conversion_is_recorded():
    record = cl2_torch.evidence()
    assert len(record["weights_sha256"]) == 64 and record["layer_norms_fixed"] == 1
    assert record["comparison"]["decision_flips"] == {"0.35": 0, "0.5": 0, "0.75": 0}
    assert record["comparison"]["max_abs_diff"] <= cl2_torch.MAX_SHADOW_DIFF


def test_backend_selection_and_the_fallback_file(tmp_path, monkeypatch):
    monkeypatch.setattr(cl2_torch, "FALLBACK_FILE", tmp_path / "fallback.json")
    monkeypatch.delenv("KURA_CL2_BACKEND", raising=False)
    assert cl2_chars._torch_backend() is None
    monkeypatch.setenv("KURA_CL2_BACKEND", "torch")
    monkeypatch.delenv("KURA_CL2_TORCH_MODEL_DIR", raising=False)
    with pytest.raises(cl2_chars.RequiredCharacterComponentError, match="model_dir_required"):
        cl2_chars._torch_backend()
    monkeypatch.setenv("KURA_CL2_TORCH_MODEL_DIR", "/models/cl2-torch")
    assert cl2_chars._torch_backend() == "/models/cl2-torch"
    (tmp_path / "fallback.json").write_text("{}")
    assert cl2_chars._torch_backend() is None          # a recorded fallback keeps the node on ORT
    monkeypatch.setenv("KURA_CL2_BACKEND", "tensorrt")
    with pytest.raises(cl2_chars.RequiredCharacterComponentError, match="backend_invalid"):
        cl2_chars._torch_backend()


class FakeSession:
    def __init__(self, logits):
        self.logits = np.asarray([logits], dtype=np.float32)

    def get_inputs(self):
        return [type("I", (), {"name": "pixel_values"})()]

    def run(self, names, feeds):
        return [self.logits]


def test_a_shadow_flip_sends_the_worker_back_to_cpu(tmp_path):
    from PIL import Image
    image = Image.new("RGB", (32, 32), (10, 20, 30))
    gpu = FakeSession([4.0, -4.0, 0.01])     # sigmoid ~ .982, .018, .5025
    cpu = FakeSession([4.0, -4.0, -0.01])    # .982, .018, .4975: a flip at 0.5
    shadow = cl2_torch.Shadow(cpu, 1, state_dir=tmp_path)
    state = {"threshold": 0.5, "tag_count": 3, "chars": {0: "alice", 2: "carol"}, "sess": gpu,
             "shadow": shadow, "execution": {"schema": "kura.character-execution/2"},
             "cpu_execution": {"providers": ["CPUExecutionProvider"]}}
    tags = cl2_chars.char_tags(state, image)
    assert [name for name, _ in tags] == ["alice"]             # this image is scored by CPU
    assert state["sess"] is cpu and "shadow" not in state
    assert state["execution"] == {"providers": ["CPUExecutionProvider"]}
    record = json.loads((tmp_path / "cl2-torch-fallback.json").read_text())
    assert "decision flip" in record["reason"] and record["compared"] == 1


def test_agreeing_shadows_are_counted_and_a_large_difference_also_falls_back(tmp_path):
    shadow = cl2_torch.Shadow(None, 2, state_dir=tmp_path)
    assert [shadow.due() for _ in range(4)] == [False, True, False, True]
    assert shadow.compare(np.array([0.9, 0.1]), np.array([0.9, 0.1 + 1e-6]), 0.5) is None
    assert json.loads((tmp_path / "cl2-torch-shadow.json").read_text())["compared"] == 1
    assert "max |diff|" in shadow.compare(np.array([0.9, 0.1]), np.array([0.9, 0.2]), 0.5)


def test_the_torch_session_speaks_the_ort_subset():
    torch = pytest.importorskip("torch")
    module = torch.nn.Sequential(torch.nn.Flatten(), torch.nn.Linear(3 * 384 * 384, 4))
    s = cl2_torch.TorchSession(module.eval(), "cpu", "pixel_values")
    assert s.get_inputs()[0].shape == ["batch_size", 3, 384, 384] and s.get_outputs()[0].name == "logits"
    out = s.run(["logits"], {"pixel_values": np.zeros((1, 3, 384, 384), dtype=np.float32)})
    assert out[0].shape == (1, 4) and s.get_providers() == ["CPUExecutionProvider"]
    first = cl2_torch.weights_sha256(module)
    assert first == cl2_torch.weights_sha256(module) and len(first) == 64


def test_a_crossing_within_numeric_noise_is_recorded_not_a_flip(tmp_path):
    """kuralead 2026-11-30: primary's one flip was 3.05e-5 across 0.45 — numeric noise, recorded only."""
    shadow = cl2_torch.Shadow(None, 1, state_dir=tmp_path)
    assert shadow.compare(np.array([0.45001, 0.9]), np.array([0.44998, 0.9]), 0.45) is None
    stats = json.loads((tmp_path / "cl2-torch-shadow.json").read_text())
    assert stats["flips"] == 0 and stats["near_threshold"] == 1
    # the same small difference far from the threshold cannot cross it; a real crossing still ends the trial
    assert "decision flip" in shadow.compare(np.array([0.4502]), np.array([0.4498]), 0.45)


class OutOfMemorySession(FakeSession):
    def run(self, names, feeds):
        raise RuntimeError("CUDA failure 2: out of memory")


def test_a_gpu_session_out_of_memory_goes_back_to_cpu_and_says_so(tmp_path):
    """kuralead 2026-11-30 (nodec, GTX 1650 4 GB): out of GPU memory → CPU for good, recorded."""
    from PIL import Image
    cpu = FakeSession([4.0, -4.0, -4.0])
    state = {"threshold": 0.5, "tag_count": 3, "chars": {0: "alice"}, "sess": OutOfMemorySession([0, 0, 0]),
             "shadow": cl2_torch.Shadow(cpu, 10, state_dir=tmp_path),
             "execution": {"providers": ["CUDAExecutionProvider"]},
             "cpu_execution": {"providers": ["CPUExecutionProvider"]}}
    assert [name for name, _ in cl2_chars.char_tags(state, Image.new("RGB", (32, 32)))] == ["alice"]
    assert state["sess"] is cpu and "shadow" not in state
    assert "out of GPU memory" in json.loads((tmp_path / "cl2-torch-fallback.json").read_text())["reason"]


def test_other_gpu_errors_are_not_hidden():
    from PIL import Image
    class Broken(FakeSession):
        def run(self, names, feeds):
            raise RuntimeError("invalid input")
    state = {"threshold": 0.5, "tag_count": 3, "chars": {}, "sess": Broken([0, 0, 0]), "shadow": None}
    with pytest.raises(Exception, match="cl2_inference_failed"):
        cl2_chars.char_tags(state, Image.new("RGB", (32, 32)))
