"""The full pipeline's torch models on the node's GPU, checked against the CPU (kuralead 2026-12-04).

primary's full worker ran everything on one CPU core: 90 s an image, 48 s of it the content heads, 13 s wd14-fixed and 3 s
the smegma model — all torch, loaded on the CPU and never moved. With KURA_TAGGER_DEVICE=cuda a GPU copy of each model
answers, and the CPU original (kept as loaded) is the shadow, as for the character model (tagger/cl2_torch.py):

* every KURA_TORCH_SHADOW_EVERY-th call of each model (10 while being proved, 50 once it has) the CPU answers too;
* a probability that differs by more than TOLERANCE, a different class, or running out of GPU memory sends the
  process back to the CPU for good, recorded in FALLBACK_FILE (the worker keeps going; a restart stays on CPU until
  the file is removed);
* the comparisons are counted in SHADOW_FILE (compared, max difference) for the decision to go from 10 to 50.

The answers are probabilities (or a class index); `run(model, fn)` calls fn(model, device) -> tuple of numbers.
"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

TOLERANCE = 1e-3
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger"
FALLBACK_FILE = STATE_DIR / "full-torch-fallback.json"
SHADOW_FILE = STATE_DIR / "full-torch-shadow.json"

_gpu: dict[int, object] = {}
_calls: dict[int, int] = {}
_stats = {"compared": 0, "max_abs_diff": 0.0, "class_changes": 0}
_state = {"active": None}


def active() -> bool:
    if _state["active"] is None:
        want = os.environ.get("KURA_TAGGER_DEVICE", "cpu") == "cuda"
        ok = False
        if want and not FALLBACK_FILE.exists():
            try:
                import torch
                ok = torch.cuda.is_available()
            except ImportError:
                ok = False
        _state["active"] = ok
    return _state["active"]


def shadow_every() -> int:
    raw = os.environ.get("KURA_TORCH_SHADOW_EVERY", "10")
    return max(1, int(raw)) if raw.isdecimal() else 10


def fall_back(reason: str) -> None:
    _state["active"] = False
    _gpu.clear()
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        FALLBACK_FILE.write_text(json.dumps({"at": time.time(), "reason": reason[:300], **_stats}))
    except OSError:
        pass
    print(f"[kura-tagger] full torch back on CPU for good: {reason[:200]}", flush=True)


def _record() -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SHADOW_FILE.write_text(json.dumps({**_stats, "at": time.time(), "every": shadow_every()}))
    except OSError:
        pass


def run(model, fn):
    """fn(model, device) -> tuple of floats/ints. GPU copy when active, CPU original as shadow and fallback."""
    if model is None or not active():
        return fn(model, "cpu")
    key = id(model)
    try:
        gpu = _gpu.get(key)
        if gpu is None:
            gpu = _gpu[key] = copy.deepcopy(model).to("cuda").eval()
        out = fn(gpu, "cuda")
    except RuntimeError as exc:          # out of memory or a kernel the GPU lacks
        fall_back(f"{type(exc).__name__}: {exc}")
        return fn(model, "cpu")
    _calls[key] = _calls.get(key, 0) + 1
    if _calls[key] % shadow_every() == 1 or shadow_every() == 1:
        ref = fn(model, "cpu")
        diffs = [abs(float(a) - float(b)) for a, b in zip(out, ref) if isinstance(a, float)]
        classes = [a == b for a, b in zip(out, ref) if isinstance(a, int)]
        _stats["compared"] += 1
        _stats["max_abs_diff"] = max([_stats["max_abs_diff"], *diffs])
        _stats["class_changes"] += classes.count(False)
        _record()
        if (diffs and max(diffs) > TOLERANCE) or not all(classes):
            fall_back(f"GPU differs from CPU: max diff {max(diffs or [0]):.2e}, class changed {not all(classes)}")
            return ref
    return out
