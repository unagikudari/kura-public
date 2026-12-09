#!/usr/bin/env python3
"""Print the repo files a Python entry module can import, as git pathspecs on one line (stdlib only, nothing run).

checkout-pull restarts a unit only when its code changed (scripts/kura_checkout_pull.sh, unit_paths). For the tagger
workers that used to mean the whole repo, so every merge — an API route, a dashboard, a migration — restarted every
node's worker and cost each one a ~7-minute model reload (kuralead 2026-12-04: trainer at 12:00:52, primary twice in the
morning). This walks the import statements — module-level and inside functions, absolute and relative — from the
entry modules through the repo's packages, and prints the files reached plus the package __init__.py files on the way.
Data the worker reads at run time (nodes.json, patches, releases) is not code: tagger_deploy.py applies unit changes,
and releases hot-swap.

    python3 scripts/unit_code_closure.py tagger/worker.py tagger/loop.py tagger/nodec_autotag_worker.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGES = ("tagger", "api", "scripts")


def module_file(name: str) -> Path | None:
    parts = name.split(".")
    if parts[0] not in PACKAGES:
        # scripts/ is put on sys.path by several callers, which then import its modules by bare name (import kura_dsn)
        bare = REPO / "scripts" / f"{parts[0]}.py"
        return bare if len(parts) == 1 and bare.is_file() else None
    base = REPO.joinpath(*parts)
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def imports(path: Path) -> set[str]:
    rel = path.relative_to(REPO).with_suffix("")
    package = list(rel.parts[:-1]) if path.name != "__init__.py" else list(rel.parts[:-1])
    names: set[str] = set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - node.level + 1] if node.level > 1 else package
                prefix = ".".join(base + ([node.module] if node.module else []))
            else:
                prefix = node.module or ""
            if prefix:
                names.add(prefix)
                names.update(f"{prefix}.{a.name}" for a in node.names)
    return names


def closure(entries: list[Path]) -> set[Path]:
    seen: set[Path] = set()
    todo = [p.resolve() for p in entries]
    while todo:
        path = todo.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for name in imports(path):
            target = module_file(name)
            if target is not None and target not in seen:
                todo.append(target)
            parts = name.split(".")
            for i in range(1, len(parts)):
                init = REPO.joinpath(*parts[:i], "__init__.py")
                if parts[0] in PACKAGES and init.is_file() and init not in seen:
                    todo.append(init)
    return seen


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    files = closure([REPO / a for a in argv])
    print(" ".join(sorted(str(p.relative_to(REPO)) for p in files)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
