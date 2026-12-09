"""A patch written before bundles existed is a bare feat1024 head (safetensors {w, b}). The comparison with the
current model must bundle it with the job's backbone instead of unpickling it (2026-11-28: every anilingus run
stopped with UnpicklingError)."""
import json
import pytest

torch = pytest.importorskip("torch")
from safetensors.torch import save
from tagger import dedicated_qualification as q
from tagger import feature_contract


def test_bare_head_is_bundled_with_the_job_backbone(tmp_path, monkeypatch):
    head = tmp_path / "baseline.pt"
    head.write_bytes(save({"w": torch.ones(1024), "b": torch.zeros(1)}, metadata={"space": "feat1024"}))
    evidence = {"schema": "dedicated-backbone/2", "identity": {"x": 1}, "backbone_path": "/nowhere"}
    seen = {}
    monkeypatch.setattr(q.p, "read_verified", lambda path, schema: (seen.setdefault("schema", schema), evidence)[1])
    monkeypatch.setattr(feature_contract, "attach_head",
                        lambda w, b, ev: (seen.update(w=tuple(w.shape), b=tuple(b.shape), ev=ev), ("model", {}))[1])
    assert q.load_incumbent(head, tmp_path / "backbone-v2.json") == "model"
    assert seen == {"schema": "dedicated-backbone/2", "w": (1024,), "b": (1,), "ev": evidence}


def test_an_unknown_head_is_refused(tmp_path):
    head = tmp_path / "baseline.pt"
    head.write_bytes(save({"w": torch.ones(8)}, metadata={"space": "other"}))
    with pytest.raises(q.p.ProtocolError):
        q.load_incumbent(head, tmp_path / "backbone-v2.json")
