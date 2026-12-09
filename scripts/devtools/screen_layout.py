#!/usr/bin/env python3
"""Layout written in a screen (#385, docs/notes/ui-layout-scroll.md §3-4).

A screen (web/src/routes/**/*.svelte) styles colour, type and spacing; layout comes from the parts in web/src/lib/layout
(Stack, Row, Sidebar, Grid, Scroll, Layer) and ViewportLock. In a screen's <style> this counts the declarations that
decide layout: display flex/grid, position absolute/fixed/sticky, overflow hidden/auto/scroll, z-index, and a vh/dvh/svh
length. What is there today is recorded per file in release/screen_layout.json; a debt may only shrink, and a screen
without one may have none — a screen moved onto the parts loses its debt.

    python3 scripts/devtools/screen_layout.py            # report (JSON): per file, and the files that grew
    python3 scripts/devtools/screen_layout.py --tighten  # lower the recorded debts to what is left (never raises)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEBTS = REPO / "release" / "screen_layout.json"
STYLE = re.compile(r"<style[^>]*>(.*?)</style>", re.S | re.I)
COMMENT = re.compile(r"/\*.*?\*/", re.S)
DECL = re.compile(r"(?<![-\w])(display\s*:\s*(?:inline-)?(?:flex|grid)\b|position\s*:\s*(?:absolute|fixed|sticky)\b|"
                  r"overflow(?:-[xy])?\s*:\s*[^;{}\n]*\b(?:hidden|auto|scroll)\b|z-index\s*:\s*[^;{}\n]+|"
                  r"[a-z-]+\s*:\s*[^;{}\n]*?(?<![\w.])\d+(?:\.\d+)?[dsl]?vh\b)", re.I)


def count(svelte: str) -> list[tuple[int, str]]:
    """(line, declaration) for each layout declaration inside the file's <style> blocks."""
    out = []
    for block in STYLE.finditer(svelte):
        css = COMMENT.sub(lambda m: " " * len(m.group(0)), block.group(1))
        for m in DECL.finditer(css):
            out.append((svelte.count("\n", 0, block.start(1) + m.start()) + 1, m.group(0).strip()[:80]))
    return out


def tracked() -> list[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "web/src/routes"], capture_output=True, text=True,
                         check=True).stdout
    return sorted(p for p in out.splitlines() if p.endswith(".svelte"))


def scan(debts: dict | None = None) -> dict:
    debts = json.loads(DEBTS.read_text()) if debts is None else debts
    recorded = debts.get("debts", {})
    files, grown = {}, {}
    for path in tracked():
        found = count((REPO / path).read_text(encoding="utf-8", errors="ignore"))
        if found:
            files[path] = len(found)
        if len(found) > recorded.get(path, 0):
            grown[path] = {"recorded": recorded.get(path, 0), "count": len(found), "first": found[:3]}
    return {"total": sum(files.values()), "files": files, "grown": grown}


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--tighten", action="store_true")
    args = a.parse_args(argv)
    r = scan()
    if args.tighten:
        doc = json.loads(DEBTS.read_text())
        doc["debts"] = {p: min(n, r["files"].get(p, 0)) for p, n in doc["debts"].items() if r["files"].get(p, 0)}
        DEBTS.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        r = scan(doc)
    print(json.dumps(r, indent=1, ensure_ascii=False))
    return 1 if r["grown"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
