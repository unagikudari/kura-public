#!/usr/bin/env python3
"""Delete dated run directories under ~/.local/state/kura once they are older than 30 days (owner 2026-12-05).

What counts: a directory directly under the root whose name carries a date (YYYYMMDD, e.g. smegma-…-20261117/)
older than the cutoff, and whose newest file is older than the cutoff too. Files, symlinks and undated
directories are never touched, nor a directory a user unit names (~/.config/systemd/user), nor one a running
process of this user has as its working directory or holds a file open in.

Before anything is deleted, the list (path, bytes, files, newest mtime) is appended to
~/.local/state/kura-prune/<YYYYMMDD>.tsv — outside the root, so the record survives the delete.

    kura_state_prune.py --dry-run     list what would go, delete nothing
    kura_state_prune.py               one pass
    kura_state_prune.py --loop        a pass every day (the kura-state-prune unit, tagger/deploy/nodes.json)
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

DATE = re.compile(r"(20\d{2})(\d{2})(\d{2})")


def _walk(path: Path) -> tuple[int, int, float]:
    size = files = 0
    newest = path.lstat().st_mtime
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            newest = max(newest, st.st_mtime)
            if name in filenames:
                size += st.st_size
                files += 1
    return size, files, newest


def _named_by_units(units_dir: Path) -> str:
    text = []
    if units_dir.is_dir():
        for p in units_dir.rglob("*"):
            if p.is_file():
                try:
                    text.append(p.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
    return "\n".join(text)


def _in_use() -> list[str]:
    """Working directories and open files of this user's processes (what a reader would hold)."""
    held, uid = [], os.getuid()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            held.append(os.readlink(proc / "cwd"))
            for fd in (proc / "fd").iterdir():
                try:
                    held.append(os.readlink(fd))
                except OSError:
                    pass
        except OSError:
            continue
    return held


def candidates(root: Path, days: int, now: float, units_text: str, held: list[str] | None = None) -> list[tuple[Path, int, int, float]]:
    cut = now - days * 86400
    cut_name = time.strftime("%Y%m%d", time.localtime(cut))
    out = []
    for entry in sorted(root.iterdir()):
        m = DATE.search(entry.name)
        if not m or m.group(0) >= cut_name or entry.is_symlink() or not entry.is_dir():
            continue
        if str(entry) in units_text:
            continue
        prefix = str(entry) + "/"
        if any(h == str(entry) or h.startswith(prefix) for h in (held or [])):
            continue
        size, files, newest = _walk(entry)
        if newest < cut:
            out.append((entry, size, files, newest))
    return out


def prune(root: Path, log_dir: Path, days: int, *, dry_run: bool, units_dir: Path, now: float | None = None) -> int:
    now = time.time() if now is None else now
    if not root.is_dir():
        return 0
    found = candidates(root, days, now, _named_by_units(units_dir), _in_use())
    total = sum(s for _, s, _, _ in found)
    print(f"kura-state-prune: {len(found)} dated directories older than {days} days under {root} "
          f"({total / 2**20:.1f} MiB){' — dry run' if dry_run else ''}", flush=True)
    if dry_run or not found:
        for path, size, files, newest in found:
            print(f"  {path.name}\t{size}\t{files}\t{time.strftime('%F', time.localtime(newest))}")
        return 0
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / (time.strftime("%Y%m%d", time.localtime(now)) + ".tsv")
    with log.open("a", encoding="utf-8") as f:
        for path, size, files, newest in found:
            f.write(f"{time.strftime('%FT%T%z', time.localtime(now))}\t{path}\t{size}\t{files}\t"
                    f"{time.strftime('%FT%T%z', time.localtime(newest))}\n")
        f.flush()
        os.fsync(f.fileno())
    failed = 0
    for path, *_ in found:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            failed += 1
            print(f"kura-state-prune: could not delete {path}: {exc}", file=sys.stderr)
    print(f"kura-state-prune: deleted {len(found) - failed}, listed in {log}", flush=True)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    home = Path.home()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=home / ".local/state/kura")
    ap.add_argument("--log-dir", type=Path, default=home / ".local/state/kura-prune")
    ap.add_argument("--units-dir", type=Path, default=home / ".config/systemd/user")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--loop", action="store_true", help="a pass every day")
    a = ap.parse_args(argv)
    if a.days < 7:
        ap.error("--days below 7 is refused")
    while True:
        rc = prune(a.root, a.log_dir, a.days, dry_run=a.dry_run, units_dir=a.units_dir)
        if not a.loop:
            return rc
        time.sleep(86400)


if __name__ == "__main__":
    sys.exit(main())
