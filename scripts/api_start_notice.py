#!/usr/bin/env python3
# Description: say who stopped kura-api and why it started again (kuralead 2026-11-29)
# Kind: hook (ExecStopPost / ExecStartPre of kura-api.service, from systemd/user/kura-api.service.d)
# Effects: writes ~/.local/state/kura/api-last-stop.json; on start hands one line to
#          ~/.config/kura/deploy-notify (node-local) and to the journal
# Runs-on: every node that runs kura-api
"""Owner 2026-11-29: the evening's 500s came from manual restarts of kura-api. The rule is that
primary's API changes by reload only (scripts/kura_api_reload.py); this hook makes a restart visible.

* ``stop`` runs while the caller of ``systemctl restart/stop`` is still waiting for its job,
  so the caller's process chain (command lines and working directories) is recorded with
  systemd's result for the stop.
* ``start`` names the reason: ``planned`` when kura_api_reload.py's migration restart left its
  marker, ``crash`` when the last stop was not asked for, otherwise ``manual`` with the caller.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"
LAST_STOP = STATE / "api-last-stop.json"
PLANNED = STATE / "api-planned-start.json"
NOTIFY = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kura" / "deploy-notify"
PROC = Path("/proc")


def _read(path: Path) -> str:
    try:
        return path.read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""


def chain(pid: int, proc: Path = PROC, depth: int = 6) -> list[dict]:
    """pid and its ancestors: command line and working directory."""
    out = []
    while pid > 1 and len(out) < depth:
        cmd = _read(proc / str(pid) / "cmdline")
        try:
            cwd = os.readlink(proc / str(pid) / "cwd")
        except OSError:
            cwd = ""
        out.append({"pid": pid, "cmd": cmd[:160], "cwd": cwd})
        stat = _read(proc / str(pid) / "stat")
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            break
    return out


def callers(unit: str = "kura-api", proc: Path = PROC) -> list[list[dict]]:
    """Every live `systemctl ... (restart|stop|try-restart) ... kura-api` and its ancestors."""
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        cmd = _read(entry / "cmdline")
        words = cmd.split()
        if (words and words[0].endswith("systemctl") and unit in cmd
                and any(w in ("restart", "stop", "try-restart", "reload-or-restart", "kill") for w in words)):
            found.append(chain(int(entry.name), proc))
    return found


def who(found: list[list[dict]]) -> str:
    if not found:
        return "unknown (no waiting systemctl caller — a crash, a timer, or `systemctl --no-block`)"
    c = found[0]
    first = c[0]["cmd"]
    shell_dir = next((p["cwd"] for p in c[1:] if p["cwd"]), c[0]["cwd"])
    agent = next((p["cmd"] for p in c[1:] if any(k in p["cmd"] for k in ("claude", "codex", "herdr", "node", "sshd"))), "")
    return f"`{first}` from {shell_dir or '?'}" + (f" (under {agent[:60]})" if agent else "")


def stop(now=time.time) -> dict:
    doc = {"schema": "kura-api-stop/1", "at": int(now()),
           "service_result": os.environ.get("SERVICE_RESULT"), "exit_code": os.environ.get("EXIT_CODE"),
           "exit_status": os.environ.get("EXIT_STATUS"), "callers": callers()}
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = LAST_STOP.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc))
    os.replace(tmp, LAST_STOP)
    return doc


def reason(last: dict | None, planned: dict | None, now: float) -> tuple[str, str]:
    if planned and now - float(planned.get("at") or 0) < 1800:
        return "planned", planned.get("why") or "kura_api_reload.py migration restart"
    if not last or now - float(last.get("at") or 0) > 600:
        return "boot", "no stop recorded in the last 10 minutes (first start, or the node booted)"
    if last.get("callers"):
        return "manual", "stopped by " + who(last["callers"])
    if last.get("service_result") not in (None, "", "success"):
        return "crash", f"service result {last.get('service_result')} ({last.get('exit_code')} {last.get('exit_status')})"
    return "manual", "stopped by " + who([])


def start(now=time.time, run=subprocess.run) -> str:
    def load(p: Path):
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None
    kind, why = reason(load(LAST_STOP), load(PLANNED), now())
    PLANNED.unlink(missing_ok=True)
    host = socket.gethostname().split(".")[0]
    line = f"kura-api on {host} is starting — {kind}: {why}"
    if kind == "manual":
        line += " — rule: change primary's API by scripts/kura_api_reload.py only (no systemctl restart/stop)"
    print(line, flush=True)
    if kind != "boot" and os.access(NOTIFY, os.X_OK):
        try:
            run([str(NOTIFY), line], timeout=30, capture_output=True)
        except Exception:
            pass
    return line


if __name__ == "__main__":
    try:
        (stop if sys.argv[1:] == ["stop"] else start)()
    except Exception as exc:          # a hook never keeps the API from starting or stopping
        print(f"api_start_notice: {type(exc).__name__}: {exc}", file=sys.stderr)
    sys.exit(0)
