"""The one road from Kura to ComfyUI (docs/notes/character-lora-design.md「書き出しの道」, the lead 12-06).

    GET /api/comfy/export                      characters (characters.json's shape) and each LoRA's trigger words,
                                               read by kura-comfy's overlay/tools/export/pull.py — never edited by hand
    PUT /api/comfy/characters/{key}/era        a character's clothing era (kura-comfy bases.json `era` axis), with why

characters: label (kura_character); minor / adult_confirmed / minor_reason from the owner's answer only (character_age —
never from evidence or a guess); families (character_families); era (character_era) where there is one.
lora_triggers: lora_concept.trigger per lora_asset.comfy_ref, retired assets left out.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.routers.age import _asker, canonical
from api.routers.characters import _exists, _key

router = APIRouter(prefix="/api/comfy", dependencies=[Depends(canonical)])
SCHEMA = "kura-comfy-export/1"

CHARACTERS = """
SELECT ca.key, ca.label, ca.state, coalesce(ca.reason, '') AS reason, e.era,
       coalesce((SELECT array_agg(f.family ORDER BY f.family) FROM character_families f WHERE f.character_key = ca.key),
                '{}') AS families
FROM character_age ca
LEFT JOIN character_era e ON e.character_key = ca.key
ORDER BY ca.key"""

TRIGGERS = """
SELECT a.comfy_ref, array_agg(c.trigger ORDER BY c.id) AS triggers
FROM lora_concept c JOIN lora_asset a ON a.id = c.lora_id
WHERE a.comfy_ref IS NOT NULL AND a.comfy_ref <> '' AND a.status <> 'retired' AND btrim(c.trigger) <> ''
GROUP BY a.comfy_ref
ORDER BY a.comfy_ref"""


def character_entry(row) -> dict:
    """one characters.json entry from the database row (the owner's answer decides minor / adult_confirmed)."""
    out = {"label": row["label"], "minor": row["state"] == "minor",
           "minor_reason": row["reason"] if row["state"] in ("minor", "not_minor", "unknown") else "",
           "families": list(row["families"] or []), "adult_confirmed": row["state"] == "not_minor"}
    if row["era"]:
        out["era"] = row["era"]
    return out


@router.get("/export")
async def export(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    await _asker(request, db)          # a signed-in user or agent token: the export names characters and their ages
    response.headers["Cache-Control"] = "private, no-store"
    chars = {r["key"]: character_entry(r) for r in (await db.execute(text(CHARACTERS))).mappings()}
    triggers = {r["comfy_ref"]: list(r["triggers"]) for r in (await db.execute(text(TRIGGERS))).mappings()}
    return {"schema": SCHEMA, "characters": chars, "lora_triggers": triggers}


class Era(BaseModel):
    model_config = ConfigDict(extra="forbid")
    era: str = Field(max_length=40)              # empty removes it
    reason: str = Field(min_length=3, max_length=500)


@router.put("/characters/{key}/era")
async def set_era(key: str, body: Era, request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    uid, _via = await _asker(request, db)
    await _exists(db, _key(key))
    by = (await db.execute(text('SELECT name FROM "user" WHERE id = :u'), {"u": uid})).scalar() or str(uid)
    era = body.era.strip()
    if era:
        await db.execute(text(
            "INSERT INTO character_era (character_key, era, reason, recorded_by) VALUES (:k, :e, :r, :b) "
            "ON CONFLICT (character_key) DO UPDATE SET era = EXCLUDED.era, reason = EXCLUDED.reason, "
            "recorded_by = EXCLUDED.recorded_by, recorded_at = now()"), {"k": key, "e": era, "r": body.reason.strip(), "b": by})
    else:
        await db.execute(text("DELETE FROM character_era WHERE character_key = :k"), {"k": key})
    await db.commit()
    return {"key": key, "era": era or None}
