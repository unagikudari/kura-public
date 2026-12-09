"""Every ORM attribute the API routers name must exist on the model (12-05: Tag.suggestions left the ORM in
1.454.0 while api/routers/tags.py still loaded it, and every tag detail page answered 500 for ten hours)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _models():
    from api.db import models
    return {name: cls for name, cls in vars(models).items() if isinstance(cls, type) and hasattr(cls, "__tablename__")}


@pytest.mark.parametrize("path", sorted((REPO / "api" / "routers").glob("*.py")), ids=lambda p: p.name)
def test_router_names_only_attributes_the_models_have(path):
    models = _models()
    text = path.read_text(encoding="utf-8")
    imported = set(re.findall(r"\b(" + "|".join(map(re.escape, models)) + r")\b", text))
    missing = []
    for name in sorted(imported):
        for attr in set(re.findall(rf"\b{name}\.([A-Za-z_][A-Za-z0-9_]*)", text)):
            if not hasattr(models[name], attr):
                missing.append(f"{name}.{attr}")
    assert not missing, f"{path.name} names attributes its models lack: {missing}"
