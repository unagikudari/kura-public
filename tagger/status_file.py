"""The tagger worker's status file for Review's Console (kuralead 2026-12-03; schema kura-status/1, the same shape as
~/lora-data/queue/status/kura_lora_train_status.py): ~/.local/state/kura/status/kura-tagger@<profile>.json, written
atomically at most every 30 s (at once when the state changes).

state: working (tagging; `done` counts this process's posts), waiting (`wait_reason` says what holds it: the owner's
ComfyUI, a LoRA training, a measurement, the judge, heat, model loading, an empty queue is `idle` instead), error (a
component the node is configured for is missing; `detail`), idle (no posts to tag). Written from the wait loops too, so
a yielded node is never silent (kura-cc-tagger's note on the dashboard plan, 2026-12-03). Never raises."""
from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "kura-status/1"
EVERY_S = 30.0
TZ = timezone(timedelta(hours=9))
_last = {"at": 0.0, "key": None, "since": None}
_by_unit: dict = {}


def unit() -> str:
    return f"kura-tagger@{os.environ.get('TAGGER_PROFILE') or 'wd14'}"


def path(name: str | None = None) -> Path:
    root = Path(os.environ.get("KURA_STATUS_DIR") or Path.home() / ".local/state/kura/status")
    return root / f"{name or unit()}.json"


def write(state: str, *, wait_reason: str | None = None, detail: str | None = None, now=time.time,
          unit_name: str | None = None, app: str = "kura-tagger", **extra) -> bool:
    """Write the status if 30 s have passed or the state/reason changed. True when written."""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("KURA_STATUS_DIR"):
        return False   # tests never write the real status Review's Console reads
    last = _last if unit_name is None else _by_unit.setdefault(unit_name, {"at": 0.0, "key": None, "since": None})
    try:
        t = now()
        key = (state, wait_reason)
        changed = key != last["key"]
        if not changed and t - last["at"] < EVERY_S:
            return False
        if changed:
            last["since"] = datetime.fromtimestamp(t, TZ).isoformat(timespec="seconds")
        doc = {"schema": SCHEMA, "app": app, "unit": unit_name or unit(), "host": socket.gethostname(),
               "updated_at": datetime.fromtimestamp(t, TZ).isoformat(timespec="seconds"),
               "state": state, "since": last["since"]}
        if wait_reason:
            doc["wait_reason"] = wait_reason
        if detail:
            doc["detail"] = str(detail)[:300]
        doc.update({k: v for k, v in extra.items() if v is not None})
        out = path(unit_name)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False) + "\n")
        os.replace(tmp, out)
        last.update(at=t, key=key)
        return True
    except Exception:  # noqa: BLE001 - a status file never stops the worker
        return False
