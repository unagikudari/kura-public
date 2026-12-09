"""Where a worker's time per image goes (kuralead 2026-11-29: nodec's GPU sat at 9-19% busy).

The worker is serial: fetch, decode, character model, release base (preprocess, then the
forward pass with its device sync), content heads, skin model, completion, throttle sleep.
``StageClock`` sums wall time per stage and, every ``every`` images, logs one line with the
mean per image, each stage's share of the wall time, and the process CPU time per image
(CPU time near wall time with the GPU idle = CPU-bound). The window then starts again.
Stdlib only; a stage that raises is still timed.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager

ENV_EVERY = "KURA_TAGGER_STAGE_EVERY"


class StageClock:
    def __init__(self, every: int | None = None, *, log=print, clock=time.perf_counter,
                 cpu=time.process_time):
        self.every = int(os.environ.get(ENV_EVERY, "50")) if every is None else every
        self.log, self.clock, self.cpu = log, clock, cpu
        self._reset()

    def _reset(self) -> None:
        self.totals: dict[str, float] = {}
        self.images = 0
        self.wall0 = self.cpu0 = None  # the window opens at its first timed stage, not at model load

    def _open(self) -> None:
        if self.wall0 is None:
            self.wall0, self.cpu0 = self.clock(), self.cpu()

    def add(self, name: str, seconds: float) -> None:
        self._open()
        self.totals[name] = self.totals.get(name, 0.0) + seconds

    @contextmanager
    def stage(self, name: str):
        self._open()
        t = self.clock()
        try:
            yield
        finally:
            self.add(name, self.clock() - t)

    def image_done(self) -> None:
        self.images += 1
        if self.every and self.images >= self.every:
            self.log(self.line(), flush=True)
            self._reset()

    def summary(self) -> dict:
        self._open()
        n = max(self.images, 1)
        wall = self.clock() - self.wall0
        stages = {k: v / n for k, v in self.totals.items()}
        stages["other"] = max(0.0, wall / n - sum(stages.values()))
        return {"images": self.images, "wall_s": wall / n, "cpu_s": (self.cpu() - self.cpu0) / n,
                "stages": stages}

    def line(self) -> str:
        s = self.summary()
        wall = s["wall_s"] or 1e-9
        parts = " ".join(f"{k}={v * 1000:.0f}ms({v / wall:.0%})"
                         for k, v in sorted(s["stages"].items(), key=lambda kv: -kv[1]))
        return (f"[stage-timing] n={s['images']} wall={s['wall_s'] * 1000:.0f}ms/img "
                f"cpu={s['cpu_s'] * 1000:.0f}ms/img {parts}")


CLOCK = StageClock()
