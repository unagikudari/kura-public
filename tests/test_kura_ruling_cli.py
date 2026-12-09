"""scripts/kura_ruling.py: the lines of a seed file become request bodies (#324). A transcription is the owner's only."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("kura_ruling", Path(__file__).resolve().parents[1] / "scripts" / "kura_ruling.py")
K = importlib.util.module_from_spec(spec)
spec.loader.exec_module(K)


def test_a_transcription_default_applies_to_the_owners_lines_only():
    assert K.body_of({"topic": "lora_use", "decided_by": "owner", "text": "x"}, "lead_transcribed")["via"] == "lead_transcribed"
    assert K.body_of({"topic": "lora_hold", "decided_by": "the-lead", "text": "x"}, "lead_transcribed")["via"] == "agent"
    assert K.body_of({"topic": "lora_hold", "text": "x", "via": "agent"}, "lead_transcribed")["via"] == "agent"
    assert K.body_of({"topic": "x", "text": "y"}, None) == {"topic": "x", "text": "y", "subject_kind": "global"}


def test_an_unknown_field_is_refused_before_anything_is_sent():
    with pytest.raises(ValueError, match="unknown fields"):
        K.body_of({"topic": "x", "text": "y", "by": "owner"}, None)


def test_the_machine_key_cannot_write(tmp_path, monkeypatch):
    monkeypatch.delenv("KURA_AGENT_ENV", raising=False)
    env = tmp_path / "a.env"; env.write_text("KURA_URL=http://127.0.0.1:9\n")
    with pytest.raises(SystemExit, match="user token"):
        K.credentials(str(env))
