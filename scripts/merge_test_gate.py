#!/usr/bin/env python3
# Description: merge_local's test gate (#303): run the suite on a tree, and refuse a merge only for the reds it adds
# Kind: operations
# Effects: runs pytest in the given tree; writes a small JSON of failing test ids
"""#303 (the lead, 12-06: a lane merged with one test red — the test and the merge were chained in one call, nobody
read the result). The merge itself checks: merge_local runs the suite on the merged tree, compares the failing tests
with main's, and refuses when the merge adds a red, naming it. A test already red on main (another lane's) does not
stop an unrelated merge — only new reds do.

    merge_test_gate.py run <tree> <out.json>          run the suite in <tree>, write {"failed": [...], "flaky": [...],
                                                      "passed": n, ...}; every red is run once more alone, and one
                                                      green alone is `flaky`, not `failed`
    merge_test_gate.py compare <main.json> <merged.json> [<tree>]
                                              exit 1 and name the new reds, else exit 0

A red the merged tree has and main does not is run once more, alone, in one process (when <tree> is given): a test
that fails only beside other workers (a shared port or cluster — 12-06: test_fresh_install, the tagger's private-pg
tests) is a flake of the parallel run, not the branch's red, and is reported as such without refusing.

A run that could not collect or crashed (no JUnit report, or pytest's internal/usage error) is itself a red: the gate
never passes a merge whose tests did not run.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PYTHON = os.environ.get("KURA_MERGE_PYTHON") or str(Path.home() / ".local/share/kura-api/venv/bin/python")
# pytest-xdist lives apart from the production venv (only xdist and execnet, never a second pytest): with it the suite
# takes minutes, not the ~16 of one process (12-06, 4,224 tests)
XDIST = Path(os.environ.get("KURA_MERGE_XDIST") or Path.home() / ".local/share/kura-merge-test/site")
WORKERS = os.environ.get("KURA_MERGE_TEST_WORKERS", "12")
# #528 (the lead 12-07): a suite's tree (its HOME, basetemp and test clusters, ~2.5 GB) goes to disk, not /tmp — /tmp is
# tmpfs (RAM) and three such trees left there squeezed the host to 7 GB available. kura-tmp-sweep removes what a killed
# run leaves. The path stays SHORT: test clusters put their Unix socket inside the tree, and a socket path over 107 bytes
# cannot be bound — /var/tmp/kura-<uid>/test/merge/merge-test-gate-* (1.593.8) made test_fresh_install's pg_ctl fail.
# /var/tmp/kura-mtg-XXXXXXXX is shorter than the /tmp/merge-test-gate-XXXXXXXX it replaces.
TMP_BASE = Path(os.environ.get("KURA_MERGE_TMP") or "/var/tmp")
TMP_PREFIX = "kura-mtg-"


def tmpdir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=TMP_PREFIX, dir=TMP_BASE)


def node_id(case) -> str:
    """The pytest node id of a JUnit testcase (xunit1 carries the file): tests/x.py[::Class]::name."""
    classname, name, file = case.get("classname", ""), case.get("name", ""), case.get("file")
    if not file:                                    # a collection error: the classname is the module
        return f"{classname.replace('.', '/')}.py" if classname else f"<{name}>"
    module = file[:-3].replace("/", ".") if file.endswith(".py") else file
    inner = classname[len(module) + 1:].replace(".", "::") if classname.startswith(module + ".") else ""
    return "::".join(filter(None, [file, inner, name]))


def failing(junit: Path) -> tuple[list[str], int]:
    """(node ids of failed or errored tests, passed count) from a JUnit XML report."""
    root = ET.parse(junit).getroot()
    failed, passed = set(), 0
    for case in root.iter("testcase"):
        name = node_id(case)
        if case.find("failure") is not None or case.find("error") is not None:
            failed.add(name)
        elif case.find("skipped") is None:
            passed += 1
    return sorted(failed), passed


WHY_KEEP, WHY_CHARS = 30, 800


def reasons(junit: Path, ids: list[str]) -> dict[str, str]:
    """{node id: what the test said} for these red ids — the failure's message and the end of its text, so a red only
    beside other workers names what it saw (#382: the report was thrown away with the temp folder)."""
    want, out = set(ids[:WHY_KEEP]), {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        name = node_id(case)
        if name not in want:
            continue
        el = case.find("failure") if case.find("failure") is not None else case.find("error")
        if el is None:
            continue
        msg = (el.get("message") or "").strip()
        tail = "\n".join((el.text or "").strip().splitlines()[-6:])
        out[name] = (msg + ("\n" + tail if tail and tail not in msg else ""))[:WHY_CHARS]
    return out


def test_env(tmp: str) -> dict:
    """The suite's environment: its own HOME and XDG places in the gate's temp folder (the lead 12-06: a test wrote the
    tagger's production gt-sync-status.json). tests/conftest.py does the same and refuses writes to the real state;
    this covers what runs before it and the subprocesses of a run. The real home stays readable as KURA_TEST_REAL_HOME."""
    env, home = dict(os.environ), Path(tmp) / "home"
    env.setdefault("KURA_TEST_REAL_HOME", str(Path.home()))
    env.setdefault("KURA_TEST_REAL_RUNTIME", os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    env["HOME"] = str(home)
    for var, sub in (("XDG_STATE_HOME", ".local/state"), ("XDG_CONFIG_HOME", ".config"), ("XDG_CACHE_HOME", ".cache"),
                     ("XDG_DATA_HOME", ".local/share"), ("XDG_RUNTIME_DIR", "run")):
        (home / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
        env[var] = str(home / sub)
    if (Path(env["KURA_TEST_REAL_HOME"]) / ".gitconfig").exists():
        env.setdefault("GIT_CONFIG_GLOBAL", str(Path(env["KURA_TEST_REAL_HOME"]) / ".gitconfig"))
    return env


def run(tree: Path, out: Path) -> int:
    started = time.time()
    with tmpdir() as tmp:
        junit = Path(tmp) / "junit.xml"
        env, parallel = test_env(tmp), []
        if (XDIST / "xdist").is_dir() and WORKERS not in ("", "0", "1"):
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(XDIST), env.get("PYTHONPATH")]))
            # one file stays on one worker (12-06): a module's tests share its fixtures — rows an earlier test wrote, a
            # module-scoped cluster — and spread over workers a test can miss them, a red that is nobody's
            parallel = ["-n", WORKERS, "--dist", "loadfile"]
        done = subprocess.run(["nice", "-n", "10", PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", *parallel,
                               "-o", "junit_family=xunit1", f"--junitxml={junit}", f"--basetemp={tmp}/t"], cwd=tree, capture_output=True, text=True,
                              env=env)
        if not junit.exists() or done.returncode not in (0, 1):
            # 2 interrupted, 3 internal error, 4 usage error, 5 no tests: the suite did not run
            tail = (done.stdout + done.stderr).strip().splitlines()[-5:]
            result = {"failed": [f"<the suite did not run: pytest exit {done.returncode}>"], "passed": 0,
                      "tail": tail}
        else:
            failed, passed = failing(junit)
            still = alone(tree, failed) if failed else []
            # a red only beside other workers is kept apart, so main's result names only real reds (#308)
            result = {"failed": still, "flaky": [i for i in failed if i not in still], "passed": passed}
            if failed:
                result["why"] = reasons(junit, failed)
    result["seconds"] = round(time.time() - started, 1)
    out.write_text(json.dumps(result, indent=1))
    return 0


def alone(tree: Path, ids: list[str]) -> list[str]:
    """Of these ids, those still red when their whole files run by themselves in one process.

    The file, not the id: a test may lean on what an earlier test of its module set up (12-06: the tagger's
    private-pg tests are red as two ids and green in their module). Beside other workers it can land without that
    setup — the parallel run's flake — and run as a bare id it is red for the same reason, which is not the branch's."""
    files = sorted({i.split("::", 1)[0] for i in ids if i.split("::", 1)[0].endswith(".py")})
    runnable = [i for i in ids if i.split("::", 1)[0] in files]
    if not runnable:
        return ids
    with tmpdir() as tmp:
        junit = Path(tmp) / "junit.xml"
        subprocess.run(["nice", "-n", "10", PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o",
                        "junit_family=xunit1", f"--junitxml={junit}", f"--basetemp={tmp}/t", *files],
                       cwd=tree, capture_output=True, text=True, env=test_env(tmp))
        if not junit.exists():
            return ids
        red, passed = failing(junit)
    ran = {i for i in runnable if i in set(red) or i.split("::", 1)[0] in files}
    gone = ran - set(red)
    return [i for i in ids if i not in gone]


def compare(main: Path, merged: Path, tree: Path | None = None) -> int:
    before, after = json.loads(main.read_text()), json.loads(merged.read_text())
    new = sorted(set(after["failed"]) - set(before["failed"]))
    flaky: list[str] = []
    if new and tree is not None:
        still = alone(tree, new)
        flaky, new = [i for i in new if i not in still], still
        for t in flaky:
            print(f"merge-local: {t} was red beside other workers but green alone — not counted (a parallel-run flake)")
            if after.get("why", {}).get(t):
                print("    " + after["why"][t].replace("\n", "\n    "))
    fixed = sorted(set(before["failed"]) - set(after["failed"]))
    if new:
        print(f"merge-local: the merge adds {len(new)} red test(s) that main does not have (#303):", file=sys.stderr)
        for t in new:
            print(f"  {t}", file=sys.stderr)
            if after.get("why", {}).get(t):
                print("    " + after["why"][t].replace("\n", "\n    "), file=sys.stderr)
        for line in after.get("tail", []):
            print(f"    {line}", file=sys.stderr)
        print("  Fix them on the branch (main's own reds do not count against it).", file=sys.stderr)
        return 1
    print(f"merge-local: tests {after['passed']} passed; red on main and still red: "
          f"{len(set(after['failed']) & set(before['failed']))}"
          + (f"; this merge fixes {len(fixed)}" if fixed else "") + f" ({after.get('seconds')}s)")
    return 0


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["-h"]
    if cmd == "run" and len(rest) == 2:
        sys.exit(run(Path(rest[0]), Path(rest[1])))
    if cmd == "compare" and len(rest) in (2, 3):
        sys.exit(compare(*(Path(r) for r in rest)))
    print(__doc__, file=sys.stderr)
    sys.exit(2)
