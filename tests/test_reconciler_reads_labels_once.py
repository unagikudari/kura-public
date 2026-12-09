"""#431 (12-06): the reconciler read each candidate tag's labels in its own statement every pass (53,441 calls a day,
the database's largest total). A pass now reads every tag it looks at in one statement."""
from __future__ import annotations

import asyncio

from tagger import reconciler as r


def test_a_pass_reads_the_labels_of_every_noted_tag_once(monkeypatch):
    calls = []

    async def many(db, tags):
        calls.append(sorted(tags))
        return {t: [(1, "positive", "human_correction"), (2, "negative", "human_correction")] for t in tags}

    async def single(db, tag):
        raise AssertionError("a noted tag is never read alone")

    monkeypatch.setattr(r, "read_label_rows_many", many)
    monkeypatch.setattr(r, "read_label_rows", single)
    r._GT_ROWS.clear()
    r._GT_WANTED.clear()

    async def go():
        await r._prefetch_gt(None, ["a", "b", "c"])
        return [await r._gt_state(None, t) for t in ("a", "b", "c")]

    states = asyncio.run(go())
    assert calls == [["a", "b", "c"]]
    assert all(s[:2] == (1, 1) and len(s[2]) == 64 for s in states)
    r._GT_ROWS.clear()
    r._GT_WANTED.clear()
