"""#273: the status reader reads a backup's small summary when the manifest outgrew its 64 MB read (850 MB on 11-28: it
showed the 10-22 backup for six weeks), and the scheduler keeps a failure's message, masked."""
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_s = importlib.util.spec_from_file_location("backup_status", REPO / "web/scripts/library-backup-status.py")
status = importlib.util.module_from_spec(_s); _s.loader.exec_module(status)


def _backup(root: Path, *, summary: bool, huge: bool) -> Path:
    folder = root / "20261128T162723"; folder.mkdir(parents=True)
    manifest = {"format": "kura-library-recovery-v1", "started_at": "2026-11-28T16:27:24+00:00", "archive_bytes": 10,
                "media": [{"p": i} for i in range(3)], "tables": [1, 2], "constraints": [1], "database_sha256": "a" * 64}
    (folder / "manifest.json").write_text("x" if huge else json.dumps(manifest))   # huge: unreadable stands in for too big
    if summary:
        (folder / "manifest.summary.json").write_text(json.dumps(status.summarize(manifest)))
    (folder / "restore-proof.json").write_text(json.dumps({
        "format": "kura-library-restore-proof-v1", "database_restore_verified": True, "reopened_after_clean_shutdown": True,
        "database_sha256": "a" * 64, "media_files_verified": 3, "tables_verified": 2, "constraints_verified": 1}))
    return folder


def test_a_backup_with_a_summary_is_verified_without_reading_the_manifest(tmp_path):
    _backup(tmp_path, summary=True, huge=True)
    got = status.probe(tmp_path)
    assert got["state"] == "verified" and got["backup"]["media_files"] == 3


def test_a_small_backup_without_a_summary_still_reads_its_manifest(tmp_path):
    _backup(tmp_path, summary=False, huge=False)
    assert status.probe(tmp_path)["state"] == "verified"


def test_a_summary_that_disagrees_with_the_proof_is_not_verified(tmp_path):
    folder = _backup(tmp_path, summary=True, huge=True)
    s = json.loads((folder / "manifest.summary.json").read_text()); s["media_files"] = 4
    (folder / "manifest.summary.json").write_text(json.dumps(s))
    assert status.probe(tmp_path)["state"] == "unverified"


def test_the_backup_writes_the_same_summary_the_reader_computes():
    from scripts.library_recovery_backup import manifest_summary
    m = {"started_at": "t", "archive_bytes": 1, "media": [1, 2], "tables": [1], "constraints": [], "database_sha256": "b"}
    assert manifest_summary(m) == status.summarize(m)


def test_the_scheduler_keeps_the_failure_message_masked(tmp_path, capsys):
    from scripts import library_recovery_schedule as schedule

    def failed(*_):
        raise ValueError("pg_dump: no SELECT on sequence s; postgresql://kura:PRIVATE@host/db token=PRIVATE2")
    with pytest.raises(RuntimeError):
        schedule.run("fixture", Path("/data/kura-recovery"), tmp_path / "state", backup=failed, publish=lambda *a: None)
    out = capsys.readouterr().out + (tmp_path / "state/job.json").read_text()
    assert "no SELECT on sequence s" in out and "PRIVATE" not in out
