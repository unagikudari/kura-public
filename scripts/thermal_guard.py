#!/usr/bin/env python3
# Description: pause Kura's tagger work on this node while the CPU is too hot, resume once it has cooled.
# Kind: daemon (systemd user unit kura-thermal-guard.service, rendered from tagger/deploy/nodes.json)
# Effects: raises/refreshes/removes the worker's thermal yield flag; freezes/thaws matching user units;
#          writes ~/.local/state/kura-tagger/thermal-guard.json
# Requires: /sys/class/hwmon; systemctl --user (freeze/thaw needs cgroup v2)
# Runs-on: nodes whose nodes.json entry declares "thermal_guard" (p52 2026-11-29)
"""thermal_guard.py — Kura yields the CPU before the machine gets hot (kawalead 2026-11-29).

p52 is shared with Review's test host, which stops its own tests at 95 °C; Kura stops first, at
90 °C. Two levers, both reversible and both Kura's own:

* the tagger worker's thermal yield flag (``--flag``; the worker reads it as
  ``KURA_TAGGER_YIELD_THERMAL_FLAG``, tagger/gpu_yield.py): while it exists the worker finishes
  the image in hand, exits cleanly and waits without loading models. The guard refreshes it
  every tick while hot (a flag older than 3 h is ignored, so a dead guard cannot park the
  worker), and removes it once cool.
* ``systemctl --user freeze`` of matching units (``--freeze``, e.g. ``kura-learning-*.service``,
  the learning jobs primary dispatches here): they stop using the CPU in place and continue from
  where they were after ``thaw``. Units frozen by an earlier guard are thawed on start when cool.

Hysteresis with a hold: paused once the sensor has stayed at ``--pause-c`` or above for
``--hold-s`` seconds, or at once at ``--immediate-c`` and above (95 C: where Review stops its
tests; the hold only absorbs wobble just over the pause line), resumed once it has stayed at ``--resume-c`` or below as long. primary's Tctl
spikes (95 C then 77 C ten seconds apart, 2026-11-29) and each yield costs the worker about 45 s
of model loading, so a single reading decides nothing. A sensor that cannot be read changes
nothing (the last state holds) and is reported in the state file.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HWMON = Path("/sys/class/hwmon")
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger" / "thermal-guard.json"


def read_celsius(sensor: str, root: Path = HWMON) -> float | None:
    """``name`` or ``name:label`` of a hwmon chip (coretemp:Package id 0, k10temp:Tctl)."""
    name, _, label = sensor.partition(":")
    for chip in sorted(root.glob("hwmon*")):
        try:
            if (chip / "name").read_text().strip() != name:
                continue
            inputs = sorted(chip.glob("temp*_input"))
            if label:
                inputs = [i for i in inputs
                          if (chip / i.name.replace("_input", "_label")).is_file()
                          and (chip / i.name.replace("_input", "_label")).read_text().strip() == label]
            if inputs:
                return int(inputs[0].read_text().strip()) / 1000
        except (OSError, ValueError):
            continue
    return None


def read_hottest(sensors: str, root: Path = HWMON) -> float | None:
    """The hottest of comma-separated sensors (``k10temp:Tctl,amdgpu:edge``); None only when none is readable.
    kuralead 2026-12-04: primary's limit is the hotter of CPU and GPU — Tctl alone read 95 C while the GPU edge was 99 C."""
    values = [c for c in (read_celsius(s.strip(), root) for s in sensors.split(",") if s.strip()) if c is not None]
    return max(values) if values else None


class Hold:
    """``decide`` with a hold time: a temperature must persist ``hold_s`` before it counts."""

    def __init__(self, pause_c: float, resume_c: float, hold_s: float, immediate_c: float | None = None):
        self.pause_c, self.resume_c, self.hold_s = pause_c, resume_c, hold_s
        self.immediate_c = immediate_c  # at or above: pause at once (kuralead: the hold is for low wobble only)
        self.paused, self.hot_since, self.cool_since = False, None, None

    def step(self, celsius: float | None, now: float) -> bool:
        if celsius is None:
            return self.paused
        if celsius >= self.pause_c:
            self.cool_since = None
            self.hot_since = now if self.hot_since is None else self.hot_since
            if now - self.hot_since >= self.hold_s or (
                    self.immediate_c is not None and celsius >= self.immediate_c):
                self.paused = True
        elif celsius <= self.resume_c:
            self.hot_since = None
            self.cool_since = now if self.cool_since is None else self.cool_since
            if now - self.cool_since >= self.hold_s:
                self.paused = False
        else:
            self.hot_since = self.cool_since = None
        return self.paused


