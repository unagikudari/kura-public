#!/usr/bin/env python3
# Description: compose the pinned extensions when the runtime's composed ones are not the pins (checkout-pull tick)
# Kind: oneshot (called by scripts/kura_checkout_pull.sh)
# Effects: may fetch the extension source repos and add detached worktrees under ~/.cache/kura-extensions;
#          rewrites the composed extension files in the runtime; prints "composed" when it did
# Runs-on: every node with a kura checkout
"""kuralead 2026-12-04: a replica's kura-api served stale extension pins beside an old core (canonical: current pins /
0.28.2) — checkout-pull follows main but never composed, so the extensions stayed wherever someone last composed them
by hand. An old extension running against a new core is the worst state. This keeps the composed extensions equal to
release/extension_sources.json:

* nothing to do when .kura-extensions.json already holds the pinned commits (the normal, silent tick);
* otherwise each pinned commit is checked out as a detached worktree of the node's own source repo
  (~/kura-<id>, fetched first) under ~/.cache/kura-extensions — the lanes' working checkouts are never switched —
  and scripts/compose_extensions.py composes them; older pin worktrees are removed afterwards;
* a node without a source repo for a pinned extension cannot compose it: it says so and leaves the runtime alone
  (exit 2), so the tick shows the gap instead of hiding it;
* a pin's tree that is no longer at its commit, or has uncommitted changes, is red (exit 3): the lead 12-06, after a
  pin test checked other commits out inside the live tree and the units ran unpinned code for an hour. Every tick
  checks the trees and writes ~/.local/state/kura/status/kura-extension-trees.json (the lifecycle dashboard reads
  it); a new drift is told once through ~/.config/kura/deploy-notify. Nothing is put back automatically — someone
  may be testing — and nothing is composed from a moved tree.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kura-extensions"
STATUS = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "status" / "kura-extension-trees.json"
NOTIFY = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kura" / "deploy-notify"


def pins(repo: Path = REPO) -> dict[str, dict]:
    try:
        return json.loads((repo / "release" / "extension_sources.json").read_text())["extensions"]
    except (OSError, ValueError, KeyError):
        return {}


def composed(repo: Path = REPO) -> dict[str, str]:
    try:
        state = json.loads((repo / ".kura-extensions.json").read_text())
    except (OSError, ValueError):
        return {}
    return {e["id"]: e.get("commit") for e in state.get("extensions", [])}


def out_of_date(repo: Path = REPO) -> bool:
    want = {k: v["commit"] for k, v in pins(repo).items()}
    return bool(want) and composed(repo) != want


def source_repo(ext_id: str) -> Path:
    return Path(os.environ.get(f"KURA_EXTENSION_SOURCE_{ext_id.upper()}") or Path.home() / f"kura-{ext_id}")


def git(path: Path, *args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, **kw)


def checkout(ext_id: str, commit: str) -> Path:
    src = source_repo(ext_id)
    if not (src / ".git").exists():
        raise LookupError(f"no source repo for {ext_id} at {src}")
    target = CACHE / f"{ext_id}-{commit[:12]}"
    if target.is_dir() and git(target, "rev-parse", "HEAD").stdout.strip() == commit:
        return target
    if git(src, "cat-file", "-e", f"{commit}^{{commit}}").returncode:
        git(src, "fetch", "-q", "origin", timeout=300)
    CACHE.mkdir(parents=True, exist_ok=True)
    r = git(src, "worktree", "add", "-q", "--detach", str(target), commit, timeout=300)
    if r.returncode:
        raise RuntimeError(f"{ext_id}: worktree at {commit[:12]} failed: {r.stderr.strip()[:200]}")
    return target


def link_current(trees: list[Path]) -> set[Path]:
    """~/.cache/kura-extensions/<id> -> the pinned tree (primary-cc-2 2026-12-05: units run an extension's own tools —
    the LoRA work queue, trainer's train window — from one stable path that follows the pin, never from the lanes'
    editing checkouts ~/kura-<id>). Returns the trees the links pointed at before, which prune keeps one more round so
    a script started from them is not pulled from under it."""
    before = set()
    for tree in trees:
        link = CACHE / tree.name.rsplit("-", 1)[0]
        if link.is_symlink():
            old = CACHE / os.readlink(link)
            if old != tree:
                before.add(old)
        elif link.exists():
            continue   # something else lives there: leave it alone
        tmp = CACHE / f".{link.name}.tmp"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(tree.name)
        os.replace(tmp, link)
    return before


def prune(keep: set[Path]) -> None:
    for path in CACHE.glob("*-*") if CACHE.is_dir() else []:
        if path.is_symlink():
            continue
        if path not in keep:
            ext_id = path.name.rsplit("-", 1)[0]
            git(source_repo(ext_id), "worktree", "remove", "--force", str(path))


def tree_drift(want: dict[str, dict]) -> list[dict]:
    """The pins' trees that are not exactly their pinned commit: moved to another commit, or with uncommitted changes
    to tracked files. The tree's last move (git reflog) says when and to what, which points to who did it."""
    rows = []
    for ext_id, spec in sorted(want.items()):
        tree = CACHE / f"{ext_id}-{spec['commit'][:12]}"
        if not tree.is_dir() or tree.is_symlink():
            continue
        head = git(tree, "rev-parse", "HEAD").stdout.strip()
        dirty = [line for line in git(tree, "status", "--porcelain", "--untracked-files=no").stdout.splitlines() if line]
        if head == spec["commit"] and not dirty:
            continue
        rows.append({"kind": "extension_tree", "name": ext_id, "tree": str(tree), "declared": spec["commit"],
                     "observed": head, "changed_files": len(dirty), "state": "moved" if head != spec["commit"] else "dirty",
                     "last_move": git(tree, "reflog", "-1", "--date=iso", "--format=%gd %gs").stdout.strip()})
    return rows


