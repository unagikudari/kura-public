#!/usr/bin/env python3
# Description: prune web releases nobody can return to and the build leftovers older scripts kept in ~
# Kind: oneshot (called by scripts/web_release_switch.sh after a switch)
# Effects: deletes release directories under ~/.local/share/kura-web/releases and their env files; removes
#          ~/kura-web-release-* worktrees and ~/kura-web-transfer-* directories older than an hour
# Runs-on: the node that serves the web (primary)
"""Prune web releases nobody can return to, and the build leftovers older scripts kept in ~ (owner 2026-12-05:
『残す用のものでなければ、はじめから tmp で作業する』 — builds now happen in /tmp; this is the insurance).

    scripts/web_release_prune.py [--keep N] [--dry-run]

Under ~/.local/share/kura-web/releases a release is kept when it is the active or the previous one (active.json), one
of the N newest activated ones (default 5; a new release copies its immutable assets from the 3 newest), younger than a
day, or its kura-web-release@ unit is running. Others go, with their ~/.config/kura-web-releases/<name>.env.
In ~, kura-web-release-<commit8> worktrees and kura-web-transfer-<commit8> directories older than an hour (the old
places of the switch's source and the build's transfer, now in /tmp) are removed; a worktree through git.
Prints one JSON line: what was (or would be) removed and the bytes.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HOME = Path.home()
DAY = 86400


def _size(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).lstat().st_size
            except OSError:
                pass
    return total


def _running(name: str) -> bool:
    r = subprocess.run(["systemctl", "--user", "is-active", f"kura-web-release@{name}.service"],
                       capture_output=True, text=True)
    return r.stdout.strip() in ("active", "activating", "reloading")


def plan_releases(root: Path, keep: int, now: float, running=_running) -> list[Path]:
    releases = root / "releases"
    if not releases.is_dir():
        return []
    try:
        state = json.loads((root / "active.json").read_text())
    except (OSError, ValueError):
        return []                                  # without the pointer nothing is provably unused
    protected = {state.get("release"), (state.get("previous") or {}).get("release")}
    rows = []
    for d in releases.iterdir():
        if not d.is_dir() or d.name.startswith("."):
            continue
        try:
            rec = json.loads((d / "release.json").read_text())
        except (OSError, ValueError):
            rec = {}
        rows.append((d, rec))
    activated = sorted((r for r in rows if r[1].get("activated")), key=lambda r: r[1].get("created_at", 0), reverse=True)
    protected |= {str(d) for d, _ in activated[:keep]}
    out = []
    for d, rec in rows:
        if str(d) in protected:
            continue
        created = rec.get("created_at") or d.stat().st_mtime
        if now - created < DAY or running(d.name):
            continue
        out.append(d)
    return sorted(out)


def plan_leftovers(home: Path, now: float) -> list[Path]:
    out = []
    for pattern in ("kura-web-release-*", "kura-web-transfer-*"):
        for d in home.glob(pattern):
            if d.is_dir() and now - d.stat().st_mtime > 3600:
                out.append(d)
    return sorted(out)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--keep", type=int, default=5)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--root", type=Path, default=HOME / ".local/share/kura-web")
    p.add_argument("--home", type=Path, default=HOME)
    a = p.parse_args(argv)
    now = time.time()
    releases = plan_releases(a.root, a.keep, now)
    leftovers = plan_leftovers(a.home, now)
    freed = sum(_size(d) for d in releases + leftovers)
    if not a.dry_run:
        envdir = a.home / ".config/kura-web-releases"
        for d in releases:
            shutil.rmtree(d, ignore_errors=True)
            (envdir / f"{d.name}.env").unlink(missing_ok=True)
        runtime = a.home / "kura"
        for d in leftovers:
            if (d / ".git").is_file():
                subprocess.run(["git", "-C", str(runtime), "worktree", "remove", "--force", str(d)], capture_output=True)
            shutil.rmtree(d, ignore_errors=True)
        subprocess.run(["git", "-C", str(runtime), "worktree", "prune"], capture_output=True)
    print(json.dumps({"dry_run": a.dry_run, "releases": len(releases), "leftovers": len(leftovers),
                      "bytes": freed}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
