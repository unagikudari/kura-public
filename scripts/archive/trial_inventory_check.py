#!/usr/bin/env python3
# Description: check the node-local worker-trial inventory runs what production runs (tagger/deploy/nodes.json, expected providers).
# Kind: tool (check)
# Effects: read-only (two local JSON files, nodes.json, tagger_expected_worker)
# Requires: psycopg2 (the kura-api venv), the canonical node's qualification.env paths
# Runs-on: primary
"""trial_inventory_check.py — exit 1 when a worker trial would not measure production.

    ~/.local/share/kura-api/venv/bin/python scripts/trial_inventory_check.py

Reads the paths the qualification unit uses (KURA_TAGGER_TRIAL_NODE_INVENTORY and
KURA_TAGGER_WORKER_TRIAL_PLAN in ~/.config/kura-tagger/qualification.env, or the
environment) and tagger/trial_inventory.py says what counts as drift.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tagger.trial_inventory import deployed, fleet_drift, runtime, trial_node  # noqa: E402

QUALIFICATION_ENV = Path.home() / ".config/kura-tagger/qualification.env"


def setting(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    try:
        for line in QUALIFICATION_ENV.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name:
                return value.strip()
    except OSError:
        pass
    return None


def main() -> int:
    inventory_path, settings_path = setting("KURA_TAGGER_TRIAL_NODE_INVENTORY"), setting("KURA_TAGGER_WORKER_TRIAL_PLAN")
    if not inventory_path or not settings_path:
        print("no trial inventory configured (qualification.env) — nothing to check")
        return 0
    overlay = json.loads(Path(inventory_path).read_text())["nodes"]
    settings = json.loads(Path(settings_path).read_text())
    decl = json.loads((REPO / "tagger/deploy/nodes.json").read_text())
    # 2026-12-03: what a trial runs is built from the deployment (tagger/worker_trial_dispatch.py),
    # so this checks that composition, not the local file's own copy of a node.
    workers = [w for w in settings.get("workers") or [] if w["host"] in decl["nodes"]]
    inventory = {w["host"]: trial_node(decl, w["host"], w["profile"], overlay) for w in workers}
    declared = {w["host"]: deployed(decl, w["host"], w["profile"]) for w in workers}
    settings = dict(settings, workers=[dict(w, **runtime(decl, w["host"], w["profile"]))
                                       if w["host"] in decl["nodes"] else w
                                       for w in settings.get("workers") or []])
    from tagger import kura_db
    conn = kura_db.connect_canonical()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT host, profile, expected_provider FROM tagger_expected_worker")
            expected = {(host, profile): provider for host, profile, provider in cur.fetchall()}
    finally:
        conn.close()
    problems = fleet_drift(inventory, settings, declared, expected)
    for line in problems:
        print(line)
    if not problems:
        print(f"trial inventory matches the deployment for {len(settings.get('workers') or [])} trialled workers")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
