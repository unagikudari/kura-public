"""The tagger worker gives up the GPU when something with priority needs it (2026-11-29).

Two claimants, one contract:

* **The owner's ComfyUI generations** (``KURA_TAGGER_YIELD_COMFYUI``, the ComfyUI base URL;
  desk). Busy = a prompt running or queued; ComfyUI unreachable counts as idle.
* **The node's thermal guard** (``KURA_TAGGER_YIELD_THERMAL_FLAG``, a file path; p52, primary's
  second worker — scripts/thermal_guard.py). Raised and refreshed while the CPU is above the
  node's pause temperature, removed once it has cooled. Its own file, because the trial
  dispatcher clears the trial flag when a trial is collected.
* **A worker trial on this node** (``KURA_TAGGER_YIELD_FLAG``, a file path; nodec). The trial
  dispatcher (tagger/worker_trial_dispatch.py) raises the flag when the trial is waiting for
  VRAM the worker holds, and clears it once the trial's result is collected. A flag older than
  ``KURA_TAGGER_YIELD_FLAG_MAX_S`` (default 3 h, well past a trial's 1 h deadline) is stale and
  ignored, so a lost flag cannot park the worker forever.

The worker checks ``should_yield`` before each image and exits cleanly when it is true, which
frees every byte of VRAM it held. On start, before any model is loaded,
``wait_from_environment`` holds it: until ComfyUI has been idle for
``KURA_TAGGER_YIELD_QUIET_S`` seconds (default 120), and while the flag is raised. While it
waits on the flag it writes ``<flag>.yielded``, which tells the dispatcher that the worker is
out of the way even though its unit is active. In-process, not ExecStartPre:
``systemctl restart`` (the deploy, the pull tick) waits for ExecStartPre and would block.

Neither variable set: never yields (every other node). Stdlib only.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ENV_URL = "KURA_TAGGER_YIELD_COMFYUI"
ENV_QUIET = "KURA_TAGGER_YIELD_QUIET_S"
ENV_FLAG = "KURA_TAGGER_YIELD_FLAG"
ENV_FLAG_MAX = "KURA_TAGGER_YIELD_FLAG_MAX_S"
ENV_THERMAL_FLAG = "KURA_TAGGER_YIELD_THERMAL_FLAG"
ENV_LEARNING_FLAG = "KURA_TAGGER_YIELD_LEARNING_FLAG"
ACK_SUFFIX = ".yielded"


def comfyui_busy(url: str, *, timeout: float = 3.0, opener=urllib.request.urlopen) -> bool:
    """True when ComfyUI has a prompt running or pending; unreachable or malformed = idle."""
    try:
        with opener(f"{url.rstrip('/')}/queue", timeout=timeout) as response:
            queue = json.loads(response.read())
    except Exception:  # noqa: BLE001 -- ComfyUI down: nothing is generating
        return False
    if not isinstance(queue, dict):
        return False
    return bool(queue.get("queue_running")) or bool(queue.get("queue_pending"))


def flag_raised(path: str, *, max_age_s: float = 3 * 3600, now=time.time) -> bool:
    """True when the yield flag exists and is not stale."""
    if not path:
        return False
    try:
        return now() - os.stat(path).st_mtime <= max_age_s
    except OSError:
        return False


def _flag_max(environ) -> float:
    return float(environ.get(ENV_FLAG_MAX, str(3 * 3600)))


def paths(value) -> list[str]:
    """A flag setting may name several files, ':'-separated (trainer 2026-12-01: the learning flag is both the
    measurement job's own flag and the LoRA training window's); each is waited on and acknowledged on its own."""
    return [f for f in (value or "").split(":") if f]


def _flags(environ) -> list[str]:
    return [f for env in (ENV_FLAG, ENV_THERMAL_FLAG, ENV_LEARNING_FLAG) for f in paths(environ.get(env, ""))]


def _any_raised(value, *, max_age_s, now) -> bool:
    return any(flag_raised(f, max_age_s=max_age_s, now=now) for f in paths(value))


REASONS = {
    "comfyui": "the owner's ComfyUI is generating",
    "trial": "a worker trial on this node needs the GPU (trial yield flag)",
    "thermal": "the node is too hot (thermal guard)",
    "learning": "a learning job on this node needs the GPU",
}


# Stable codes for the status file's wait_reason (kawalead 2026-12-04: comfyui_busy whenever the owner's ComfyUI holds
# the GPU); the REASONS text goes in its detail.
WAIT_CODES = {"comfyui": "comfyui_busy", "trial": "yield_flag", "thermal": "thermal", "learning": "learning_job"}


def yield_reason(environ=os.environ, *, busy=comfyui_busy, now=time.time) -> str | None:
    """Which claimant wants the worker out of the way, or None (see REASONS)."""
    max_age = _flag_max(environ)
    if _any_raised(environ.get(ENV_THERMAL_FLAG, ""), max_age_s=max_age, now=now):
        return "thermal"
    url = environ.get(ENV_URL, "")
    if url and busy(url):
        return "comfyui"
    if _any_raised(environ.get(ENV_FLAG, ""), max_age_s=max_age, now=now):
        return "trial"
    if _any_raised(environ.get(ENV_LEARNING_FLAG, ""), max_age_s=max_age, now=now):
        return "learning"
    return None


THERMAL_RIDE_OUT_S = 120.0


def ride_out_thermal(environ=os.environ, *, max_s=THERMAL_RIDE_OUT_S, sleep=time.sleep, now=time.time) -> bool:
    """While only the thermal guard's flag is up, wait with the models loaded; True once it clears.

    kuralead 2026-12-04: a short peak (primary's judge took the GPU edge to 97 C for ~5 s each request) made the worker
    exit and spend ~7 minutes reloading its models every time — 28 images a minute became 1. Waiting in process resumes
    the moment the peak is gone. Heat that persists past ``max_s`` (2 minutes) still ends in an exit, which frees the
    GPU memory and lets the node cool as before. False: still hot after ``max_s`` — the caller exits."""
    from . import status_file
    max_age = _flag_max(environ)
    start = now()
    while _any_raised(environ.get(ENV_THERMAL_FLAG, ""), max_age_s=max_age, now=now):
        if now() - start >= max_s:
            return False
        try:
            status_file.write("waiting", wait_reason="thermal",
                              detail=f"thermal guard flag up for {int(now() - start)} s; models stay loaded "
                                     f"(exit after {int(max_s)} s)")
        except Exception:  # noqa: BLE001 - a status file never stops the wait
            pass
        sleep(5)
    return True


def should_yield(environ=os.environ, *, busy=comfyui_busy, now=time.time) -> bool:
    return yield_reason(environ, busy=busy, now=now) is not None


def wait_until_idle(url: str, quiet_s: float, *, busy=comfyui_busy, sleep=time.sleep,
                    clock=time.monotonic, poll_s: float = 10.0, log=print) -> None:
    """Return once ComfyUI has been idle for ``quiet_s`` seconds in a row."""
    from . import status_file
    idle_since = None
    announced = False
    while True:
        status_file.write("waiting", wait_reason="comfyui_busy",
                          detail="the owner's ComfyUI is generating, or finished less than the quiet time ago")
        if busy(url):
            idle_since = None
            if not announced:
                log(f"[gpu-yield] ComfyUI at {url} is generating — the tagger waits", flush=True)
                announced = True
        else:
            idle_since = clock() if idle_since is None else idle_since
            if clock() - idle_since >= quiet_s:
                if announced:
                    log(f"[gpu-yield] ComfyUI idle for {quiet_s:.0f}s — the tagger starts", flush=True)
                return
        sleep(poll_s)


def wait_for_flag(path: str, max_age_s: float, *, sleep=time.sleep, now=time.time,
                  poll_s: float = 15.0, log=print, label: str = "yield", others=()) -> None:
    """Hold while the yield flag is raised, acknowledging it in ``<flag>.yielded``.

    Every other flag in ``others`` raised meanwhile is acknowledged too: the worker is already off the GPU.
    (trainer 2026-12-02 03:39: waiting on the judge's flag, the worker never acknowledged the measurement's,
    so the measurement sat out its whole 10-minute wait before it stopped the judge and launched.)"""
    if not flag_raised(path, max_age_s=max_age_s, now=now):
        return
    acked = {path}
    log(f"[gpu-yield] {label} flag {path} raised — the tagger waits without loading models", flush=True)
    from . import status_file
    try:
        while flag_raised(path, max_age_s=max_age_s, now=now):
            status_file.write("waiting", wait_reason={"thermal guard": "thermal", "learning job": "learning_job"}.get(label, "yield_flag"),
                              detail=f"{label} flag raised ({Path(path).name})")
            for flag in (path, *others):
                if flag == path or flag_raised(flag, max_age_s=max_age_s, now=now):
                    acked.add(flag)
                    Path(flag + ACK_SUFFIX).write_text(str(os.getpid()))  # refreshed: a live acknowledgement
            sleep(poll_s)
    finally:
        for flag in acked:
            Path(flag + ACK_SUFFIX).unlink(missing_ok=True)
    log(f"[gpu-yield] {label} flag cleared — the tagger starts", flush=True)


def wait_from_environment(environ=os.environ, **kw) -> None:
    """The worker's start: wait until nothing with priority needs the GPU, else return at once."""
    url, flags = environ.get(ENV_URL, ""), _flags(environ)
    while True:
        for flag in flags:
            wait_for_flag(flag, _flag_max(environ),
                          label=("thermal guard" if flag in paths(environ.get(ENV_THERMAL_FLAG))
                                 else "learning job" if flag in paths(environ.get(ENV_LEARNING_FLAG))
                                 else "trial"),
                          others=[f for f in flags if f != flag],
                          **{k: v for k, v in kw.items() if k in ("sleep", "now", "log")})
        if url:
            wait_until_idle(url, float(environ.get(ENV_QUIET, "120")),
                            **{k: v for k, v in kw.items() if k in ("busy", "sleep", "clock", "log")})
        # ComfyUI went quiet while the flags were down; a flag raised meanwhile still holds us.
        if not any(flag_raised(f, max_age_s=_flag_max(environ), now=kw.get("now", time.time)) for f in flags):
            return


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["wait"]:
        print("usage: python -m tagger.gpu_yield wait", file=sys.stderr)
        return 2
    wait_from_environment()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
