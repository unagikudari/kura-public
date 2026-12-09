"""#295 2f: reconciler_disposition.json is an export of tagger_candidate_state's decisions, not a record."""
from __future__ import annotations

import json

from tagger import reconciler as r


def test_the_export_says_it_is_one_and_carries_the_tick_s_decisions(tmp_path):
    path = tmp_path / "reconciler_disposition.json"
    r.export_disposition({"anal": {"disposition": "dispatch"}}, path)
    doc = json.loads(path.read_text())
    assert doc["schema"] == "kura-reconciler-disposition-export/1" and "not read by Kura" in doc["note"]
    assert doc["tags"] == {"anal": {"disposition": "dispatch"}}
    assert not list(tmp_path.glob(".reconciler_disposition-*"))          # written atomically, nothing left over
