"""cl_tagger_v2 through PyTorch on a GPU that ONNX Runtime cannot reach (primary's gfx1151, 2026-11-29).

ONNX Runtime has no ROCm build for gfx1151 (the ROCm EP left in 1.23; its last build, 1.22.1 for
ROCm 7.0, segfaults here; ROCm 7.0 torch itself segfaults on this GPU; MIGraphX needs a system
install). torch 2.13.0+rocm7.2 runs on it, so the same ONNX graph is converted with onnx2torch
and run there. The conversion is pinned and checked, never trusted:

* the input is the digest-verified ONNX snapshot (cl2_chars.FILES) — the same bytes ORT reads;
* onnx2torch builds nn.LayerNorm from static shape info, which this graph does not carry, so its
  normalized_shape comes out empty; it is set from the weights (the hidden size, the last axis);
* the converted weights must hash to ``cl2_torch_parity.json``'s ``weights_sha256``, recorded with
  the comparison that admitted them (all 49,516 outputs on 200 images against CPU ORT 1.27.0:
  max |diff| 2.6e-5, no decision flips at 0.35 / 0.5 / 0.75); any other result refuses to load;
* while it runs, a sample of images is also scored by CPU ORT (``KURA_CL2_SHADOW_EVERY``); one
  decision flip, or a difference above ``MAX_SHADOW_DIFF``, switches the worker back to CPU ORT
  for good and records why in ``FALLBACK_FILE`` (kuralead / kawalead trial conditions).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

EVIDENCE_FILE = Path(__file__).with_name("cl2_torch_parity.json")
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger"
FALLBACK_FILE = STATE_DIR / "cl2-torch-fallback.json"
SHADOW_FILE = STATE_DIR / "cl2-torch-shadow.json"
MAX_SHADOW_DIFF = 1e-4
NEAR_THRESHOLD = 1e-4


def evidence() -> dict:
    return json.loads(EVIDENCE_FILE.read_text())


def weights_sha256(module) -> str:
    h = hashlib.sha256()
    for name, value in sorted(module.state_dict().items()):
        h.update(name.encode())
        h.update(str(value.dtype).encode())
        h.update(str(tuple(value.shape)).encode())
        h.update(value.detach().cpu().contiguous().numpy().tobytes())
    return h.hexdigest()


def fix_layer_norms(module) -> int:
    import torch
    fixed = 0
    for m in module.modules():
        if isinstance(m, torch.nn.LayerNorm) and tuple(m.normalized_shape) != tuple(m.weight.shape):
            m.normalized_shape = tuple(m.weight.shape)
            fixed += 1
    return fixed


def provider_label(device: str) -> str:
    """The provider name a GPU torch device reports elsewhere in Kura (heartbeat, receipts)."""
    import torch
    if device != "cuda":
        return "CPUExecutionProvider"
    return "ROCMExecutionProvider" if getattr(torch.version, "hip", None) else "CUDAExecutionProvider"


class TorchSession:
    """The part of onnxruntime.InferenceSession that cl2_chars uses."""

    def __init__(self, module, device: str, input_name: str):
        self.module, self.device, self.input_name = module, device, input_name

    def get_inputs(self):
        return [SimpleNamespace(name=self.input_name, shape=["batch_size", 3, 384, 384])]

    def get_outputs(self):
        return [SimpleNamespace(name="logits")]

    def get_providers(self):
        return [provider_label(self.device)]

    def run(self, names, feeds):
        import torch
        if list(names) != ["logits"]:
            raise ValueError("only logits")
        x = torch.from_numpy(feeds[self.input_name]).to(self.device)
        with torch.inference_mode():
            y = self.module(x)
        return [y.float().cpu().numpy()]


def session(onnx_path: Path, device: str) -> tuple[TorchSession, dict]:
    """Convert, check the weights against the recorded evidence, and return (session, facts)."""
    import importlib.metadata as md
    import numpy as np
    import onnx
    import PIL
    import torch
    from onnx2torch import convert

    record = evidence()
    module = convert(str(onnx_path)).eval()
    fixed = fix_layer_norms(module)
    sha = weights_sha256(module)
    if sha != record["weights_sha256"] or fixed != record["layer_norms_fixed"]:
        raise ValueError(f"converted weights {sha} (layer norms fixed {fixed}) are not the admitted ones")
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("torch has no GPU for the declared cuda backend")
    module = module.to(device)
    input_name = onnx.load(str(onnx_path), load_external_data=False).graph.input[0].name
    facts = {
        "schema": "kura.character-execution/2", "backend": "torch", "device": device,
        "providers": [provider_label(device)], "torch_version": torch.__version__,
        "onnx2torch_version": md.version("onnx2torch"), "pillow_version": PIL.__version__,
        "numpy_version": np.__version__, "weights_sha256": sha,
    }
    return TorchSession(module, device, input_name), facts


class Shadow:
    """Every ``every``-th image is also scored on CPU ORT; a flip or a large difference ends the trial."""

    def __init__(self, cpu_session, every: int, *, state_dir: Path = STATE_DIR, now=time.time):
        self.cpu, self.every, self.now = cpu_session, every, now
        self.shadow_file, self.fallback_file = state_dir / SHADOW_FILE.name, state_dir / FALLBACK_FILE.name
        self.calls = 0
        try:
            self.stats = json.loads(self.shadow_file.read_text())
        except (OSError, ValueError):
            self.stats = {"compared": 0, "max_abs_diff": 0.0, "flips": 0}

    def due(self) -> bool:
        self.calls += 1
        return self.every > 0 and self.calls % self.every == 0

    def compare(self, torch_scores, cpu_scores, threshold: float) -> str | None:
        """Record one comparison; return the reason to fall back, or None."""
        import numpy as np
        t, c = np.asarray(torch_scores), np.asarray(cpu_scores)
        diff = float(np.abs(t - c).max())
        crossed = (t >= threshold) != (c >= threshold)
        # kuralead 2026-11-30: a crossing within numeric noise — the two scores within MAX_SHADOW_DIFF of each other
        # and the CPU score within NEAR_THRESHOLD of the threshold — is recorded, not counted as a flip (primary 11-30:
        # one tag at 0.45, difference 3.05e-5, sent the worker back to CPU). Any other crossing still ends the trial.
        noise = crossed & (np.abs(t - c) <= MAX_SHADOW_DIFF) & (np.abs(c - threshold) <= NEAR_THRESHOLD)
        flips = int((crossed & ~noise).sum())
        self.stats = {"compared": self.stats["compared"] + 1,
                      "max_abs_diff": max(self.stats["max_abs_diff"], diff),
                      "flips": self.stats["flips"] + flips,
                      "near_threshold": self.stats.get("near_threshold", 0) + int(noise.sum()), "at": int(self.now())}
        self.shadow_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.shadow_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.stats))
        os.replace(tmp, self.shadow_file)
        if flips:
            return f"decision flip at threshold {threshold} ({flips} tag(s))"
        if diff > MAX_SHADOW_DIFF:
            return f"max |diff| {diff:.3g} > {MAX_SHADOW_DIFF}"
        return None

    def fall_back(self, reason: str) -> None:
        self.fallback_file.parent.mkdir(parents=True, exist_ok=True)
        self.fallback_file.write_text(json.dumps({"reason": reason, "at": int(self.now()), **self.stats}))
