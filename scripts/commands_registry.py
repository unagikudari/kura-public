#!/usr/bin/env python3
"""The one entry: `kura <area> <verb> [args]` runs what registry/commands.json declares (kura-ops #181, design
kura-ops:docs/flow-design.md §4.3).

registry/commands.json holds one row per command (area verb → entry, owner_lane, mode, runs_as, unit_ref). Only a
registered file is an entry point: tests/test_command_registry.py fails a script with `__main__` or an executable
bit that is neither registered nor in registry/commands-unregistered.txt, the list of the entry points that existed
when the registry began (12-05). That list only shrinks: register a line or archive it (scripts/archive/).

A row may carry `kind` (KINDS below): a command that is rarely run but needed — a restore, an importer, a hand-run backup — is never an
archive candidate for being unused (the lead 12-06: "no run in 30 days" is not a sign of death for these). A survey of
unused entry points asks may_archive_for_disuse() first.

  commands_registry.py                      every command, by area
  commands_registry.py <area>               that area's commands
  commands_registry.py <area> <verb> [args] run it (a .py with this python, a .sh with bash)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "registry/commands.json"
UNREGISTERED = "registry/commands-unregistered.txt"
#: walked as composed (extension files are not in git ls-files — the #181 archive missed them, cause composed_blind)
SKIP = {".git", ".claude", "node_modules", "__pycache__", "archive", "legacy", "build", ".venv", "tests"}
_MAIN = re.compile(r"__name__\s*==\s*['\"]__main__['\"]")


#: kinds of commands that are rarely run but needed (the lead 12-06, #181)
KINDS = {
    "restore": "restores something or proves a restore works — run when something is lost, or to rehearse it",
    "importer": "brings a library in from another program — run once per user, when they arrive",
    "backup": "a backup run by hand, not by a unit — needed when something is lost (its last success must stay fresh)",
}


def may_archive_for_disuse(row: dict) -> bool:
    """Whether a row can be put to the lead as an archive candidate because nothing ran it lately."""
    return row.get("kind") not in KINDS


def code_dirs(root: Path = ROOT) -> list[Path]:
    """The top-level directories git tracks. Composed extension files land inside them, and data does not: on primary,
    ~/kura/data-images holds the post images, and walking it took minutes (12-06)."""
    import subprocess
    names = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True).stdout.splitlines()
    return sorted({root / n.split("/", 1)[0] for n in names if "/" in n} - {root / s for s in SKIP})


def entry_points(root: Path = ROOT) -> set[str]:
    """Every .py/.sh in the checkout as composed that runs as a program: `__main__`, or the executable bit."""
    out = set()
    for d, dirs, files in (w for top in code_dirs(root) for w in os.walk(top, followlinks=True)):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            if not f.endswith((".py", ".sh")):
                continue
            p = Path(d) / f
            if os.access(p, os.X_OK) or _MAIN.search(p.read_text(encoding="utf-8", errors="ignore")):
                out.add(str(p.relative_to(root)))
    return out


def unit_entries(root: Path = ROOT) -> dict[str, list[str]]:
    """{entry: [repo units whose ExecStart runs it]} — by path, `-m module` or `module:app`."""
    found: dict[str, list[str]] = {}
    for unit in sorted((root / "systemd/user").glob("*.service")):
        text = unit.read_text(errors="ignore").replace("\\\n", " ")
        execs = " ".join(m.group(1) for m in re.finditer(r"^ExecStart=(.*)$", text, re.M))
        paths = set(re.findall(r"(?:kura/|%h/kura/|\s|^)((?:scripts|tagger|api|web|ops)/[\w./-]+\.(?:py|sh))", execs))
        for mod in re.findall(r"(?:-m\s+|\s)((?:scripts|tagger|api)(?:\.\w+)+)(?::\w+)?", execs):
            paths.add(mod.replace(".", "/") + ".py")
        for p in paths:
            if (root / p).exists():
                found.setdefault(p, []).append(unit.name)
    return found


EXTENSION_ROWS = "registry/commands.d"   # one <extension>.json per composed extension, from its own repository


def load(root: Path = ROOT) -> dict:
    """The core registry with each composed extension's rows (registry/commands.d/*.json, same schema). An extension
    registers its own entry points in its repository; a key or an entry both sides declare is an error."""
    doc = json.loads((root / REGISTRY).read_text())
    for f in sorted((root / EXTENSION_ROWS).glob("*.json")):
        ext = json.loads(f.read_text())
        if ext.get("schema") != doc["schema"]:
            raise ValueError(f"{f.relative_to(root)}: schema {ext.get('schema')!r}, not {doc['schema']!r}")
        for key, row in ext["entries"].items():
            if key in doc["entries"]:
                raise ValueError(f"{f.relative_to(root)}: {key!r} is already a row")
            doc["entries"][key] = row
    return doc


def unregistered(root: Path = ROOT) -> list[str]:
    return [l for l in (root / UNREGISTERED).read_text().splitlines() if l.strip()]


def main(argv: list[str]) -> int:
    rows = load()["entries"]
    if not argv or argv[0] in ("-h", "--help") or (len(argv) == 1 and not any(k.startswith(argv[0] + " ") for k in rows)):
        if argv and argv[0] not in ("-h", "--help"):
            print(f"no area {argv[0]!r}", file=sys.stderr)
        print(__doc__.split("\n\n")[0])
        area = None
    else:
        area = argv[0]
    if len(argv) <= 1:
        for k, r in rows.items():
            if area is None or k.startswith(area + " "):
                print(f"  kura {k:<34} {r['does'][:90]}")
        return 0
    key = f"{argv[0]} {argv[1]}"
    if key not in rows:
        print(f"no command {key!r} — `kura {argv[0]}` lists that area", file=sys.stderr)
        return 2
    entry = ROOT / rows[key]["entry"]
    cmd = ["bash", str(entry)] if entry.suffix == ".sh" else [sys.executable, str(entry)]
    os.execvp(cmd[0], cmd + argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
