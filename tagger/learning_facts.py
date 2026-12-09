"""What only a learning job's directory knew, recorded as steps of its execution (#295 2f (a); 0267 accepts the actions;
docs/notes/candidate-and-learning-events.md).

The job directory stays the job's working material; its facts that decide anything — was it dispatched, how many
launches, which out-of-memory stops, where the progress stands — are written as observations of the execution
(tagger_learning_step 'dispatched' / 'launch' / 'oom' / 'progress'), each once. For a day the files and the steps are
both written and compared; only then do the decisions read the steps (#295 (b)).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from sqlalchemy import text

OBSERVATIONS = ("dispatched", "launch", "oom", "progress")


def _read(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def job_facts(root: Path, tag: str, event: int, progress=None) -> list[tuple[str, dict]]:
    """[(action, detail)] the job directory states now. ``progress`` is learning_status.read()'s answer."""
    root = Path(root)
    facts: list[tuple[str, dict]] = []
    intent = _read(root / "dispatch-intent.json")
    if isinstance(intent, dict) and intent.get("job_sha256"):
        facts.append(("dispatched", {"file": "dispatch-intent.json", "job_sha256": intent["job_sha256"],
                                     "unit": intent.get("unit")}))
    for path in sorted(root.glob("launch-attempt-*.json")):
        m = re.fullmatch(r"launch-attempt-(\d+)\.json", path.name)
        doc = _read(path)
        if m and isinstance(doc, dict):
            facts.append(("launch", {"file": path.name, "attempt": int(m.group(1)),
                                     "job_sha256": doc.get("job_sha256"), "unit": doc.get("unit")}))
    for path in sorted(root.glob("oom-[0-9]*.json")):
        m = re.fullmatch(r"oom-(\d+)\.json", path.name)
        doc = _read(path)
        if m and isinstance(doc, dict):
            facts.append(("oom", {"file": path.name, "attempt": int(m.group(1)), "phase": doc.get("phase"),
                                  "at": doc.get("at")}))
    exhausted = _read(root / "oom-exhausted.json")
    if isinstance(exhausted, dict) and exhausted.get("hosts"):
        facts.append(("oom", {"file": "oom-exhausted.json", "exhausted": True, "hosts": sorted(exhausted["hosts"])}))
    if isinstance(progress, dict) and progress.get("tag") == tag and progress.get("event") == event:
        facts.append(("progress", {"file": "learning-progress.json", "phase": progress.get("state"),
                                   "reason": progress.get("reason")}))
    return facts


def _key(action: str, detail: dict) -> str:
    return action + ":" + json.dumps(detail, sort_keys=True, separators=(",", ":"), default=str)


async def recorded(db, event_id: int) -> set[str]:
    """The observations this execution already has (each fact is written once)."""
    rows = (await db.execute(text(
        "SELECT reason, detail FROM tagger_learning_execution_event "
        "WHERE event_id = :e AND reason = ANY(:actions) AND detail IS NOT NULL"),
        {"e": event_id, "actions": list(OBSERVATIONS)})).all()
    return {_key(reason, detail) for reason, detail in rows}


async def record_job_facts(db, tag: str, event_id: int, advance) -> int:
    """Write each fact of the job directory that the execution does not have yet (each distinct fact once).
    Returns how many were written."""
    from api.tagger_core import learning_status
    from api.tagger_core.learning_artifacts import job_root

    facts = job_facts(job_root(tag, event_id), tag, event_id, learning_status.read())
    have = await recorded(db, event_id)
    await db.rollback()
    written = 0
    for action, detail in facts:
        if _key(action, detail) in have:
            continue
        await advance(action, detail)
        have.add(_key(action, detail))
        written += 1
    return written
