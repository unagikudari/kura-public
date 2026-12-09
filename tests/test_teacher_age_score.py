"""#589: the gate's lists are read, the selector names pools and posts, and a completion records its age pass."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tas", ROOT / "scripts/teacher_age_score.py")
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)


def test_the_gate_lists_and_the_selector(tmp_path):
    (tmp_path / "pillory.json").write_text(json.dumps({"name": "pillory-v3", "by_reason": {"age_unscored": [3, 1]}}))
    (tmp_path / "broken.json").write_text("{")
    assert T.listed_posts(tmp_path) == {"pillory-v3": [3, 1]}
    assert T.selector([12379, 792], [3, 1]) == {"pool": ["792", "12379"], "post_ids": [1, 3]}
    assert T.selector([], []) == {}


def test_a_completion_records_its_age_pass(monkeypatch):
    from api.services import age_scores as A
    seen = []

    class Db:
        def begin_nested(self):
            class Ctx:
                async def __aenter__(self_):
                    return None

                async def __aexit__(self_, *a):
                    return False
            return Ctx()

        async def execute(self, stmt, params=None):
            sql = str(stmt)
            seen.append(sql)
            if "SELECT name, tag_id FROM age_tag" in sql:
                return SimpleNamespace(all=lambda: [("shota", 900)])
            if "age_score_floor" in sql:
                return SimpleNamespace(scalar=lambda: 0.02)
            return SimpleNamespace()

    out = asyncio.run(A.record(Db(), 5, [SimpleNamespace(tag="shota", score=0.001, threshold=0.5)], release_id=15, host="h"))
    assert out["below_floor"] == 1
    assert any("INSERT INTO age_score_pass" in s for s in seen)       # under the floor, still a pass
