"""A hand-run backup's last success (kura #460; the design is on the task).

A backup with no schedule is stale exactly when it is needed, and its running status is overwritten by the next run
(warn while it runs, error when it fails). record() keeps one file per backup, written only on success, which the
watch's backup_age_days probe reads: $XDG_STATE_HOME/kura/backup-last-success/<name>.json.
"""
from __future__ import annotations

import json
import os
import socket
from datetime import datetime
from pathlib import Path

NAMES = ("library-recovery", "claim-storage")


def place() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "backup-last-success"


def record(name: str, detail: str = "") -> Path:
    """Write the success (temp file, then rename). Never raises: a stamp never fails a backup that succeeded."""
    if name not in NAMES:
        raise ValueError(f"unknown backup {name!r}")
    path = place() / f"{name}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"name": name, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                   "host": socket.gethostname(), "detail": detail[:200]}))
        os.replace(tmp, path)
    except OSError:
        pass
    return path
