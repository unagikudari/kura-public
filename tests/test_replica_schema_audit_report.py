"""replica_schema_audit_report.sh puts an anomaly on the journal in one line (the broker is retired)."""
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/replica_schema_audit_report.sh"


def run(tmp_path, rc, output="column x differs\nsecond line"):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/replica_schema_audit.sh").write_text(f"printf '{output}'\nexit {rc}\n")
    return subprocess.run(["bash", str(SCRIPT), "trainer"], env={"KURA_REPO": str(repo), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True)


@pytest.mark.parametrize("rc,key,urgency", [(1, "drift-trainer", 1), (2, "audit-unavailable-trainer", 2),
                                            (5, "audit-unexpected-trainer", 2)])
def test_an_anomaly_is_one_journal_line(tmp_path, rc, key, urgency):
    out = run(tmp_path, rc)
    assert out.returncode == rc
    lines = [l for l in out.stderr.splitlines() if l.startswith("[replica-schema]")]
    assert len(lines) == 1 and f"replica-schema/{key} urgency={urgency}:" in lines[0]
    assert "column x differs second line" in lines[0]


def test_no_difference_is_quiet(tmp_path):
    out = run(tmp_path, 0, "")
    assert out.returncode == 0 and "[replica-schema]" not in out.stderr


def test_the_audit_collates_in_byte_order():
    """comm needs input sorted the way it compares; the unit runs under the user's locale."""
    audit = (SCRIPT.parent / "replica_schema_audit.sh").read_text()
    assert audit.index("export LC_ALL=C") < audit.index("comm -")
