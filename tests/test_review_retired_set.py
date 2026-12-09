"""A historical recheck set the refill retired is reported as retired when the review screen reads it (owner 2026-12-03:
「画像判定時、読み込みがつまり、再読込しないと作業ができなくなる」 — set e7b1f852 was retired while open; every answer
was refused human_review_queue_retired and a reload offered the same image again)."""
import asyncio

from api.services import human_review as s


class DB:
    def __init__(self, retired, table=True):
        self.retired, self.table = retired, table

    async def execute(self, sql, params=None):
        sql = str(sql)
        table, retired = self.table, self.retired

        class R:
            def scalar_one(self):
                return table

            def scalars(self):
                return list(retired)
        return R()


def q(purpose, ref="a" * 64):
    return dict(purpose=purpose, queue_sha256=ref)


def test_only_a_retired_historical_recheck_is_reported():
    run = asyncio.run
    assert run(s.queue_retired(DB({"a" * 64}), q("historical_label_recheck"))) is True
    assert run(s.queue_retired(DB({"b" * 64}), q("historical_label_recheck"))) is False
    # submit refuses retirement only for historical rechecks, so only those are reported
    assert run(s.queue_retired(DB({"a" * 64}), q("training_support"))) is False
    # a database without the retirement table (older schema) retires nothing
    assert run(s.queue_retired(DB({"a" * 64}, table=False), q("historical_label_recheck"))) is False