def report(rows: list[dict]) -> None:
    """Write the status file; tell a new drift once (deploy-notify), never the same one every tick."""
    try:
        before = json.loads(STATUS.read_text()).get("rows", [])
    except (OSError, ValueError):
        before = []
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema": "kura-status/1", "app": "kura-extension-trees",
                               "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                               "state": "red" if rows else "ok", "rows": rows}, ensure_ascii=False, indent=1))
    tmp.replace(STATUS)
    key = lambda r: (r["name"], r["observed"], r["changed_files"])   # noqa: E731
    new = [r for r in rows if key(r) not in {key(b) for b in before if isinstance(b, dict) and "observed" in b}]
    for r in rows:
        print(f"kura: extension {r['name']}: the pin's tree {r['tree']} is {r['state']} — at {r['observed'][:12]}, "
              f"pinned {r['declared'][:12]}, {r['changed_files']} changed file(s); last move: {r['last_move']}. "
              "Not put back automatically: whoever moved it puts it back (git -C <tree> checkout --detach <pin>).",
              file=sys.stderr)
    if new and os.access(NOTIFY, os.X_OK):
        subprocess.run([str(NOTIFY), "extension の pin の木が pin と違う: " + "; ".join(
            f"{r['name']} {r['state']} ({r['observed'][:8]} / pin {r['declared'][:8]}, {r['last_move']})" for r in new)],
            capture_output=True, timeout=30)


def compose_only(repo: Path = REPO) -> int:
    """Compose repo at its own pins, and nothing else: no links, no prune (kura #452). The merge's tree carries a pin
    branch's new pins before they are main's; the suite must run on what the pin brings, while the units' links stay
    on main's pins. Before this, the queue's suite ran a pin branch on main's extensions and passed a red into main."""
    if not out_of_date(repo):
        return 0
    want = pins(repo)
    try:
        trees = [checkout(ext_id, spec["commit"]) for ext_id, spec in sorted(want.items())]
    except LookupError as exc:
        print(f"kura: the pins cannot be composed here — {exc}", file=sys.stderr)
        return 2
    args = [sys.executable, str(repo / "scripts" / "compose_extensions.py"), "--runtime", str(repo)]
    for tree in trees:
        args += ["--extension", str(tree)]
    r = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if r.returncode:
        print(f"kura: compose failed: {(r.stdout + r.stderr).strip()[-400:]}", file=sys.stderr)
        return 1
    print("composed (no links) " + " ".join(f"{k}={v.get('version')}" for k, v in sorted(want.items())))
    return 0


def main() -> int:
    if sys.argv[1:] == ["--compose-only"]:
        return compose_only(REPO)
    drift = tree_drift(pins())
    report(drift)
    if drift:
        return 3          # nothing is composed or linked from a moved tree
    if not out_of_date():
        if CACHE.is_dir():   # links for trees composed before the links existed (cheap, idempotent)
            trees = [CACHE / f"{ext_id}-{spec['commit'][:12]}" for ext_id, spec in sorted(pins().items())]
            link_current([t for t in trees if t.is_dir()])
        return 0
    want = pins()
    try:
        trees = [checkout(ext_id, spec["commit"]) for ext_id, spec in sorted(want.items())]
    except LookupError as exc:
        if not composed():
            return 0      # a worker-only node with no extensions and no sources: nothing stale runs here
        print(f"kura: extensions not composed here — {exc}; the runtime keeps {composed()}", file=sys.stderr)
        return 2
    args = [sys.executable, str(REPO / "scripts" / "compose_extensions.py"), "--runtime", str(REPO)]
    for tree in trees:
        args += ["--extension", str(tree)]
    r = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if r.returncode:
        print(f"kura: compose failed: {(r.stdout + r.stderr).strip()[-400:]}", file=sys.stderr)
        return 1
    previous = link_current(trees)
    prune(set(trees) | previous)
    print("composed " + " ".join(f"{k}={v.get('version')}" for k, v in sorted(want.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
