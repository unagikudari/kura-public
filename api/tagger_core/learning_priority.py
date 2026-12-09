"""Tags the owner asked to learn first (owner 2026-11-29 「いまやれ」 — no_humans, then food): a JSON list of tag names
kept by kuralead in ~/.local/state/kura-tagger/priority-tags.json; a missing or unreadable file means no priority.
In the core because the review refill reads it and the core never imports the tagger package (release gate G7);
tagger/learn.py imports it from here."""
from __future__ import annotations

import json
import os
from pathlib import Path

PRIORITY_FILE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "kura-tagger" / "priority-tags.json"


def read_priority(path=None) -> list[str]:
    """The tag names in order. An entry is a name, or {"tag", "by", "why", "since"} — who put it first and why
    (12-06: an order of the queue is recorded as the queue's priority, with its reason, not as a disposition)."""
    try:
        tags = json.loads(Path(path or PRIORITY_FILE).read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(tags, list):
        return []
    names = [t if isinstance(t, str) else t.get("tag") if isinstance(t, dict) else None for t in tags]
    return [n for n in names if isinstance(n, str) and n]
