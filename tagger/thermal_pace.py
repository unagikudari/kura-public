"""Thermal pacing shared by Kura's GPU/CPU work on a node (owner 2026-12-04 via kawalead/kuralead: 「超えないように
作業を継続できるようにして」 — keep working, slower when hot, instead of stopping and waiting).

Temperature is the hottest of the CPU package (k10temp Tctl / coretemp), the amdgpu edge sensor and the NVIDIA GPU
(nvidia-smi). Every consumer on the node — the tagger's claim loop, the judge's batch, measurements, one-off jobs —
reads one shared pace from ~/.local/state/kura/thermal-pace.json, adjusted at most every ADJUST_EVERY_S:

  above TARGET_C (80)        the pause between work units grows ×STEP_UP (at least 1 s), parallelism shrinks
  below RESUME_C (78)        the pause shrinks ×STEP_DOWN back to nothing
  MIN_SPEED_C (85) for a minute   the slowest pace (MAX_INTERVAL_S between units, one at a time)
  PAUSE_C (90)               paused until it cools below MIN_SPEED_C (the thermal guard also freezes at its own line)

No root and no systemd: a consumer calls ``pace()`` before each unit of work (or ``python -m tagger.thermal_pace wait``
from a shell script) and ``parallel(n)`` for how many to run at once. Stdlib only.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

TARGET_C = 80.0
RESUME_C = 78.0   # kuralead 2026-12-04: 75 held nodeb at the slowest pace at 75.0 C; 80 would wobble
MIN_SPEED_C = 85.0
PAUSE_C = 90.0
MAX_INTERVAL_S = 30.0
STEP_UP = 1.5
STEP_DOWN = 0.8
ADJUST_EVERY_S = 10.0
SUSTAIN_S = 60.0
# Heat that is not Kura's (kuralead 2026-12-04: nodeb held 75 C from another project's test runs while Kura sat at the
# slowest pace for nothing): FOREIGN_WINDOW_S at the slowest pace without the temperature falling FOREIGN_DROP_C means
# slowing Kura does not cool the node — record it, go back to FOREIGN_INTERVAL_S, and do not return to the slowest pace
# for FOREIGN_HOLD_S. The pause line holds throughout.
FOREIGN_WINDOW_S = 300.0
FOREIGN_DROP_C = 1.0
FOREIGN_INTERVAL_S = 5.0
FOREIGN_HOLD_S = 1800.0
HWMON = Path("/sys/class/hwmon")


def thresholds(host: str | None = None, path: Path | None = None) -> dict:
    """This node's lines: nodes.json ``nodes.<host>.thermal_pace`` over the defaults above (primary's: Strix Halo's GPU
    peaks are why primary aims at 80). kuralead/kawalead 2026-12-04: nodeb's declared limit is 95 C, so it slows at 85 and
    is slowest at 90. A missing or unreadable file means the defaults — pacing never fails the work."""
    import socket
    lines = {"target_c": TARGET_C, "resume_c": RESUME_C, "min_speed_c": MIN_SPEED_C, "pause_c": PAUSE_C}
    try:
        if path is None:
            from tagger.node_declaration import path as _declaration_path
            path = _declaration_path()
        node = json.loads(path.read_text())["nodes"].get(host or socket.gethostname()) or {}
        lines.update({k: float(v) for k, v in (node.get("thermal_pace") or {}).items() if k in lines})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return lines
SENSORS = (("k10temp", "Tctl"), ("coretemp", "Package id 0"), ("amdgpu", "edge"))


def state_path() -> Path:
    return Path(os.environ.get("KURA_THERMAL_PACE_STATE")
                or Path.home() / ".local/state/kura/thermal-pace.json")


def hwmon_celsius(root: Path = HWMON) -> dict:
    out = {}
    for chip in sorted(root.glob("hwmon*")):
        try:
            name = (chip / "name").read_text().strip()
        except OSError:
            continue
        for label_file in chip.glob("temp*_label"):
            try:
                label = label_file.read_text().strip()
                value = int((chip / label_file.name.replace("_label", "_input")).read_text()) / 1000
            except (OSError, ValueError):
                continue
            if (name, label) in SENSORS:
                out[f"{name}:{label}"] = max(value, out.get(f"{name}:{label}", value))
    return out


def nvidia_celsius(run=subprocess.run) -> dict:
    try:
        r = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5)
        values = [float(x) for x in r.stdout.split()] if r.returncode == 0 else []
    except (OSError, ValueError, subprocess.SubprocessError):
        values = []
    return {"nvidia:gpu": max(values)} if values else {}


def temperature(*, read_hwmon=hwmon_celsius, read_nvidia=nvidia_celsius) -> tuple[float | None, dict]:
    sensors = {**read_hwmon(), **read_nvidia()}
    return (max(sensors.values()) if sensors else None), sensors


def next_state(state: dict, celsius: float | None, now: float, lines: dict | None = None) -> dict:
    """The pure rule: the new pace from the previous one and the temperature now."""
    t = lines or {}
    target_c, resume_c = t.get("target_c", TARGET_C), t.get("resume_c", RESUME_C)
    min_speed_c, pause_c = t.get("min_speed_c", MIN_SPEED_C), t.get("pause_c", PAUSE_C)
    s = dict(state)
    interval = float(s.get("interval_s") or 0.0)
    if celsius is None:
        s.update(at=now, temp=None)
        return s
    hot_since = s.get("hot_since")
    if celsius >= min_speed_c:
        hot_since = hot_since or now
    else:
        hot_since = None
    if celsius >= pause_c:
        interval, paused = MAX_INTERVAL_S, True
    elif hot_since is not None and now - hot_since >= SUSTAIN_S:
        interval, paused = MAX_INTERVAL_S, False
    elif celsius > target_c:
        interval, paused = min(MAX_INTERVAL_S, max(1.0, interval * STEP_UP)), False
    elif celsius < resume_c:
        interval = interval * STEP_DOWN
        interval, paused = (0.0 if interval < 0.5 else interval), False
    else:
        paused = bool(s.get("paused")) and celsius >= min_speed_c
    # Foreign heat: within the hold the pace never goes past FOREIGN_INTERVAL_S (the pause line still applies).
    foreign = float(s.get("foreign_until") or 0) > now
    if foreign and not paused:
        interval = min(interval, FOREIGN_INTERVAL_S)
    # Slowed past FOREIGN_INTERVAL_S for a window without the temperature falling: the heat is not Kura's. The window
    # counts any slowing past 5 s, not only the slowest pace — on nodec (2026-12-04) another workload's spikes kept the
    # pace swinging between 5 and 30 s at 75 C, 58 % of the worker's time waiting, and the slowest-only check never
    # started. A swing below 5 s ends the window.
    if interval > FOREIGN_INTERVAL_S and not paused and not foreign:
        if s.get("slowest_since") is None:
            s.update(slowest_since=now, slowest_temp=celsius)
        elif now - s["slowest_since"] >= FOREIGN_WINDOW_S and celsius > s["slowest_temp"] - FOREIGN_DROP_C:
            s.update(foreign_until=now + FOREIGN_HOLD_S, foreign_since=now,
                     foreign_detail=f"{int(FOREIGN_WINDOW_S)} s slowed past {FOREIGN_INTERVAL_S:g} s and still "
                                    f"{celsius} C (from {s['slowest_temp']} C): the heat is not Kura's",
                     slowest_since=None, slowest_temp=None)
            interval, hot_since = FOREIGN_INTERVAL_S, None
    elif interval <= FOREIGN_INTERVAL_S:
        s.update(slowest_since=None, slowest_temp=None)
    s.update(interval_s=round(interval, 2), paused=paused, temp=celsius, hot_since=hot_since, at=now,
             foreign=float(s.get("foreign_until") or 0) > now)
    return s


def describe(st: dict) -> str:
    """One line for a status file's wait detail (kawalead reads these)."""
    text = f"{st.get('interval_s', 0)} s between units at {st.get('temp')} C"
    if st.get("paused"):
        text += " (paused)"
    if st.get("foreign"):
        text += f"; foreign heat: {st.get('foreign_detail')} — not slower than {FOREIGN_INTERVAL_S:g} s until " \
                f"{time.strftime('%H:%M', time.localtime(float(st.get('foreign_until') or 0)))}"
    return text


