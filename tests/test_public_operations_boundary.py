"""The public boundary (#186): a product file — what the public artifact keeps (release/public_artifact_policy.json) and
not an operations path (release/public_operations_boundary.json) — names no node, agent, fleet file, home path or task
table of this house, and imports no operations script. Today's references are per-file debts that only shrink."""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_s = importlib.util.spec_from_file_location("public_operations_boundary", REPO / "scripts/devtools/public_operations_boundary.py")
B = importlib.util.module_from_spec(_s); _s.loader.exec_module(B)


def test_no_new_operations_reference_in_product_files():
    r = B.scan()
    grown = {p: (v["recorded"], v["count"], v["first"]) for p, v in r["grown"].items()}
    assert not grown, (
        f"A product file names this house's operations (node, agent, nodes.json, tagger/deploy/, /home/…, kura_task) or "
        f"imports an operations script: {grown}. Make it data (a setting, the registry, an argument) or move the file to "
        f"an operations path in release/public_operations_boundary.json — do not raise its debt.")


def test_debts_only_shrink_and_stay_true():
    r = B.scan()
    assert not r["shrunk"], (
        f"These files now name operations less than their recorded debt: {r['shrunk']}. Good — record it: "
        f"python3 scripts/devtools/public_operations_boundary.py --tighten")


def test_the_scanner_sees_a_new_reference(tmp_path, monkeypatch):
    boundary = {"tokens": [{"id": "node", "pattern": r"\bevo\b"}], "operations_paths": [], "debts": {}}
    m = B._manifest()
    monkeypatch.setattr(m, "_tracked", lambda: [("api/x.py", "0")])
    monkeypatch.setattr(m, "exclusion", lambda path, policy: None)
    monkeypatch.setattr(B, "_manifest", lambda: m)
    monkeypatch.setattr(B, "REPO", tmp_path)
    (tmp_path / "api").mkdir()
    (tmp_path / "api/x.py").write_text("HOST = 'primary'\n")
    (tmp_path / "release").mkdir()
    (tmp_path / "release/public_artifact_policy.json").write_text("{}")
    monkeypatch.setattr(B, "POLICY", tmp_path / "release/public_artifact_policy.json")
    r = B.scan(boundary)
    assert r["grown"]["api/x.py"]["count"] == 1 and r["grown"]["api/x.py"]["first"][0]["kind"] == "node"
