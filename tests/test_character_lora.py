"""kura_character_lora / character_words_family / character_families (0238, #210, docs/notes/character-lora-design.md):
families are derived from the linked LoRAs' base_model plus the words-only families; a retired LoRA drops out on its own;
only the functions write; and the import reads kura-comfy's wildcard shape."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from full_schema import cluster, load

REPO = Path(__file__).resolve().parents[1]


def test_the_import_reads_lora_lines_and_families(tmp_path):
    spec = importlib.util.spec_from_file_location("character_import", REPO / "scripts/character_import.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    (tmp_path / "characters.json").write_text(json.dumps({"kaede": {"label": "K", "families": ["anima"]},
                                                          "words": {"label": "W", "families": ["sdxl"]}}))
    (tmp_path / "anima").mkdir()
    (tmp_path / "kaede.txt").write_text("<lora:higuchi_kaede:0.8>, 1girl\n")
    (tmp_path / "anima" / "kaede.txt").write_text("<lora:Kaede_SDXL.safetensors>, 1girl\n")
    (tmp_path / "words.txt").write_text("1girl, long hair\n")
    got = mod.read_wildcards(tmp_path)
    assert got["kaede"]["refs"] == {"higuchi_kaede": 0.8, "kaede_sdxl.safetensors": 0.8}
    assert got["words"]["refs"] == {} and got["words"]["families"] == ["sdxl"]


def test_families_follow_the_linked_loras_and_only_the_functions_write():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def scenario(url):
        engine = create_async_engine(url)

        async def run(sql, **p):
            async with engine.begin() as db:
                await db.execute(text('SET LOCAL SESSION AUTHORIZATION "kura"'))
                r = await db.execute(text(sql), p)
                return r.all() if r.returns_rows else []

        async def fams(key):
            return {r[0]: r[1] for r in await run("SELECT family, source FROM character_families WHERE character_key = :k", k=key)}

        await run("INSERT INTO kura_character(key,label) VALUES ('kaede','K'),('words','W')")
        await run("INSERT INTO lora_asset(id,name,status,origin,base_model) VALUES (1,'a','available','imported','anima'),"
                  "(2,'b','available','imported','sdxl')")
        await run("SELECT kura_character_link_lora('kaede', 1, 0.8, 'test')")
        lid = (await run("SELECT kura_character_link_lora('kaede', 2, 0.7, 'test')"))[0][0]
        assert (await run("SELECT kura_character_link_lora('kaede', 2, 0.7, 'test')"))[0][0] is None   # once
        assert await fams("kaede") == {"anima": "lora", "sdxl": "lora"}

        # a retired LoRA leaves the families by itself; the link stays (it comes back with a restore)
        await run("SELECT lora_asset_retire(2, 'test', 'not needed (test)', 'unneeded')")
        assert await fams("kaede") == {"anima": "lora"}
        assert (await run("SELECT count(*) FROM kura_character_lora WHERE unlinked_at IS NULL"))[0][0] == 2

        # words only: claimed until someone checks it; verified needs a date and a pool or posts
        await run("SELECT character_words_family_record('words','sdxl','claimed','{}', 'test')")
        assert await fams("words") == {"sdxl": "words_claimed"}
        with pytest.raises(Exception):
            await run("SELECT character_words_family_record('words','sdxl','verified','{\"date\":\"2026-12-05\"}', 'test')")
        await run("SELECT character_words_family_record('words','sdxl','verified','{\"date\":\"2026-12-05\",\"pool\": 1}', 'test')")
        assert await fams("words") == {"sdxl": "words_verified"}
        await run("SELECT character_words_family_record('words','sdxl','withdrawn','{}', 'test')")
        assert await fams("words") == {}

        # unlink needs a reason; nothing writes the tables directly
        with pytest.raises(Exception):
            await run("SELECT kura_character_unlink_lora(:i, 'test', '')", i=lid)
        await run("SELECT kura_character_unlink_lora(:i, 'test', 'wrong LoRA (test)')", i=lid)
        for sql in ("INSERT INTO kura_character_lora(character_key,lora_asset_id,linked_by) VALUES ('kaede',1,'x')",
                    "UPDATE kura_character_lora SET weight = 1", "DELETE FROM kura_character_lora",
                    "INSERT INTO character_words_family(character_key,family,status,recorded_by) VALUES ('words','x','claimed','x')",
                    "DELETE FROM character_words_family"):
            with pytest.raises(Exception):
                await run(sql)
        await engine.dispose()

    with cluster() as (home, port):
        asyncio.run(scenario(load(home, port, head=True)))
