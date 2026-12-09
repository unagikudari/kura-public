"""Capture VERSION + git commit/branch at module-import time.

Read by /api/info so clients can verify exactly which deployment they're
hitting. Falls back to "unknown" if VERSION or git data is unavailable
(e.g. running from a tarball without a .git dir).
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent  # api/build_info.py → repo


def _committed(name: str) -> str | None:
    """A file as HEAD has it, not as the working tree has it right now (the lead 12-06 17:11: a new worker read
    CHANGELOG.md while a checkout was rewriting it, hit a UTF-8 sequence cut in half and died in its import —
    the reload failed). None when there is no git (the public tree) or the read fails."""
    try:
        return subprocess.check_output(["git", "show", f"HEAD:{name}"], cwd=str(_REPO_ROOT), stderr=subprocess.DEVNULL,
                                       timeout=10).decode("utf-8", errors="replace")
    except Exception:
        return None


def _file(name: str) -> str | None:
    text = _committed(name)
    if text is not None:
        return text
    try:
        return (_REPO_ROOT / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _read_version() -> str:
    # a display value: whatever goes wrong, the worker starts (the lead 12-06)
    try:
        return (_file("VERSION") or "").strip() or "0.0.0"
    except Exception:
        return "0.0.0"


def _last_release_date() -> str:
    try:
        text = _file("CHANGELOG.md")
        if text is None:
            # The public tree ships without the CHANGELOG: its release is the commit.
            return _git(["git", "log", "-1", "--format=%cs"])
        # Match both legacy `## [x.y.z] - YYYY-MM-DD` and current
        # `## x.y.z — YYYY-MM-DD` (em-dash) header formats.
        m = re.search(r"^##\s*\[?(\d+\.\d+\.\d+)\]?\s*[-—]\s*(\d{4}-\d{2}-\d{2})", text, flags=re.MULTILINE)
        return m.group(2) if m else "unknown"
    except Exception:
        return "unknown"


def _git(cmd: list[str], fallback: str = "unknown") -> str:
    try:
        return subprocess.check_output(
            cmd,
            cwd=str(_REPO_ROOT),
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace").strip()
    except Exception:
        return fallback


VERSION: str = _read_version()
RELEASE_DATE: str = _last_release_date()
COMMIT: str = _git(["git", "rev-parse", "--short", "HEAD"])
BRANCH: str = _git(["git", "rev-parse", "--abbrev-ref", "HEAD"])
DIRTY: bool = bool(_git(
    ["git", "status", "--porcelain", "--untracked-files=no"],
    fallback="",
))
START_TIME: str = datetime.now(tz=timezone.utc).isoformat()


def as_dict() -> dict:
    return {
        "version": VERSION,
        "releaseDate": RELEASE_DATE,
        "commit": COMMIT,
        "branch": BRANCH,
        "dirty": DIRTY,
        "startTime": START_TIME,
    }
