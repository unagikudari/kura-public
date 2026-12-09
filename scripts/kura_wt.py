#!/usr/bin/env python3
"""Worktrees with an owner, on disk (#528, the lead 12-07; design kura-ops:docs/kura-tmp-528.md).

    kura_wt.py add NAME BRANCH [--base origin/main] [--purpose '#N']   make KURA_TMP/wt/<lane>/NAME, record the owner
    kura_wt.py list [--all]                                            mine (or everyone's): owner, age, merged, changes
    kura_wt.py remove NAME [--discard-changes] [--owner-confirmed WHO] only my lane's; refuses changes or a holder
    kura_wt.py sweep [--hours 24] [--dry-run]                          my merged, clean, unheld trees older than N h

A worktree is the lane's who made it: <git-dir>/kura-owner.json says so (the worktree's private git dir, never in the
tree, gone with it), and the lane is in the path. The lane is KURA_AGENT_USER; without it the tool refuses. Another
lane's tree is never removed here except with --owner-confirmed (recorded): 12-07 a cleanup over "merged and clean"
removed every lane's trees. Changes include untracked files. KURA_TMP is disk (/var/tmp/kura-<uid>, outside HOME so
tests may write there): a place that is not kept, not RAM.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(os.environ.get("KURA_REPO") or Path.home() / "kura")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LOG = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "kura-wt.jsonl"


def root() -> Path:
    return Path(os.environ.get("KURA_TMP") or f"/var/tmp/kura-{os.getuid()}")


def lane() -> str:
    who = os.environ.get("KURA_AGENT_USER", "").strip()
    if not NAME.match(who):
        raise SystemExit("kura_wt: KURA_AGENT_USER is not set — a worktree needs its owner's lane")
    return who


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd or REPO, capture_output=True, text=True, timeout=600)
    if check and r.returncode:
        raise SystemExit(f"kura_wt: git {' '.join(args[:2])}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def owner_file(wt: Path) -> Path:
    return Path(git("rev-parse", "--absolute-git-dir", cwd=wt)) / "kura-owner.json"


def owner(wt: Path) -> dict | None:
    try:
        return json.loads(owner_file(wt).read_text())
    except (OSError, ValueError, SystemExit):
        return None


def _log(**fields) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}, ensure_ascii=False) + "\n")


def add(name: str, branch: str, base: str, purpose: str) -> Path:
    if not NAME.match(name):
        raise SystemExit(f"kura_wt: a name is letters, digits, . _ - (got {name!r})")
    me = lane()
    wt = root() / "wt" / me / name
    if wt.exists():
        raise SystemExit(f"kura_wt: {wt} exists")
    wt.parent.mkdir(parents=True, exist_ok=True)
    exists = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    git("worktree", "add", "-q", *( [str(wt), branch] if exists else [str(wt), "-b", branch, base]))
    owner_file(wt).write_text(json.dumps({"lane": me, "made_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                          "branch": branch, "base": base, "purpose": purpose}))
    _log(event="add", lane=me, name=name, branch=branch)
    return wt


def trees() -> list[dict]:
    """Every worktree of the repo except the main checkout: path, branch, owner (or None)."""
    out, cur = [], {}
    for line in git("worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if cur and Path(cur["path"]) != REPO:
                out.append(cur)
            cur = {}
        elif line.startswith("worktree "):
            cur = {"path": line[9:], "branch": None}
        elif line.startswith("branch "):
            cur["branch"] = line[7:].removeprefix("refs/heads/")
    for t in out:
        o = owner(Path(t["path"])) if Path(t["path"]).exists() else None
        t["lane"] = o["lane"] if o else None
    return out


def changes(wt: Path) -> int:
    """Tracked and untracked changes (ignored files excepted)."""
    return len([l for l in git("status", "--porcelain", "--untracked-files=all", cwd=wt).splitlines() if l.strip()])


def held(wt: Path, run=subprocess.run) -> bool:
    r = run(["lsof", "-t", "+D", str(wt)], capture_output=True, text=True, timeout=120)
    return bool(r.stdout.strip())


def merged(branch: str | None) -> bool:
    if not branch:
        return False
    return subprocess.run(["git", "merge-base", "--is-ancestor", branch, "origin/main"], cwd=REPO,
                          capture_output=True).returncode == 0


def age_hours(wt: Path) -> float:
    try:
        return (time.time() - owner_file(wt).stat().st_mtime) / 3600
    except (OSError, SystemExit):
        return (time.time() - wt.stat().st_mtime) / 3600


def remove(name: str, discard: bool = False, confirmed_by: str | None = None, *, is_held=held) -> None:
    me = lane()
    found = [t for t in trees() if Path(t["path"]).name == name]
    mine = [t for t in found if t["lane"] == me]
    if not found:
        raise SystemExit(f"kura_wt: no worktree named {name}")
    if not mine:
        t = found[0]
        if not confirmed_by:
            raise SystemExit(f"kura_wt: {t['path']} is {t['lane'] or 'an unrecorded lane'}'s, not {me}'s — list it to "
                             "its owner; remove it only after they confirm (--owner-confirmed WHO)")
        mine = [t]
    wt = Path(mine[0]["path"])
    if is_held(wt):
        raise SystemExit(f"kura_wt: {wt} is open in a process")
    n = changes(wt)
    if n and not discard:
        raise SystemExit(f"kura_wt: {wt} has {n} changed or untracked file(s); keep them, or --discard-changes")
    git("worktree", "remove", "--force", str(wt))
    _log(event="remove", lane=me, name=name, owner=mine[0]["lane"], confirmed_by=confirmed_by, discarded=n)


def sweep(hours: float, dry_run: bool, *, is_held=held) -> dict:
    me, done, left = lane(), [], []
    for t in trees():
        wt = Path(t["path"])
        if not wt.exists():
            continue
        if t["lane"] != me:
            if t["lane"] is None or age_hours(wt) > 7 * 24:
                left.append({"name": wt.name, "lane": t["lane"], "why": "not mine"})
            continue
        why = ("not merged" if not merged(t["branch"]) else "younger" if age_hours(wt) < hours
               else "changes" if changes(wt) else "held" if is_held(wt) else None)
        if why:
            left.append({"name": wt.name, "lane": me, "why": why})
            continue
        if not dry_run:
            git("worktree", "remove", str(wt))
            _log(event="sweep", lane=me, name=wt.name)
        done.append(wt.name)
    return {"removed": done, "left": left}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("name"); a.add_argument("branch")
    a.add_argument("--base", default="origin/main"); a.add_argument("--purpose", default="")
    l = sub.add_parser("list")
    l.add_argument("--all", action="store_true")
    r = sub.add_parser("remove")
    r.add_argument("name"); r.add_argument("--discard-changes", action="store_true")
    r.add_argument("--owner-confirmed", metavar="WHO")
    s = sub.add_parser("sweep")
    s.add_argument("--hours", type=float, default=24); s.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "add":
        print(add(args.name, args.branch, args.base, args.purpose))
    elif args.cmd == "list":
        me = lane()
        for t in trees():
            if args.all or t["lane"] == me:
                wt = Path(t["path"])
                if wt.exists():
                    print(f"{t['lane'] or '?':16} {wt.name:24} {t['branch'] or '(detached)':40} "
                          f"{age_hours(wt):6.0f}h {'merged' if merged(t['branch']) else '':6} {changes(wt)} changed")
    elif args.cmd == "remove":
        remove(args.name, args.discard_changes, args.owner_confirmed)
    else:
        print(json.dumps(sweep(args.hours, args.dry_run), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
