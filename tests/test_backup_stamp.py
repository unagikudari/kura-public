"""kura #460: a hand-run backup keeps its last success apart from its running status."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup_stamp as b  # noqa: E402


def test_a_success_is_recorded_with_its_time_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    p = b.record("claim-storage", "claims backed up")
    d = json.loads(p.read_text())
    assert p == tmp_path / "kura/backup-last-success/claim-storage.json"
    assert d["name"] == "claim-storage" and d["detail"] == "claims backed up"
    assert datetime.fromisoformat(d["at"]).tzinfo is not None
    assert not list(p.parent.glob("*.tmp"))


def test_only_the_known_backups_are_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        b.record("../../etc/passwd")


def test_both_hand_run_backups_record_their_success():
    root = Path(__file__).resolve().parents[1]
    for script, name in (("library_recovery_backup.py", "library-recovery"), ("claim_storage_backup.py", "claim-storage")):
        assert f"record('{name}'" in (root / "scripts" / script).read_text(), script
