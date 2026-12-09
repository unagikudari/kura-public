#!/usr/bin/env python3
"""Sweep the test temporaries nobody uses any more (#528, the lead 12-07; design kura-ops:docs/kura-tmp-528.md).

    kura_tmp_sweep.py [--dry-run] [--hours 24] [--orphan-hours 6]

Hourly (kura-tmp-sweep.timer):
  1. orphaned test clusters — `postgres -D <dir>` whose parent is pid 1 (its test run is gone), older than
     --orphan-hours, with the data dir under a test prefix → pg_ctl stop -m fast;
  2. test trees under those prefixes older than --hours with nothing open in them → removed. pytest-of-<user> itself
     is never removed (a live run uses it), only its pytest-N children by the same rule;
  3. worktrees are not touched: each lane sweeps its own (scripts/kura_wt.py sweep); trees older than 7 days are
     listed in the status for their owners.
Writes ~/.local/state/kura/kura-tmp-sweep.json: what was stopped and removed (names and MB), what was left and why.

12-07 primary's /tmp and /run/user (tmpfs, RAM) held ~30 GB, 19 orphaned clusters among it; available fell to 7 GB.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "kura-tmp-sweep.json"
PG_CTL = os.environ.get("KURA_PG_CTL", "/usr/lib/postgresql/18/bin/pg_ctl")


def kura_tmp() -> Path:
    return Path(os.environ.get("KURA_TMP") or f"/var/tmp/kura-{os.getuid()}")


def test_roots(tmp: Path = Path("/tmp"), vtmp: Path = Path("/var/tmp")) -> list[Path]:
    """The test trees this sweep may remove: known prefixes only, never a whole pytest-of-<user>. On disk: the merge
    suite's trees (kura-mtg-*) and the lanes' short test trees (kt-*) — short because a test cluster's Unix socket lives
    inside the tree and its path may not pass 107 bytes."""
    out = []
    for base, pats in ((tmp, ("merge-test-gate-*", "kura[0-9]*-*", "kura-schema-pg-*", "kura-auth-pg-*")),
                       (vtmp, ("kura-mtg-*", "kt-*"))):
        for pat in pats:
            out += [p for p in base.glob(pat) if p.is_dir() and not p.is_symlink() and _mine(p)]
    out += [p for p in (tmp / f"pytest-of-{getpass.getuser()}").glob("pytest-*") if p.is_dir()
            and re.fullmatch(r"pytest-[0-9]+", p.name)]
    out += [p for p in (kura_tmp() / "test").glob("*/*") if p.is_dir()]
    return sorted(out)


def _mine(p: Path) -> bool:
    try:
        return p.stat().st_uid == os.getuid()
    except OSError:  # gone since the glob
        return False


def under(path: str, roots: list[Path]) -> Path | None:
    for r in roots:
        try:
            Path(path).relative_to(r)
            return r
        except ValueError:
            continue
    return None


def clusters(proc: Path = Path("/proc")) -> list[dict]:
    """Postmasters: pid, parent, age in hours, data dir."""
    out, boot, hz = [], time.time() - float(Path("/proc/uptime").read_text().split()[0]), os.sysconf("SC_CLK_TCK")
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
            if not argv[0].endswith(b"/postgres") or b"-D" not in argv:
                continue
            stat = (d / "stat").read_text().rsplit(")", 1)[1].split()
            ppid, start = int(stat[1]), int(stat[19]) / hz
        except (OSError, IndexError, ValueError):
            continue
        out.append({"pid": int(d.name), "ppid": ppid, "hours": (time.time() - boot - start) / 3600,
                    "dir": argv[argv.index(b"-D") + 1].decode(errors="replace")})
    return out


def held(path: Path) -> bool:
    r = subprocess.run(["lsof", "-t", "+D", str(path)], capture_output=True, text=True, timeout=300)
    return bool(r.stdout.strip())


def newest(path: Path) -> float:
    """The latest change in the tree's top two levels (a tree being written is not old)."""
    t = path.stat().st_mtime
    for p in list(path.iterdir())[:500]:
        try:
            t = max(t, p.stat().st_mtime)
            if p.is_dir():
                for q in list(p.iterdir())[:200]:
                    t = max(t, q.lstat().st_mtime)
        except OSError:
            continue
    return t


def mb(path: Path) -> int:
    r = subprocess.run(["du", "-sm", str(path)], capture_output=True, text=True, timeout=300)
    return int(r.stdout.split()[0]) if r.returncode == 0 and r.stdout else 0


def stop(cluster: dict, run=subprocess.run) -> bool:
    return run([PG_CTL, "stop", "-D", cluster["dir"], "-m", "fast", "-w", "-t", "60"], capture_output=True,
               timeout=120).returncode == 0


def sweep(hours: float, orphan_hours: float, dry_run: bool, *, roots=None, found=None, is_held=held,
          stopper=stop, now=None) -> dict:
    roots = test_roots() if roots is None else roots
    now = time.time() if now is None else now
    report = {"stopped": [], "removed": [], "left": [], "freed_mb": 0}
    for c in (clusters() if found is None else found):
        if c["ppid"] == 1 and c["hours"] > orphan_hours and under(c["dir"], roots):
            if dry_run or stopper(c):
                report["stopped"].append({"pid": c["pid"], "dir": c["dir"]})
            else:
                report["left"].append({"path": c["dir"], "why": "pg_ctl stop failed"})
    live = {under(c["dir"], roots) for c in (clusters() if found is None else found)
            if not (c["ppid"] == 1 and c["hours"] > orphan_hours)}
    for r in roots:
        try:
            age = (now - newest(r)) / 3600
        except OSError:  # a test run removed its own tree since the listing (12-07 first run: FileNotFoundError)
            continue
        why = ("younger" if age < hours else "a cluster runs in it" if r in live
               else "open in a process" if is_held(r) else None)
        if why:
            if why != "younger":
                report["left"].append({"path": str(r), "why": why})
            continue
        size = mb(r)
        if not dry_run:
            shutil.rmtree(r, ignore_errors=True)
        report["removed"].append({"path": str(r), "mb": size})
        report["freed_mb"] += size
    return report


def old_worktrees(days: float = 7) -> list[dict]:
    out = []
    for base in (kura_tmp() / "wt", Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())) / "kura-wt"):
        for p in base.glob("*/*") if base.name == "wt" else base.glob("*"):
            if (p / ".git").is_file():
                age = (time.time() - p.stat().st_mtime) / 86400
                if age > days:
                    out.append({"path": str(p), "days": round(age)})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--orphan-hours", type=float, default=6)
    a = ap.parse_args(argv)
    report = sweep(a.hours, a.orphan_hours, a.dry_run)
    report["old_worktrees"] = old_worktrees()
    report["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    report["dry_run"] = a.dry_run
    if not a.dry_run:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1))
        tmp.replace(STATE)
    print(f"kura-tmp-sweep: stopped {len(report['stopped'])} orphaned cluster(s), removed {len(report['removed'])} "
          f"tree(s) ({report['freed_mb']} MB), left {len(report['left'])}, old worktrees {len(report['old_worktrees'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
