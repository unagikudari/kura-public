#!/usr/bin/env python3
"""The watch's probes: named, read-only, typed (kura #180; registry/watch-checks.json references them by name).

    watch_probe.py NAME [--ARG VALUE ...]     prints one JSON value: an int, a bool, or a short token

The watcher (Review's) never runs a free command line: a check names a probe and gives its arguments, which are checked
against the probe's types here and in registry/watch-checks.json. Every probe reads only, has no path or text argument a
check could point elsewhere (places are fixed per probe or chosen from an enumeration), and returns a number, a flag or
a short token — never a file's content, a path, or a secret (Review's lead 12-06: the value is shown on the console).
"""
from __future__ import annotations

import json
import time
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HOME = Path.home()
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state")
QUEUE = HOME / "lora-data" / "queue"
TOKEN = re.compile(r"^[0-9a-f]{7,12}$")

# a pending list per sender: an enumeration, never a free path
PENDING = {
    "lora-queue-outbox": QUEUE / "outbox" / "kuralead.pending",
    "lead-send": STATE / "kura" / "lead-send" / "pending.jsonl",
}
REFS = ("origin/main",)
# kura #528: the tmpfs mounts whose use is watched (RAM: over half full squeezes the machine)
TMPFS = {"tmp": Path("/tmp"), "run-user": Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")}
# kura #460: a hand-run backup's last success (scripts/backup_stamp.py), one file per backup
BACKUPS = ("library-recovery", "claim-storage")
NEVER = 100000


def _lines(p: Path) -> int:
    try:
        return sum(1 for l in p.read_text(errors="replace").splitlines() if l.strip())
    except OSError:
        return 0


def pending_count(which: str) -> int:
    """How many sends wait for resend in the named pending list."""
    return _lines(PENDING[which])


def herdr_agent_present(session: str, agent: str, run=subprocess.run) -> bool:
    """Whether the message switchboard's session knows an agent by this name."""
    r = run([str(HOME / ".local/bin/herdr"), "--session", session, "agent", "list"], capture_output=True, text=True,
            timeout=20)
    agents = json.loads(r.stdout)["result"]["agents"]
    return any(a.get("name") == agent for a in agents)


def _marks(q: Path) -> list[str]:
    return sorted(p.name[: -len(".running")] for p in (q / "run").glob("*.running"))


def lora_training(q: Path = QUEUE) -> int:
    """Jobs in training: marked running, neither trained nor waiting."""
    return sum(1 for n in _marks(q) if not (q / "run" / f"{n}.trained").exists() and not (q / "run" / f"{n}.waiting").exists())


def _job_processes() -> set[str]:
    out = set()
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) >= 2 and argv[0].endswith(b"bash"):
            m = re.fullmatch(rb"pending/([0-9]+-[^/]+)\.sh", argv[1])
            if m:
                out.add(m.group(1).decode())
    return out


def _unit_active(name: str) -> bool:
    return subprocess.run(["systemctl", "--user", "is-active", "-q", f"lora-job-{name}"], timeout=10).returncode == 0


def lora_unbacked(q: Path = QUEUE, procs=_job_processes, active=_unit_active) -> int:
    """Marks the queue keeps that no process backs, and job processes with no mark (started/ended told, not true)."""
    running, marks = procs(), set(_marks(q))
    return sum(1 for n in marks if n not in running and not active(n)) + len(running - marks)


def owner_scripts(state: Path = STATE) -> int:
    """Scripts written for the owner to run (the watcher reds on an increase)."""
    return sum(1 for _ in (state / "kura").glob("owner-*.sh"))


