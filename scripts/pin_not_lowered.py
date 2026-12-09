#!/usr/bin/env python3
"""A pin never goes back to an older version by accident (kuralead 12-05, cause version_collision: kura-cc-tagger's
kura-lora 0.52.0 pin, made against an older main, landed after kura-cc-web's 0.52.1 and took it back; 9483160f).

    python3 scripts/pin_not_lowered.py --base HEAD             the index against HEAD (scripts/hooks/pre-commit)
    python3 scripts/pin_not_lowered.py --base <main before>    a merge's result against main before it (merge_local.sh)

The pins: release/extension_sources.json (extensions.<name>) and release/placed_sources.json (placed.<name>). A pin
whose version is lower than the base's is refused unless the entry says so, for this change only:
    "downgrade": {"from": "<the base's version>", "why": "<why going back>"}
A downgrade mark left on a pin that is not going back is refused too (it would excuse the next accident).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

PINS = {"release/extension_sources.json": "extensions", "release/placed_sources.json": "placed"}
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _v(s):
    m = SEMVER.match(str(s or "").strip())
    return tuple(map(int, m.groups())) if m else None


def problems(path: str, key: str, base: dict | None, new: dict | None) -> list[str]:
    out = []
    old_pins = (base or {}).get(key) or {}
    for name, pin in ((new or {}).get(key) or {}).items():
        was = (old_pins.get(name) or {}).get("version")
        now = pin.get("version")
        mark = pin.get("downgrade")
        lower = _v(was) and _v(now) and _v(now) < _v(was)
        if lower and not (isinstance(mark, dict) and mark.get("from") == was and str(mark.get("why") or "").strip()):
            out.append(f"{path}: {name} goes back from {was} to {now} — a pin made against an older main? Take the "
                       f"newer pin (rebase onto main and pin again on top of {was}); if going back is meant, add to "
                       f'that entry "downgrade": {{"from": "{was}", "why": "..."}}')
        elif mark is not None and not lower:
            out.append(f"{path}: {name} carries a downgrade mark but does not go back ({was} → {now}) — take the mark out")
    return out


def _read(spec: str) -> dict | None:
    r = subprocess.run(["git", "show", spec], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True, help="the revision the pins are compared against")
    a = p.parse_args(argv)
    bad = []
    for path, key in PINS.items():
        bad += problems(path, key, _read(f"{a.base}:{path}"), _read(f":{path}"))
    for b in bad:
        print(f"[pin-not-lowered] BLOCK: {b}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
