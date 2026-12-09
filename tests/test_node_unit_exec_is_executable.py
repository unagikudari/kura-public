"""A unit declared in tagger/deploy/nodes.json runs its `exec` directly: the file must be in git and executable
(kura-task-watch 12-05 21:00 failed with 203/EXEC — scripts/task_watch.py was committed 100644)."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_declared_exec_is_an_executable_file_in_git():
    doc = json.loads((ROOT / "tagger/deploy/nodes.json").read_text())
    nodes = doc.get("nodes", doc)
    bad = []
    for node, spec in nodes.items():
        if not isinstance(spec, dict):
            continue
        for unit, u in (spec.get("units") or {}).items():
            exe = u.get("exec")
            if not exe:
                continue
            out = subprocess.run(["git", "ls-files", "-s", exe], cwd=ROOT, capture_output=True, text=True).stdout.split()
            if not out or out[0] != "100755":
                bad.append(f"{node}/{unit}: {exe} {out[0] if out else 'not in git'}")
    assert not bad, bad
