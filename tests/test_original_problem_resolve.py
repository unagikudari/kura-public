"""0274: a restored original is resolved only by a checksum match on every name; corrupt/encrypted are refused."""
from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from api.errors import KuraError
from api.routers import original_problems as r


class _Result:
    def __init__(self, row):
        self.row = row

    def first(self):
        return self.row


class _DB:
    def __init__(self, row):
        self.row, self.updates, self.committed = row, [], False

    async def execute(self, stmt, params=None):
        if str(stmt).lstrip().startswith("UPDATE"):
            self.updates.append(params)
            return _Result(None)
        return _Result(self.row)

    async def commit(self):
        self.committed = True


def _call(monkeypatch, tmp_path, kind, contents, checksum):
    paths = []
    for i, data in enumerate(contents):
        p = tmp_path / f"n{i}.jpg"
        p.write_bytes(data)
        paths.append(p)
    monkeypatch.setattr(r.files, "names", lambda kind_, post_id, mime: paths)
    db = _DB((kind, None, checksum, "image/jpeg"))
    out = asyncio.run(r.resolve(7, r.Resolve(by="ops"), db=db, user=SimpleNamespace(name="svc")))
    return out, db


def test_every_name_matching_resolves(monkeypatch, tmp_path):
    good = b"original"
    out, db = _call(monkeypatch, tmp_path, "bytes_mismatch", [good, good], hashlib.sha1(good).hexdigest())
    assert out == {"post_id": 7, "resolved": True, "names_checked": 2}
    assert db.updates == [{"p": 7, "by": "ops (user svc)"}] and db.committed


def test_one_wrong_name_refuses(monkeypatch, tmp_path):
    good = b"original"
    with pytest.raises(KuraError) as e:
        _call(monkeypatch, tmp_path, "bytes_mismatch", [good, b"other"], hashlib.sha1(good).hexdigest())
    assert e.value.status == 409 and e.value.error == "original_problem_still_broken"


@pytest.mark.parametrize("kind", ["corrupt", "encrypted"])
def test_unprovable_kinds_are_refused(monkeypatch, tmp_path, kind):
    data = b"x"
    with pytest.raises(KuraError) as e:
        _call(monkeypatch, tmp_path, kind, [data], hashlib.sha1(data).hexdigest())
    assert e.value.error == "original_problem_not_provable"
