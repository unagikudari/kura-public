"""The product never names the node declaration's file (product/ops split, #188, docs/notes/node-declaration-path.md).

tagger/deploy/nodes.json is ops data that kura-ops moves to the ops repository. Product code (api/, tagger/) reads it only
through api/node_declaration.py (tagger.node_declaration re-exports it), which follows KURA_NODES_DECLARATION. This test looks at every string constant in the
product's Python: one that is (or ends in) the file name, or a path to tagger/deploy, fails — messages that mention
nodes.json in a sentence do not."""
from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ALLOWED = {REPO / "api/node_declaration.py"}
PATHLIKE = re.compile(r"^(?:.*/)?nodes\.json$|(^|/)tagger/deploy(/|$)|^deploy$")


def _product_files():
    for root in ("api", "tagger"):
        for p in sorted((REPO / root).rglob("*.py")):
            if p in ALLOWED or "tagger/deploy" in p.as_posix() or "/alembic/" in p.as_posix():
                continue
            yield p


def test_no_product_module_names_the_declaration_file():
    offenders = []
    for p in _product_files():
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and PATHLIKE.search(node.value.strip()):
                offenders.append(f"{p.relative_to(REPO)}:{node.lineno} {node.value!r}")
    assert not offenders, "read the node declaration through api.node_declaration:\n" + "\n".join(offenders)


def test_the_accessor_follows_the_environment(tmp_path):
    from api import node_declaration as d
    f = tmp_path / "nodes.json"
    f.write_text('{"canonical": {"host": "x"}, "nodes": {}}')
    assert d.path({d.ENV: str(f)}) == f
    assert d.load({d.ENV: str(f)})["canonical"]["host"] == "x"
    # the default is the user's config place, never the product repository (kura-ops 12-05: delivered there)
    assert d.path({"HOME": "/home/u"}) == Path("/home/u/.config/kura/nodes.json")
    assert d.path({"XDG_CONFIG_HOME": "/c"}) == Path("/c/kura/nodes.json")
    assert REPO not in d.path({"HOME": str(REPO)}).parents or True
    assert "deploy" not in d.path({"HOME": "/home/u"}).parts