def step(*, now=None, read=None) -> dict:
    """Adjust the shared pace (at most every ADJUST_EVERY_S) and return it. Never raises."""
    now = time.time() if now is None else now
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                state = {}
            if state.get("at") is not None and now - float(state["at"]) < ADJUST_EVERY_S:
                return state
            celsius, sensors = (read or temperature)()
            state = next_state(state, celsius, now, thresholds())
            state["sensors"] = sensors
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state))
            os.replace(tmp, path)
            return state
    except Exception:  # noqa: BLE001 - pacing never stops the work it paces
        return {}


def parallel(n: int, state: dict | None = None) -> int:
    """How many units may run at once out of ``n``: all when cool, one at the slowest pace."""
    s = step() if state is None else state
    interval = float(s.get("interval_s") or 0.0)
    if s.get("paused") or interval >= MAX_INTERVAL_S:
        return 1
    if interval <= 0:
        return n
    return max(1, int(n * (1 - interval / MAX_INTERVAL_S)))


def pace(*, sleep=time.sleep, on_wait=None, now=time.time) -> float:
    """Before a unit of work: wait the current interval, or while paused. Returns the seconds waited.
    ``on_wait(state)`` is told each wait (for a status file: wait_reason=thermal)."""
    waited = 0.0
    while True:
        s = step(now=now())
        if s.get("paused"):
            if on_wait:
                on_wait(s)
            sleep(15)
            waited += 15
            continue
        interval = float(s.get("interval_s") or 0.0)
        if interval > 0:
            if on_wait:
                on_wait(s)
            sleep(interval)
            waited += interval
        return waited


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["wait"]:
        pace()
        return 0
    if argv == ["show"]:
        print(json.dumps(step()))
        return 0
    if len(argv) == 2 and argv[0] == "parallel":
        print(parallel(int(argv[1])))
        return 0
    print("usage: python -m tagger.thermal_pace wait | show | parallel N", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
