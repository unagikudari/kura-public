"""A refill must not use up review capacity with /1 training-support predecessors (2026-11-29)."""
import asyncio
import json

from api.tagger_core import review_refill


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class FakeDb:
    def __init__(self, actor):
        self.actor = actor
        self.retired = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        if "FROM \"user\"" in sql:
            return FakeResult(self.actor)
        if "tagger_review_set_retirement" in sql:
            self.retired.append((params["ref"], params["actor"]))
        return FakeResult(None)


def raw(doc):
    return json.dumps(doc).encode()


INCOMING = {
    "a" * 64 + ".json": raw({"schema": "human-review-set/1", "purpose": "training_support"}),
    "b" * 64 + ".json": raw({"schema": "human-review-set/2", "purpose": "training_support"}),
    "c" * 64 + ".json": raw({"schema": "human-review-set/2", "purpose": "historical_label_recheck"}),
}


def test_only_the_support_predecessor_is_retired_by_kuralead():
    db = FakeDb(actor=4)
    assert asyncio.run(review_refill.retire_support_predecessors(db, INCOMING)) == 1
    assert db.retired == [("a" * 64, 4)]


def test_without_the_kuralead_account_nothing_is_retired():
    db = FakeDb(actor=None)
    assert asyncio.run(review_refill.retire_support_predecessors(db, INCOMING)) == 0
    assert db.retired == []


def test_overassigned_tags_come_first():
    assert "'overassigned' AS source" in review_refill.CANDIDATES and "machine_absent" in review_refill.OVERASSIGNED
    assert review_refill.TARGET_TAGS == 10


def test_a_set_with_nothing_left_to_answer_is_retired(monkeypatch):
    class Rows:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

        def scalar_one(self):
            return self.value

        def scalars(self):
            return self

        def all(self):
            return self.value

    class Db:
        retired = []

        async def execute(self, statement, params=None):
            sql = str(statement)
            if 'FROM "user"' in sql:
                return Rows(4)
            if "unnest" in sql:
                return Rows(0 if params["ref"] == "dead" else 3)
            if "INSERT INTO tagger_review_set_retirement" in sql:
                self.retired.append(params["ref"])
                return Rows(None)
            return Rows(["dead", "alive"])

    async def load(db):
        return [{"queue_sha256": "dead"}, {"queue_sha256": "alive"}, {"queue_sha256": "answered"}]

    async def reviewable(db, queue):
        return [1, 2, 3]

    monkeypatch.setattr(review_refill, "load", load)
    monkeypatch.setattr(review_refill, "reviewable_post_ids", reviewable)
    db = Db()
    assert asyncio.run(review_refill.retire_unreviewable(db)) == 1
    assert db.retired == ["dead"]


def test_paused_tags_file(tmp_path):
    path = tmp_path / "paused.json"
    assert review_refill.paused_tags(path) == set()
    path.write_text(json.dumps(["simple_background", 1, "huge_dildo"]))
    assert review_refill.paused_tags(path) == {"simple_background", "huge_dildo"}
    path.write_text("{")
    assert review_refill.paused_tags(path) == set()
