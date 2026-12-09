#!/usr/bin/env python3
"""Read self-made images' generation record out of post.source into post_generation (0260, #284).

Self-made images were recognisable only by their source text, written four ways:

    comfyui://<host>/<file>                                     no settings; the batch is the host and the file's stem
    comfyui://<batch> | <scene>-<n> <note>                      a named batch; the rest is the note, kept whole
    comfyui | model=… | seed=… | ref=kura:<id> | <note> | prompt: …   settings; ref is a post imitated as a
                                                                reference — kept as reference_post_id, never a link
    kura:<id> | <note>   (a comfy conversion of post <id>)      derived_from <id>; the batch is the note

Anything else that mentions comfy is kept as 'unreadable' and counted — nothing is guessed and post.source is not
changed. Existing rows are kept unless --replace.

    scripts/post_generation_backfill.py [--dry-run] [--replace]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SELF_MADE = r"comfy"                              # which sources are looked at (case-insensitive)
_STEM = re.compile(r"^(.*?)(?:[_-]\d+_?)?\.[A-Za-z0-9]+$")


def stem(name: str) -> str:
    """'anima_00023_.png' -> 'anima', 'gen_00001_.png' -> 'gen', 'x.png' -> 'x'."""
    m = _STEM.match(name)
    return (m.group(1) if m else name) or name


def parse(source: str) -> dict:
    """The generation record a source text holds: {model, prompt, preset, seed, derived_from, reference_post_id,
    batch, note, read_from}; read_from is 'unreadable' when none of its lines is one of the four spellings. A source
    holds one source per line (a generated image may also carry the URL it was posted at): the first line in one of
    the four spellings is read."""
    for line in (source or "").splitlines() or [""]:
        out = _parse_line(line)
        if out["read_from"] != "unreadable":
            return out
    return out


def _parse_line(source: str) -> dict:
    out = {"model": None, "prompt": None, "preset": None, "seed": None, "derived_from": None,
           "reference_post_id": None, "batch": None, "note": None, "read_from": "unreadable"}
    s = (source or "").strip()
    m = re.match(r"^comfyui://([^/]+)/(.+)$", s)
    if m:
        out.update(batch=f"comfyui://{m.group(1)}/{stem(m.group(2))}", read_from="comfyui_url")
        return out
    m = re.match(r"^comfyui://([^/|\s]+)\s*\|\s*(.*)$", s)
    if m:   # a named batch: comfyui://<batch> | <scene>-<n> <note> — the rest is kept whole as the note, not split
        out.update(batch=f"comfyui://{m.group(1)}", note=m.group(2).strip() or None, read_from="comfyui_batch")
        return out
    if re.match(r"(?i)^comfyui\s*\|", s):
        notes = []
        for part in [x.strip() for x in s.split("|")[1:]]:
            if part.lower().startswith("prompt:"):
                out["prompt"] = part.split(":", 1)[1].strip() or None
            elif part.startswith("model="):
                out["model"] = part[6:].strip() or None
            elif part.startswith("seed=") and part[5:].strip().isdigit():
                out["seed"] = int(part[5:].strip())
            elif re.fullmatch(r"ref=kura:\d+", part):
                out["reference_post_id"] = int(part.split(":")[1])
            elif part:
                notes.append(part)
        out["note"] = " | ".join(notes) or None
        out["batch"] = "comfyui|" + "|".join(str(x) for x in (out["model"], out["reference_post_id"]) if x is not None)
        out["read_from"] = "comfyui_fields"
        return out
    m = re.match(r"^kura:(\d+)\s*\|\s*(.*comfy.*)$", s, re.I)
    if m:
        out.update(derived_from=int(m.group(1)), note=m.group(2).strip(), batch="kura|" + m.group(2).strip(),
                   read_from="kura_conversion")
        return out
    return out


async def run(db, *, dry_run=False, replace=False) -> dict:
    from sqlalchemy import text
    rows = (await db.execute(text("SELECT id, source FROM post WHERE source ~* :pat"), {"pat": SELF_MADE})).all()
    parsed = [{"post_id": int(i), **parse(src)} for i, src in rows]
    counts: dict[str, int] = {}
    for r in parsed:
        counts[r["read_from"]] = counts.get(r["read_from"], 0) + 1
    if not dry_run and parsed:
        conflict = ("ON CONFLICT (post_id) DO UPDATE SET model = EXCLUDED.model, prompt = EXCLUDED.prompt, "
                    "seed = EXCLUDED.seed, derived_from = EXCLUDED.derived_from, "
                    "reference_post_id = EXCLUDED.reference_post_id, batch = EXCLUDED.batch, note = EXCLUDED.note, "
                    "read_from = EXCLUDED.read_from" if replace else "ON CONFLICT (post_id) DO NOTHING")
        for i in range(0, len(parsed), 5000):
            await db.execute(text(
                "INSERT INTO post_generation (post_id, model, prompt, seed, derived_from, reference_post_id, batch, "
                "note, read_from) SELECT x.post_id, x.model, x.prompt, x.seed, x.derived_from, x.reference_post_id, "
                "x.batch, x.note, x.read_from FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(post_id int, "
                "model text, prompt text, seed bigint, derived_from int, reference_post_id int, batch text, note text, "
                f"read_from text) {conflict}"), {"rows": json.dumps(parsed[i:i + 5000])})
        await db.commit()
    return {"posts": len(parsed), "by_form": counts, "dry_run": dry_run}


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--replace", action="store_true", help="overwrite rows already read")
    args = a.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    async with async_session() as db:
        await db.execute(text("SET statement_timeout = '120s'"))
        print(json.dumps(await run(db, dry_run=args.dry_run, replace=args.replace), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
