#!/usr/bin/env python3
"""How far each product file is over its recorded operations debt (#186), judged by main's scanner and main's debts.

    python3 boundary_excess.py <dir holding main's scanner.py and boundary.json>     (run in the tree to judge)

scripts/merge_local.sh runs it on main before the merge and on the merged tree after, from copies of main's scanner
and boundary saved before the merge: a branch never brings the scanner it is judged by, and cannot raise a debt to
pass. The merged tree's tokens and operations paths are used (a branch may move its own script to the operations
side). Prints {path: {"over": n, "first": [...]}} for every file over its debt."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def excess(saved: Path, tree: Path) -> dict:
    spec = importlib.util.spec_from_file_location("main_boundary_scanner", saved / "scanner.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.REPO = tree
    m.BOUNDARY = tree / "release" / "public_operations_boundary.json"
    m.POLICY = tree / "release" / "public_artifact_policy.json"
    b = json.loads(m.BOUNDARY.read_text())
    b["debts"] = json.loads((saved / "boundary.json").read_text()).get("debts", {})
    return {p: {"over": v["count"] - v["recorded"], "first": v["first"]} for p, v in m.scan(b)["grown"].items()}


if __name__ == "__main__":
    print(json.dumps(excess(Path(sys.argv[1]), Path.cwd()), ensure_ascii=False))
