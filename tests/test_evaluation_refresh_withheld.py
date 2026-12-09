"""2026-12-03: learning failed every tick from 12-02 18:23 — the evaluation refresh asked for the review set of
candidates the production pre-estimate had rejected (golden_shower, food, pig), and that set is never registered
(1.427.0). They are skipped as withheld, not reported unavailable."""
import asyncio

from api.tagger_core import canonical_evaluation


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class _Db:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, *a, **k):
        return _Rows(self.rows)


def test_a_pre_estimate_rejection_is_withheld_not_unavailable(monkeypatch):
    async def config(db):
        return {key: 1 for key in canonical_evaluation.POLICY_KEYS}
    monkeypatch.setattr("api.tagger_core.config.load_config", config)
    rows = [{"id": 2022, "tag": "golden_shower", "lifecycle_event_id": 1, "artifact_sha256": "a" * 64,
             "metrics": {"production_review": {}}, "status": "rejected",
             "rejected_reason": "production_precision_estimate_below_floor"}]
    out = asyncio.run(canonical_evaluation.refresh_registered_evaluations(_Db(rows)))
    assert out == {"evaluated": 0, "unavailable": [], "withheld": [2022]}
    # a pending candidate with a broken record is still reported
    rows[0].update(status="pending", rejected_reason=None)
    out = asyncio.run(canonical_evaluation.refresh_registered_evaluations(_Db(rows), root="/nonexistent"))
    assert out["withheld"] == [] and [u["registration_id"] for u in out["unavailable"]] == [2022]