def decide(hot: bool, celsius: float | None, pause_c: float, resume_c: float) -> bool:
    if celsius is None:
        return hot
    if celsius >= pause_c:
        return True
    if celsius <= resume_c:
        return False
    return hot


def systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)


def matching_units(patterns: list[str], run=systemctl) -> dict[str, str]:
    """{unit: FreezerState} of loaded units matching any pattern."""
    if not patterns:
        return {}
    listed = run("list-units", "--all", "--plain", "--no-legend", "--type=service", *patterns).stdout
    units = [line.split()[0] for line in listed.splitlines() if line.strip()]
    units = [u for u in units if any(fnmatch.fnmatch(u, p) for p in patterns)]
    out = {}
    for unit in units:
        props = dict(line.split("=", 1) for line in run(
            "show", unit, "-p", "ActiveState", "-p", "FreezerState").stdout.splitlines() if "=" in line)
        if props.get("ActiveState") in ("active", "activating", "reloading"):
            out[unit] = props.get("FreezerState", "running")
    return out


def act(hot: bool, celsius: float | None, flags: list[str], patterns: list[str], *, run=systemctl,
        now=time.time) -> dict:
    for flag in flags:
        path = Path(flag)
        if hot:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"thermal {celsius}\n")  # rewritten every tick: its mtime is the refresh
        else:
            path.unlink(missing_ok=True)
    frozen, thawed = [], []
    for unit, state in matching_units(patterns, run).items():
        if hot and state == "running" and run("freeze", unit).returncode == 0:
            frozen.append(unit)
        elif not hot and state in ("frozen", "freezing") and run("thaw", unit).returncode == 0:
            thawed.append(unit)
    return {"frozen": frozen, "thawed": thawed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sensor", required=True, help="hwmon name or name:label, e.g. 'coretemp:Package id 0'; "
                    "comma-separated for the hottest of several (k10temp:Tctl,amdgpu:edge)")
    ap.add_argument("--pause-c", type=float, required=True)
    ap.add_argument("--resume-c", type=float, required=True)
    ap.add_argument("--flag", action="append", default=[], help="yield flag file to raise while hot")
    ap.add_argument("--freeze", action="append", default=[], help="user unit pattern to freeze while hot")
    ap.add_argument("--interval", type=float, default=10.0)
    ap.add_argument("--hold-s", type=float, default=30.0, help="seconds a temperature must persist")
    ap.add_argument("--immediate-c", type=float, default=None,
                    help="at or above this, pause without waiting for the hold (e.g. Review's 95 C test stop)")
    ap.add_argument("--state", default=str(STATE))
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    if args.resume_c >= args.pause_c:
        ap.error("--resume-c must be below --pause-c")
    state_path = Path(args.state)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    hold = Hold(args.pause_c, args.resume_c, args.hold_s, args.immediate_c)
    hot = False
    while True:
        celsius = read_hottest(args.sensor)
        was = hot
        hot = hold.step(celsius, time.monotonic())
        changes = act(hot, celsius, args.flag, args.freeze)
        if hot != was or changes["frozen"] or changes["thawed"]:
            print(json.dumps({"celsius": celsius, "paused": hot, **changes}), flush=True)
        doc = {"schema": "kura-thermal-guard/1", "observed_at": int(time.time()), "sensor": args.sensor,
               "celsius": celsius, "pause_c": args.pause_c, "resume_c": args.resume_c,
               "hold_s": args.hold_s, "paused": hot,
               "sensor_readable": celsius is not None}
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc))
        os.replace(tmp, state_path)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