def api_commit(port: int) -> str:
    """The commit the local API serves (/api/build)."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/build", timeout=10) as r:
        c = json.load(r)["commit"]
    return c[:8]


def git_ref(ref: str) -> str:
    """The commit a ref of the local Kura checkout names."""
    r = subprocess.run(["git", "-C", str(HOME / "kura"), "rev-parse", "--short=8", ref], capture_output=True, text=True,
                       timeout=10)
    return r.stdout.strip()


def backup_age_days(which: str, now: float | None = None) -> int:
    """Whole days since the backup last succeeded; NEVER when no success is recorded."""
    from datetime import datetime
    try:
        at = datetime.fromisoformat(json.loads((STATE / "kura" / "backup-last-success" / f"{which}.json").read_text())["at"])
    except (OSError, ValueError, KeyError):
        return NEVER
    import time as _t
    return max(0, int(((now if now is not None else _t.time()) - at.timestamp()) // 86400))


def tmpfs_used_pct(which: str) -> int:
    """Whole percent of the tmpfs mount in use (kura #528: /tmp and /run/user are RAM)."""
    import shutil
    u = shutil.disk_usage(TMPFS[which])
    return int(u.used * 100 // u.total) if u.total else 0
# kura #21 (the lead 12-07): the owner's morning report. The training queue's idle report (kura-lora ops/queue/
# idle_report.py, primary-cc-2's) by its installed path — fixed here, never an argument — and its reasons, the only keys a
# minutes_by_reason value may carry.
IDLE_REPORT = HOME / ".cache/kura-extensions/lora/ops/queue/idle_report.py"
IDLE_REASONS = ("学習", "熱", "owner使用", "窓の準備", "確認", "関門・準備", "列待ち", "失敗の後", "列が空")
DAYS = ("yesterday",)


def lora_idle_minutes(day: str, run=subprocess.run) -> dict:
    """Yesterday's training GPU minutes by reason (the idle report's own day default)."""
    r = run([sys.executable, str(IDLE_REPORT), "--json"], capture_output=True, text=True, timeout=100)
    return json.loads(r.stdout)["minutes"]
def learning_alarm_jobs(port: int) -> int:
    """Learning jobs in either alarm (refused in a row, or measuring too long): /api/health/learning-alarms (#180)."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health/learning-alarms", timeout=30) as r:
        a = json.load(r)
    return int(a["refused"]) + int(a["measuring_too_long"])


# #436 (the lead 12-07): the live-database tests run once a day apart from the suite (scripts/live_db_checks.py)
LIVE_DB_STATE = HOME / ".local/state/kura/live-db-checks.json"
LIVE_DB_RUNS = ("daily",)


def live_db_failures(which: str, now: float | None = None, state: Path = LIVE_DB_STATE) -> int:
    """Failed live-database tests in the last daily run, plus 1 when there is no run in the last 36 h."""
    now = time.time() if now is None else now
    try:
        d = json.loads(state.read_text())
    except (OSError, ValueError):
        return 1
    return int(d.get("failed", 0)) + (1 if now - float(d.get("at_epoch", 0)) > 36 * 3600 else 0)


# name → (function, {arg: type or enumeration}, output kind)
PROBES = {
    "pending_count": (pending_count, {"which": tuple(PENDING)}, "count"),
    "herdr_agent_present": (herdr_agent_present, {"session": "name", "agent": "name"}, "flag"),
    "lora_training": (lora_training, {}, "count"),
    "lora_unbacked": (lora_unbacked, {}, "count"),
    "owner_scripts": (owner_scripts, {}, "count"),
    "api_commit": (api_commit, {"port": "port"}, "token"),
    "learning_alarm_jobs": (learning_alarm_jobs, {"port": "port"}, "count"),
    "git_ref": (git_ref, {"ref": REFS}, "token"),
    "backup_age_days": (backup_age_days, {"which": BACKUPS}, "count"),
    "live_db_failures": (live_db_failures, {"which": LIVE_DB_RUNS}, "count"),
    "tmpfs_used_pct": (tmpfs_used_pct, {"which": tuple(TMPFS)}, "count"),
    "lora_idle_minutes": (lora_idle_minutes, {"day": DAYS}, "minutes_by_reason"),
}


def typed(kind, value: str):
    if isinstance(kind, tuple):
        if value not in kind:
            raise ValueError(f"one of {', '.join(kind)}")
        return value
    if kind == "name":
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
            raise ValueError("a short lower-case name")
        return value
    if kind == "port":
        n = int(value)
        if not 1024 <= n <= 65535:
            raise ValueError("a port 1024–65535")
        return n
    raise ValueError(f"unknown type {kind}")


def output_ok(kind: str, v) -> bool:
    return {"count": lambda: isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**6,
            "flag": lambda: isinstance(v, bool),
            "token": lambda: isinstance(v, str) and bool(TOKEN.fullmatch(v)),
            # kura #21: an object of declared reasons only, each a whole number of minutes in a day
            "minutes_by_reason": lambda: isinstance(v, dict) and set(v) <= set(IDLE_REASONS) and all(
                isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 1440 for n in v.values())}[kind]()


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] not in PROBES:
        print(__doc__ + "\nprobes: " + ", ".join(PROBES), file=sys.stderr)
        return 2
    fn, types, out = PROBES[a[0]]
    pairs = a[1:]
    if len(pairs) % 2 or any(not k.startswith("--") for k in pairs[::2]):
        print("arguments are --name value pairs", file=sys.stderr)
        return 2
    given = {k[2:]: v for k, v in zip(pairs[::2], pairs[1::2])}
    if set(given) != set(types):
        print(f"{a[0]} takes {sorted(types)}", file=sys.stderr)
        return 2
    try:
        kw = {k: typed(types[k], v) for k, v in given.items()}
    except ValueError as exc:
        print(f"{a[0]}: {exc}", file=sys.stderr)
        return 2
    v = fn(**kw)
    if not output_ok(out, v):
        print(f"{a[0]}: output is not a {out}", file=sys.stderr)
        return 1
    print(json.dumps(v, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
