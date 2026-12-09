"""A self-made image's generation record, sent by whoever made it (#298, docs/notes/upload-generation.md).

The maker knows the model, prompt, preset, seed, LoRAs and the posts it started from; it sends them as one JSON object
and the core checks it and writes post_generation (0260) in the caller's transaction, read_from 'writer'. A record a
maker wrote is the fact of how the image was made and is never overwritten; a row the backfill read out of post.source
(or could not read) is replaced by the maker's.
"""
from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa

from api.errors import KuraError

KEYS = ("model", "prompt", "preset", "seed", "loras", "derived_from", "reference_post_id", "batch", "note")
_TEXT = {"model": 300, "prompt": 20_000, "preset": 2_000, "batch": 300, "note": 2_000}
_POSTS = ("derived_from", "reference_post_id")
WRITER = "writer"


def _refuse(error: str, fix: str, **context: Any) -> KuraError:
    return KuraError(422, error, context=context, fix=fix)


def parse(raw: str | dict | None) -> dict | None:
    """The checked record, or None when nothing was sent. Raises KuraError 422 on any key or value it does not take."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as e:
            raise _refuse("generation_not_json", "send generation as one JSON object", detail=str(e)[:200])
    if not isinstance(raw, dict):
        raise _refuse("generation_not_object", "send generation as one JSON object", got=type(raw).__name__)
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise _refuse("generation_unknown_keys", "send only the accepted keys; put anything else in note",
                      keys=unknown, accepted=list(KEYS))
    out: dict = {}
    for key, value in raw.items():
        if value is None:
            continue
        if key in _TEXT:
            if not isinstance(value, str) or len(value) > _TEXT[key] or (key == "model" and not value.strip()):
                raise _refuse("generation_bad_value", f"{key} is a string of at most {_TEXT[key]} characters",
                              key=key)
            out[key] = value
        elif key == "seed":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2 ** 63:
                raise _refuse("generation_bad_value", "seed is a whole number from 0 to 2^63-1", key=key)
            out[key] = value
        elif key == "loras":
            if (not isinstance(value, list) or len(value) > 64
                    or not all(isinstance(x, str) and 0 < len(x) <= 300 for x in value)):
                raise _refuse("generation_bad_value", "loras is a list of at most 64 'file:weight' strings", key=key)
            out[key] = value
        else:   # a post id
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise _refuse("generation_bad_value", f"{key} is a post id", key=key)
            out[key] = value
    if not out:
        raise _refuse("generation_empty", "send at least one of the keys, or leave generation out", accepted=list(KEYS))
    return out


async def write(db, post_id: int, record: dict) -> str:
    """Write the record for post_id in the caller's transaction: 'written', 'same' (already there as sent), or 'kept'
    (the maker already wrote a different one — not overwritten). Refuses a post id that does not exist."""
    wanted = [record[k] for k in _POSTS if k in record]
    if record.get("derived_from") == post_id:
        raise _refuse("generation_bad_value", "derived_from is the post this one was made from, not itself",
                      key="derived_from")
    if wanted:
        found = {int(i) for (i,) in (await db.execute(
            sa.text("SELECT id FROM post WHERE id = ANY(:ids)"), {"ids": wanted})).all()}
        missing = [k for k in _POSTS if k in record and record[k] not in found]
        if missing:
            raise _refuse("generation_unknown_post", "derived_from and reference_post_id name posts that exist",
                          keys=missing)
    row = {k: record.get(k) for k in KEYS}
    row["loras"] = record.get("loras") or []
    before = (await db.execute(sa.text(
        "SELECT read_from, model, prompt, preset, seed, loras, derived_from, reference_post_id, batch, note "
        "FROM post_generation WHERE post_id = :p FOR UPDATE"), {"p": post_id})).mappings().first()
    if before is not None and before["read_from"] == WRITER:
        same = all((list(before[k] or []) if k == "loras" else before[k]) == row[k] for k in KEYS)
        return "same" if same else "kept"
    await db.execute(sa.text(
        "INSERT INTO post_generation (post_id, model, prompt, preset, seed, loras, derived_from, reference_post_id, "
        "batch, note, read_from) VALUES (:post_id, :model, :prompt, :preset, :seed, :loras, :derived_from, "
        ":reference_post_id, :batch, :note, :read_from) ON CONFLICT (post_id) DO UPDATE SET model = EXCLUDED.model, "
        "prompt = EXCLUDED.prompt, preset = EXCLUDED.preset, seed = EXCLUDED.seed, loras = EXCLUDED.loras, "
        "derived_from = EXCLUDED.derived_from, reference_post_id = EXCLUDED.reference_post_id, "
        "batch = EXCLUDED.batch, note = EXCLUDED.note, read_from = EXCLUDED.read_from "
        "WHERE post_generation.read_from <> 'writer'"),
        {**row, "post_id": post_id, "read_from": WRITER})
    return "written"
