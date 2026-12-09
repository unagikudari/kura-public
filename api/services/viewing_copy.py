"""Viewing copies are the display speed guarantee (#309, docs/notes/viewing-copy-guarantee.md; owner 12-06).

Two numbers, both alarms on the status card:
- gaps: shown posts with no viewing copy for their kind (and videos whose copy is not a moving one), counted on the
  dashboard statistics cadence — `gaps(db)`;
- fall-throughs: `/api/post/{id}/content` answering with the original because there was no copy, recorded here —
  `record_fallthrough()` / `fallthroughs()`.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from sqlalchemy import text

MOVING_VIEW = "h264-"          # a video's view keeps its motion: the h264 mp4 recipe (api/services/video_view.py)
GAPS = text("""
SELECT p.type,
       count(*) FILTER (WHERE r.post_id IS NULL AND p.data IS NULL) AS missing,
       count(*) FILTER (WHERE p.type = 'video' AND (r.post_id IS NOT NULL OR p.data IS NOT NULL)
                          AND coalesce(r.recipe, '') NOT LIKE :moving) AS still
  FROM post p LEFT JOIN post_rendition r ON r.post_id = p.id AND r.kind = 'view'
 WHERE p.status = 'ok'
 GROUP BY p.type""")


async def gaps(db) -> dict:
    """{type: {"missing": n, "still": n}} for the shown posts (status ok); only types with a gap."""
    await db.execute(text("SET LOCAL jit = off"))
    rows = (await db.execute(GAPS, {"moving": MOVING_VIEW + "%"})).mappings().all()
    return {r["type"]: {"missing": int(r["missing"]), "still": int(r["still"])}
            for r in rows if r["missing"] or r["still"]}


def gap_total(value: dict | None) -> int:
    return sum(v.get("missing", 0) + v.get("still", 0) for v in (value or {}).values())


FALLTHROUGH = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "rendition-fallthrough.jsonl"
DAY_S = 86400
KEEP_BYTES = 1 << 20
_seen: dict[int, float] = {}


def record_fallthrough(post_id: int, *, path: Path | None = None, now=time.time) -> None:
    """One line per post per hour per worker when the viewing route falls to the original. Never raises."""
    t = now()
    if t - _seen.get(post_id, 0.0) < 3600:
        return
    _seen[post_id] = t
    target = path or FALLTHROUGH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a") as f:
            f.write(json.dumps({"at": round(t), "post_id": post_id}) + "\n")
        if target.stat().st_size > KEEP_BYTES:
            _prune(target, t)
    except OSError:
        pass


def _prune(target: Path, t: float) -> None:
    keep = [line for line in target.read_text().splitlines() if _at(line) > t - DAY_S]
    tmp = target.with_suffix(".tmp")
    tmp.write_text("".join(line + "\n" for line in keep))
    os.replace(tmp, target)


def _at(line: str) -> float:
    try:
        return float(json.loads(line).get("at") or 0)
    except (ValueError, AttributeError):
        return 0.0


def fallthroughs(*, path: Path | None = None, now=time.time) -> int:
    """Distinct posts the viewing route answered with the original in the last 24 hours."""
    target = path or FALLTHROUGH
    try:
        lines = target.read_text().splitlines()
    except OSError:
        return 0
    t, ids = now(), set()
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if float(row.get("at") or 0) > t - DAY_S:
            ids.add(row.get("post_id"))
    return len(ids)
