"""#283 (the lead 12-07): the reconciler's GT counts come from tagger_gt_tag_state; the label identity is remembered with
the label_hash it was computed under and read again only when that hash moved — the meaning stays the rows' identity.
A swap that keeps the counts (one positive becomes negative, one negative positive) must still read as changed."""
from __future__ import annotations

import asyncio

from tagger import reconciler as R
from tagger.label_identity import label_identity, labels_changed


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def scalar(self):
        return True


class _Db:
    def __init__(self, kept):
        self.kept = kept

    async def execute(self, stmt, params=None):
        if "to_regclass" in str(stmt):
            return _Rows([])
        return _Rows([(t, *self.kept[t]) for t in params["tags"] if t in self.kept])


def _pass(monkeypatch, kept, rows, reads):
    R._GT_ROWS.clear(); R._GT_WANTED.clear(); R._GT_KEPT.clear()

    async def many(db, tags):
        reads.append(sorted(tags))
        return {t: rows[t] for t in tags}

    monkeypatch.setattr(R, "read_label_rows_many", many)

    async def go():
        db = _Db(kept)
        await R._prefetch_gt(db, list(kept))
        return await R._gt_state(db, "anal")

    return asyncio.run(go())


def test_a_swap_with_the_same_counts_reads_as_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    R._GT_IDENTITY.clear()
    before = [(1, "positive", "human_correction"), (2, "negative", "human_correction")]
    after = [(1, "negative", "human_correction"), (2, "positive", "human_correction")]
    reads = []
    p1, n1, sha1 = _pass(monkeypatch, {"anal": (1, 1, 111)}, {"anal": before}, reads)
    assert (p1, n1, sha1) == (1, 1, label_identity(before))
    p2, n2, sha2 = _pass(monkeypatch, {"anal": (1, 1, 222)}, {"anal": after}, reads)   # same counts, new hash
    assert (p2, n2) == (1, 1) and sha2 == label_identity(after)
    assert labels_changed(sha1, sha2)
    assert reads == [["anal"], ["anal"]]


def test_an_unmoved_hash_reads_no_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    R._GT_IDENTITY.clear()
    rows = [(1, "positive", "human_correction")]
    reads = []
    _, _, sha1 = _pass(monkeypatch, {"anal": (1, 0, 7)}, {"anal": rows}, reads)
    R._GT_IDENTITY.clear()                      # a new process: the identity comes back from the file
    _, _, sha2 = _pass(monkeypatch, {"anal": (1, 0, 7)}, {"anal": rows}, reads)
    assert sha1 == sha2 == label_identity(rows) and reads == [["anal"]]
