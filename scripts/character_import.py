#!/usr/bin/env python3
"""One-time move of which LoRAs a character uses, and its words-only families, from kura-comfy's chara wildcards into
0238's tables (#210, docs/notes/character-lora-design.md).

  <lora:NAME:w> in custom_wildcards/chara/**/<key>.txt   -> kura_character_lora (NAME resolves to lora_asset.comfy_ref)
  characters.json families not explained by those LoRAs  -> character_words_family 'claimed' (an open question:
                                                            nobody has recorded checking it, kuralead 12-05)

One transaction. Without --apply it rolls back after printing what it would do and every family that changes
(the LoRA-derived families against the file). Refuses when a reference does not resolve to exactly one asset.

  scripts/character_import.py --wildcards PATH/custom_wildcards/chara [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
LORA = re.compile(r"<lora:([^:>]+)(?::([0-9.]+))?")
BY = "migration from kura-comfy wildcards (kura-cc-tagger 2026-12-05)"


def read_wildcards(root: Path):
    """{key: {"label", "families", "refs": {stem: weight}}} from characters.json and the wildcard files."""
    doc = json.loads((root / "characters.json").read_text())
    out = {}
    for key, v in doc.items():
        refs = {}
        for f in root.glob(f"**/{key}.txt"):
            for name, w in LORA.findall(f.read_text(errors="replace")):
                refs[name.split("/")[-1].lower()] = float(w) if w else 0.8
        out[key] = {"label": v.get("label") or key, "families": sorted(set(v.get("families") or [])), "refs": refs}
    return out


async def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--wildcards", type=Path, required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session

    chars = read_wildcards(args.wildcards)
    report = {"apply": args.apply, "characters": len(chars)}
    async with async_session() as db:
        assets = {}
        for i, ref, base, status in (await db.execute(text("SELECT id, comfy_ref, base_model, status FROM lora_asset"))).all():
            assets.setdefault(re.sub(r"\.safetensors$", "", (ref or "").split("/")[-1]).lower(), []).append((i, base, status))
        bad = {k: [r for r in c["refs"] if len(assets.get(r, [])) != 1] for k, c in chars.items()}
        bad = {k: v for k, v in bad.items() if v}
        if bad:
            raise SystemExit(f"references that do not resolve to exactly one lora_asset: {bad}")
        await db.execute(text("INSERT INTO kura_character (key, label) SELECT * FROM unnest(CAST(:k AS text[]), CAST(:l AS text[])) "
                              "ON CONFLICT (key) DO NOTHING"), {"k": list(chars), "l": [c["label"] for c in chars.values()]})
        links = claimed = 0
        changes = {}
        for key, c in sorted(chars.items()):
            derived = set()
            for stem, w in c["refs"].items():
                i, base, status = assets[stem][0]
                if (await db.execute(text("SELECT kura_character_link_lora(:k, :i, :w, :by)"),
                                     {"k": key, "i": i, "w": w, "by": BY})).scalar() is not None:
                    links += 1
                if status != "retired" and base:
                    derived.add(base)
            for fam in sorted(set(c["families"]) - derived):
                done = (await db.execute(text("SELECT 1 FROM character_words_family WHERE character_key = :k AND family = :f"),
                                         {"k": key, "f": fam})).first()
                if not done:
                    await db.execute(text("SELECT character_words_family_record(:k, :f, 'claimed', CAST(:e AS jsonb), :by)"),
                                     {"k": key, "f": fam, "by": BY,
                                      "e": json.dumps({"from": "characters.json families", "note": "no LoRA of this family is linked; nobody recorded checking it"})})
                    claimed += 1
            now = sorted(derived | set(c["families"]))
            if now != c["families"]:
                changes[key] = {"file": c["families"], "families": now}
        fams = (await db.execute(text("SELECT source, count(*) FROM character_families GROUP BY 1"))).all()
        report.update({"links": links, "words_claimed": claimed, "families_by_source": dict(fams), "families_changed": changes,
                       "words_only": sorted(k for k, c in chars.items() if not c["refs"])})
        if args.apply:
            await db.commit(); report["committed"] = True
        else:
            await db.rollback(); report["committed"] = False
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    from ops.install.node_files import node_file  # kura #91: api/env from the main checkout, also from a worktree
    _env = node_file("api/env")
    for line in _env.read_text().splitlines() if _env.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
    asyncio.run(main())
