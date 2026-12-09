"""A node's own files (api/env, …) are found in the main checkout, wherever the script runs from (kura #91).

Node-local files — api/env, tagger/env, web/.env.server — are never in git, so a `git worktree` never has them. A
script that looks for them next to itself (`Path(__file__).parents[n] / "api/env"`) finds them when run from the main
checkout and fails from a worktree: #66 (12-05 07:03), where the owner's check passed in ~/kura and the apply, run from a
worktree, stopped. Every script resolves them here, so a check and its apply read the same file whichever tree runs them.

Standard library only: ops/install runs before anything is installed (a stranger's clone may be anywhere, not ~/kura).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]


def main_checkout(start: Path = REPO) -> Path:
    """The checkout whose .git the tree at `start` shares: itself for a main checkout, the main one for a worktree.
    Not a git tree (an unpacked release): `start` itself."""
    try:
        common = subprocess.run(["git", "-C", str(start), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return start
    if common.returncode != 0 or not common.stdout.strip():
        return start
    git_dir = Path(common.stdout.strip())
    return git_dir.parent if git_dir.name == ".git" else start


def node_file(rel: str, start: Path = REPO) -> Path:
    """`rel` (e.g. "api/env") in the main checkout."""
    return main_checkout(start) / rel


def describe(path: Path, start: Path = REPO) -> str:
    """One line for a check mode: where the file was looked for, whether it is there, and which tree runs."""
    main = main_checkout(start)
    tree = "main checkout" if main.resolve() == start.resolve() else f"worktree of {main}"
    return f"{path} ({'present' if path.is_file() else 'MISSING'}; running from the {tree} {start})"


def require(path: Path, what: str = "node file", start: Path = REPO) -> Path:
    """The path, or stop naming exactly where it was looked for."""
    if not path.is_file():
        raise SystemExit(f"{what}: {describe(path, start)}")
    return path
