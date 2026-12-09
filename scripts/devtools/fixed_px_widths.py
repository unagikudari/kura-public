#!/usr/bin/env python3
"""Fixed px widths in the web's source (#289, docs/notes/layout-width.md).

Widths are built from relative values (% fr rem clamp minmax, container queries). A declaration that decides a width —
width, min-/max-width, flex-basis, flex, inline-size, grid-template-columns, grid-auto-columns — with a px length of 2px
or more is counted (1px is a hairline, not a width). What is there today is recorded per file as a debt in
release/fixed_px_widths.json; a debt may only shrink, and a file without one may have none.

    python3 scripts/devtools/fixed_px_widths.py            # report (JSON): per file, and the files that grew
    python3 scripts/devtools/fixed_px_widths.py --tighten  # lower the recorded debts to what is left (never raises)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEBTS = REPO / "release" / "fixed_px_widths.json"
SUFFIXES = (".svelte", ".css", ".ts")
PROP = re.compile(r"(?<![-\w])(width|min-width|max-width|flex-basis|flex|inline-size|min-inline-size|max-inline-size|"
                  r"grid-template-columns|grid-auto-columns)\s*:\s*([^;{}\n]*)", re.I)
PX = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)px\b")


def count(text: str) -> list[tuple[int, str]]:
    """(line, declaration) for each width-deciding declaration with a px length of 2px or more."""
    out = []
    for m in PROP.finditer(text):
        if any(float(v) >= 2 for v in PX.findall(m.group(2))):
            out.append((text.count("\n", 0, m.start()) + 1, m.group(0).strip()[:80]))
    return out


def tracked() -> list[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "web/src"], capture_output=True, text=True, check=True).stdout
    return sorted(p for p in out.splitlines() if p.endswith(SUFFIXES))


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
        DEBTS.write_text(json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=False) + "\n")
        r = scan(doc)
    print(json.dumps(r, indent=1, ensure_ascii=False))
    return 1 if r["grown"] else 0


if __name__ == "__main__":
    sys.exit(main())
