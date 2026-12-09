"""kuralead 2026-11-30: food was re-measured on every new label and held each time as whole_group_split_unavailable.
Until one of the unjudged image groups gets a human answer, the reconciler does not measure it again."""
import asyncio
from types import SimpleNamespace

from api.tagger_core import learning_artifacts as A
from tagger import reconciler as R


class DB:
    def __init__(self, labelled):
        self.labelled, self.asked = labelled, None

    async def execute(self, sql, params):
        self.asked = params["ids"]
        return SimpleNamespace(first=lambda: (1,) if set(params["ids"]) & self.labelled else None)


def run(tmp_path, monkeypatch, labelled, reason="hold: whole_group_split_unavailable", tag="food"):
    monkeypatch.setattr(A, "job_root", lambda t, e: tmp_path / f"{t}-{e}")
    (tmp_path / "food-9013").mkdir(exist_ok=True)
    path = tmp_path / "food-9013" / "review-groups.json"
    if not path.exists():
        A.write_once(path, {"schema": "tagger-review-groups/1", "event": 9013, "tag": "food",
                            "snapshot_sha256": "a" * 64, "groups": [[1, 2], [3]]})
    db = DB(labelled)
    latest = {"rejected_reason": reason, "lifecycle_event_id": 9013}
    return asyncio.run(R.awaiting_group_answers(db, tag, latest)), db


def test_held_until_a_group_gets_an_answer(tmp_path, monkeypatch):
    waiting, db = run(tmp_path, monkeypatch, labelled=set())
    assert waiting and sorted(db.asked) == [1, 2, 3]
    assert run(tmp_path, monkeypatch, labelled={3})[0] is False


def test_other_holds_and_unreadable_groups_measure_as_before(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, labelled=set(), reason="serving_quality_failed:precision")[0] is False
    assert asyncio.run(R.awaiting_group_answers(DB(set()), "food", None)) is False
    monkeypatch.setattr(A, "job_root", lambda t, e: tmp_path / "missing")
    assert asyncio.run(R.awaiting_group_answers(
        DB(set()), "food", {"rejected_reason": "whole_group_split_unavailable", "lifecycle_event_id": 1})) is False


def test_a_rejected_tag_without_a_deployable_head_waits_for_new_labels():
    """kuralead 2026-11-30: double_anal was measured six times in an hour on the same labels (139/322)."""
    import inspect
    src = inspect.getsource(R)
    branch = src[src.index('"no_growth_since_rejection"') - 900:src.index('"no_growth_since_rejection"')]
    assert 'not (pos_grew or neg_grew or corrected) and not deployable' in branch
    assert 'latest["status"] == "rejected"' in branch
    assert 'not rejected_by_retired_gate(latest["metrics"])' in branch   # 12-06: a retired gate's verdict changes
