"""GET /api/comfy/export (docs/notes/character-lora-design.md「書き出しの道」, the lead 12-06): characters.json's shape
from Kura's tables, the owner's answer alone deciding minor / adult_confirmed, the era from character_era (0279), and
each LoRA's trigger words by comfy_ref with retired assets left out."""
from __future__ import annotations

import asyncio

from full_schema import cluster, load

from api.routers import comfy_export as ce


def test_the_owners_answer_alone_decides_minor_and_adult_confirmed():
    row = lambda state, reason="", era=None: {"label": "L", "state": state, "reason": reason, "era": era,  # noqa: E731
                                              "families": ["sdxl", "anima"]}
    assert ce.character_entry(row("minor", "canon 16")) == {"label": "L", "minor": True, "minor_reason": "canon 16",
                                                            "families": ["sdxl", "anima"], "adult_confirmed": False}
    assert ce.character_entry(row("not_minor", "adult in canon"))["adult_confirmed"] is True
    unrec = ce.character_entry(row("unrecorded", "stale"))
    assert unrec["minor"] is False and unrec["adult_confirmed"] is False and unrec["minor_reason"] == ""
    assert "era" not in unrec and ce.character_entry(row("unrecorded", era="和装"))["era"] == "和装"


def test_the_export_reads_families_era_and_triggers_from_the_tables():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **p):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), p)
                return r.mappings().all() if r.returns_rows else []

        await run("INSERT INTO kura_character(key,label) VALUES ('emma','Emma'),('kaede','K')")
        await run("INSERT INTO lora_asset(id,name,status,origin,base_model,comfy_ref) VALUES "
                  "(1,'a','available','imported','anima','emma_anima.safetensors'),"
                  "(2,'b','available','imported','sdxl','sekali.safetensors'),"
                  "(3,'c','available','imported','anima','gone.safetensors')")
        await run("SELECT kura_character_link_lora('emma', 1, 0.8, 'test')")
        await run("INSERT INTO lora_concept(lora_id, trigger) VALUES (2,'@sekalihard'),(2,'@sekalisoft'),(3,'gone')")
        await run("SELECT lora_asset_retire(3, 'test', 'not needed (test)', 'unneeded')")
        await run("INSERT INTO character_era(character_key, era, reason, recorded_by) VALUES ('emma','和装','test','test')")

        chars = {r["key"]: ce.character_entry(r) for r in await run(ce.CHARACTERS)}
        assert chars["emma"] == {"label": "Emma", "minor": False, "minor_reason": "", "families": ["anima"],
                                 "adult_confirmed": False, "era": "和装"}
        assert chars["kaede"]["families"] == [] and "era" not in chars["kaede"]
        trig = {r["comfy_ref"]: list(r["triggers"]) for r in await run(ce.TRIGGERS)}
        assert trig == {"sekali.safetensors": ["@sekalihard", "@sekalisoft"]}
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
