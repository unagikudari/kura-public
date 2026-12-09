"""Nothing live imports what scripts/archive/ holds (kura-ops #181, 12-05): broker_constants.py, cli_subprocess_state.py,
worker_reliability_reporter.py and legacy/host_identity.py were archived as unused, but the composed extension's worker scripts
(not in git ls-files) and a legacy script import them; the torch gate
caught it at collection. This walks the checkout as composed, not only git's files."""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "scripts/archive"
SKIP = {".git", ".claude", "node_modules", "__pycache__", "archive", "build", ".venv"}


def test_no_live_python_imports_an_archived_module():
    names = {p.stem for p in ARCHIVE.rglob("*.py")}
    pat = re.compile(r"^\s*(?:from\s+(?:scripts\.(?:legacy\.)?)?(\w+)\s+import|import\s+(?:scripts\.(?:legacy\.)?)?(\w+))", re.M)
    hits = []
    # only the top-level directories git tracks: composed files land inside them, data (~/kura/data-images) does not
    import subprocess
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout.splitlines()
    tops = sorted({n.split("/", 1)[0] for n in tracked if "/" in n} - SKIP)
    for d, dirs, files in (w for top in tops for w in os.walk(ROOT / top, followlinks=True)):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            if not f.endswith(".py"):
                continue
            p = Path(d) / f
            for m in pat.finditer(p.read_text(encoding="utf-8", errors="ignore")):
                mod = m.group(1) or m.group(2)
                if mod in names:
                    hits.append(f"{p.relative_to(ROOT)} imports {mod}")
    assert not hits, hits
