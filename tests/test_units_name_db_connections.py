"""kura #437 (the lead 12-06): a connection with no application_name cannot be told apart in pg_stat_activity — a slow
statement nobody can own. libpq (psycopg2) reads PGAPPNAME, so every repository unit that runs Python names its
connections after itself."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def own_units() -> list[Path]:
    """This repository's units (git's files): a composed extension's units are named in the extension's own repository
    (named extensions: asked 12-06), and this test widens to the composed tree once their pins carry it."""
    files = subprocess.run(["git", "ls-files", "systemd/user/*.service"], cwd=ROOT, capture_output=True, text=True)
    return [ROOT / f for f in sorted(files.stdout.split())]


def test_every_python_unit_names_its_db_connections():
    missing = []
    for p in own_units():
        s = p.read_text()
        if re.search(r"^ExecStart=.*python", s, re.M) and not re.search(r"^Environment=PGAPPNAME=\S+", s, re.M):
            missing.append(p.name)
    assert not missing, f"units that run Python without Environment=PGAPPNAME=%N: {missing}"
