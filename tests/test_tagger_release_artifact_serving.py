"""GET /api/tagger/release/{id}/data: artifact store first, DB bytea fallback.

Cutover condition (kuralead decision 2026-12-09): the model part is served
from the node's artifact store when the blob verifies against the release's
model_sha256; a missing or drifted blob falls back to the DB bytea (the
fallback is never cut). tags stays DB-served.
"""
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

import api.tagger_core.artifact_store as artifact_store
from api.routers.tagger import get_release_data
from api.tagger_core.artifact_store import ArtifactStore, sha256_bytes


class FakeResult:
    def __init__(self, values):
        self.values = list(values)

    def scalar_one_or_none(self):
        return self.values.pop(0) if self.values else None


class FakeDB:
    def __init__(self, values):
        self.result = FakeResult(values)

    async def execute(self, stmt):
        return self.result


DB_BYTES = b'db-model-bytes'
STORE_BYTES = b'store-model-bytes'
SHA = sha256_bytes(STORE_BYTES)


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / 'artifacts'
    root.mkdir()
    monkeypatch.setattr(artifact_store, 'ARTIFACTS_DIR', root)
    return ArtifactStore(root)


def test_store_hit_serves_store_bytes(store):
    store.put_bytes(STORE_BYTES, SHA)
    resp = asyncio.run(get_release_data(15, 'model', FakeDB([SHA, DB_BYTES])))
    assert Path(resp.path).read_bytes() == STORE_BYTES


def test_store_miss_falls_back_to_db_bytes(store):
    resp = asyncio.run(get_release_data(15, 'model', FakeDB([SHA, DB_BYTES])))
    assert resp.body == DB_BYTES


def test_corrupt_store_blob_falls_back_to_db_bytes(store):
    (store.root / SHA).write_bytes(b'drifted-bytes')
    resp = asyncio.run(get_release_data(15, 'model', FakeDB([SHA, DB_BYTES])))
    assert resp.body == DB_BYTES


def test_missing_release_is_404(store):
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(get_release_data(999, 'model', FakeDB([None])))
    assert excinfo.value.status_code == 404


def test_tags_part_stays_db_served(store):
    store.put_bytes(STORE_BYTES, SHA)
    resp = asyncio.run(get_release_data(15, 'tags', FakeDB([b'tag,csv'])))
    assert resp.body == b'tag,csv'
