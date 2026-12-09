"""What a refill recheck set is for, kept beside the registry until the registry's database function admits it.

kuralead 2026-12-01. The refill's recheck kinds (priority_boundary, overassigned_recheck, blocked_group_split)
decide whether the owner's review screen counts a set as needed (「必要な残り N 枚」). The registry's database
function (tagger_register_review_set, kura_reconciler-owned) admits only historical_human_training, so since
1.419.7 those sets are registered under that kind and the kind they really have is written here by the refill:
{queue_sha256: kind}. The catalog reads it in place of the stored provenance_kind. Remove with the owner-run
upgrade that widens the function (review_refill.DB_ADMITS_RECHECK_KINDS = True).
"""
import json
import os
import re
from pathlib import Path

KINDS = frozenset({"priority_boundary", "overassigned_recheck", "blocked_group_split"})
PATH = Path(os.environ.get("KURA_REVIEW_KIND_MARKS",
                           os.path.expanduser("~/.local/state/kura-tagger/review-recheck-kinds.json")))


def load(path=None):
    try:
        data = json.loads(Path(path or PATH).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if re.fullmatch("[a-f0-9]{64}", str(k)) and v in KINDS}


def record(marks, path=None):
    """Add {queue_sha256: kind}; existing marks are kept (a set's kind never changes)."""
    marks = {k: v for k, v in marks.items() if re.fullmatch("[a-f0-9]{64}", str(k)) and v in KINDS}
    if not marks:
        return
    path = Path(path or PATH)
    merged = load(path) | marks
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, sort_keys=True, indent=0) + "\n")
    tmp.replace(path)


def apply(rows, marks=None):
    """Rows (mappings) with provenance_kind replaced by the recorded kind where one exists."""
    marks = load() if marks is None else marks
    out = []
    for row in rows:
        row = dict(row)
        kind = marks.get(row.get("queue_sha256"))
        if kind:
            row["provenance_kind"] = kind
        out.append(row)
    return out
