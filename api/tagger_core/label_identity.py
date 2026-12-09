"""Identity of the canonical ground-truth rows used for learning decisions."""

import hashlib
import json
import os
from collections import Counter
from pathlib import Path


def label_identity(rows):
    payload = json.dumps(sorted(rows), separators=(',', ':'))
    return hashlib.sha256(b'kura-gt-labels/1\n' + payload.encode('ascii')).hexdigest()


def labels_changed(previous, current):
    """An unknown historical identity cannot establish a change."""
    return (isinstance(previous, str) and len(previous) == 64
            and all(c in "0123456789abcdef" for c in previous)
            and previous != current)


def registration_label_identity(tag, registration, *, root=None):
    """Recover a legacy baseline only from the registration's exact frozen snapshot."""
    gt = registration["gt"] or {}
    previous = gt.get("label_sha256")
    if previous is not None:
        return previous
    event = registration["lifecycle_event_id"]
    pin = (registration["metrics"] or {}).get("snapshot_sha256")
    if type(event) is not int or event < 1 or not isinstance(pin, str):
        return None

    from .learning_artifacts import SNAPSHOT_SCHEMA, read_verified

    if root is None:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        root = state / "kura-tagger" / "learning-jobs"
    key = hashlib.sha256(f"{tag}@{event}".encode()).hexdigest()[:24]
    try:
        doc = read_verified(root / key / "snapshot.json", SNAPSHOT_SCHEMA)
        if doc["sha256"] != pin or doc["tag"] != tag or doc["status"] != "prepared":
            return None
        rows = [(r["id"], r["verdict"], r["derived_from"]) for r in doc["gt"]]
        counts = Counter(verdict for _, verdict, _ in rows)
        if any(type(gt.get(v)) is not int or gt[v] != counts[v] for v in ("positive", "negative")):
            return None
        return label_identity(rows)
    except (OSError, ValueError, TypeError, KeyError):
        return None


_EVALUATION_AUDITS = {"at": 0.0, "ids": None}
EVALUATION_AUDITS_TTL_S = 60.0


async def evaluation_audit_ids(db, *, now=None):
    """The audit ids of evaluation answers, read once a minute per process (a reconcile tick reads hundreds of tags)."""
    import time
    from sqlalchemy import text
    from api.tagger_core.post_exclusion import EVALUATION_AUDITS

    now = time.monotonic() if now is None else now
    if _EVALUATION_AUDITS["ids"] is None or now - _EVALUATION_AUDITS["at"] > EVALUATION_AUDITS_TTL_S:
        _EVALUATION_AUDITS["ids"] = [int(r[0]) for r in (await db.execute(text(EVALUATION_AUDITS))).all()]
        _EVALUATION_AUDITS["at"] = now
    return _EVALUATION_AUDITS["ids"]


async def read_label_rows_many(db, tags):
    """read_label_rows for many tags in one statement: {tag: rows}. The reconciler read every candidate tag's labels one
    statement at a time on each pass — 53,441 calls in a day, the database's largest total (#431, 12-06)."""
    from sqlalchemy import text
    from api.tagger_core.post_exclusion import training_label_in

    tags = sorted(set(tags))
    if not tags:
        return {}
    audits = await evaluation_audit_ids(db)
    result = await db.execute(text(
        "SELECT tag, post_id, verdict, derived_from FROM tagger_gt_label g WHERE tag = ANY(:tags) AND "
        + training_label_in("g")), {"tags": tags, "evaluation_audits": audits})
    out = {tag: [] for tag in tags}
    for tag, post_id, verdict, derived_from in result.all():
        out[tag].append((post_id, verdict, derived_from))
    return out


async def read_label_rows(db, tag):
    from sqlalchemy import text
    from api.tagger_core.post_exclusion import training_label_in

    audits = await evaluation_audit_ids(db)
    result = await db.execute(text(
        "SELECT post_id, verdict, derived_from FROM tagger_gt_label g WHERE tag = :tag AND " + training_label_in("g")
    ), {"tag": tag, "evaluation_audits": audits})
    return [tuple(row) for row in result.all()]
