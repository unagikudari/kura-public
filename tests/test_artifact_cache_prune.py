"""Worker artifact cache pruning (kuralead 2026-12-05): unreferenced cached heads go, never on the canonical node."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tagger import nodec_autotag_worker as w

REPO = Path(__file__).resolve().parents[1]
KEEP, OLD, NEW = "a" * 64, "b" * 64, "c" * 64
NOW = time.time()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    d = tmp_path / "artifacts"
    d.mkdir()
    monkeypatch.setenv("KURA_ARTIFACT_DIR", str(d))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, age_days in ((KEEP, 30), (OLD, 30), (NEW, 1), (".partial-" + OLD, 30), ("notes.txt", 30)):
        (d / name).write_bytes(b"x" * 10)
        t = NOW - age_days * 86400
        os.utime(d / name, (t, t))
    return d


def test_unreferenced_old_artifacts_go_and_are_recorded(cache, monkeypatch, tmp_path):
    monkeypatch.setenv("KURA_ARTIFACT_CACHE_PRUNE_DAYS", "7")
    removed = w.prune_artifact_cache([{"tag": "t", "content_sha256": KEEP}], now=NOW)
    assert sorted(removed) == sorted([OLD, ".partial-" + OLD])
    assert (cache / KEEP).exists() and (cache / NEW).exists() and (cache / "notes.txt").exists()
    rows = (tmp_path / ".local/state/kura-tagger/artifact-cache-pruned.tsv").read_text().splitlines()
    assert {r.split("\t")[1] for r in rows} == set(removed)


def test_nothing_goes_without_the_opt_in_or_without_policies(cache, monkeypatch):
    monkeypatch.delenv("KURA_ARTIFACT_CACHE_PRUNE_DAYS", raising=False)
    assert w.prune_artifact_cache([{"content_sha256": KEEP}], now=NOW) == []
    monkeypatch.setenv("KURA_ARTIFACT_CACHE_PRUNE_DAYS", "7")
    assert w.prune_artifact_cache([], now=NOW) == []
    assert (cache / OLD).exists()


def test_the_canonical_node_never_prunes_its_artifact_store():
    """primary's ~/.cache/kura-tagger/artifacts is Kura's artifact store (api/tagger_core/artifact_store.py)."""
    decl = json.loads((REPO / "tagger/deploy/nodes.json").read_text())
    canonical = decl["canonical"]["host"]
    text = json.dumps(decl["nodes"][canonical])
    assert "KURA_ARTIFACT_CACHE_PRUNE_DAYS" not in text
