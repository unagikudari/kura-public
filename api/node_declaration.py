"""Where the product reads the node declaration from (product/ops split, #188, docs/notes/node-declaration-path.md).

The declaration of this household's nodes (canonical, per-node env, thermal_pace, trial settings) is ops data, owned by
kura-ops. Product code never names its file: it asks this module. The default is the user's config place,
$XDG_CONFIG_HOME/kura/nodes.json (~/.config/kura/nodes.json) — a generic product location, not this household's path;
kura-ops delivers the file there (kura-checkout-pull pulls it from the ops repository, 12-05). KURA_NODES_DECLARATION
overrides it (tests; the Steam Deck, which cannot reach the ops repository, sets it in its declared env).
Stdlib only (the worker, the API and shell-started tools import it).
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

ENV = "KURA_NODES_DECLARATION"


def _default(environ: Mapping[str, str]) -> Path:
    config = (environ.get("XDG_CONFIG_HOME") or "").strip() or str(Path(environ.get("HOME") or Path.home()) / ".config")
    return Path(config) / "kura" / "nodes.json"


def path(environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    return Path((environ.get(ENV) or "").strip() or _default(environ))


def load(environ: Mapping[str, str] | None = None) -> dict:
    """The whole declaration. Raises FileNotFoundError / ValueError like reading the file did."""
    return json.loads(path(environ).read_text(encoding="utf-8"))
