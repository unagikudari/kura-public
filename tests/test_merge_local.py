"""scripts/merge_local.sh — the shared merge tool (kuralead 2026-12-05, #109). Runs against a throwaway origin."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_local.sh"


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check).stdout.strip()


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo = tmp_path / "kura"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    git(repo, "checkout", "-q", "-b", "main")
    (repo / "VERSION").write_text("1.2.3\n")
    (repo / "CHANGELOG.md").write_text("## 1.2.3 — 2026-12-01\nchore: start\n")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "push", "-q", "origin", "main")
    env = dict(os.environ, KURA_MERGE_REPO=str(repo), KURA_MERGE_WORKTREE=str(tmp_path / "wt" / "merge"),
               KURA_MERGE_CANONICAL=str(origin), KURA_MERGE_DIRECT="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return repo, origin, env


def branch(repo, name, files, message="feat(x): change"):
    git(repo, "checkout", "-q", "-b", name, "origin/main")
    for path, body in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(body)
        git(repo, "add", path)
    git(repo, "commit", "-q", "-m", message)
    git(repo, "checkout", "-q", "main")


def run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=120)


def test_a_clean_branch_is_merged_versioned_tagged_and_pushed(world):
    repo, origin, env = world
    branch(repo, "feat/x", {"b.txt": "b\n", "VERSION": "1.3.0\n"})
    out = run(env, "feat/x", "minor", "x")
    assert out.returncode == 0, out.stderr
    assert git(origin, "show", "main:VERSION") == "1.3.0"
    assert git(origin, "show", "main:CHANGELOG.md").splitlines()[:2][1] == "feat(x): change"
    assert git(origin, "rev-parse", "v1.3.0^{commit}") == git(origin, "rev-parse", "main")
    assert git(repo, "rev-parse", "HEAD") == git(origin, "rev-parse", "main")      # ~/kura fast-forwarded


def test_a_conflict_outside_version_files_stops_without_a_trace(world):
    repo, origin, env = world
    branch(repo, "feat/y", {"a.txt": "branch\n"})
    git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("main\n")
    git(repo, "commit", "-qam", "main moves")
    git(repo, "push", "-q", "origin", "main")
    before = git(origin, "rev-parse", "main")
    out = run(env, "feat/y", "patch", "y")
    assert out.returncode != 0 and "a.txt" in out.stderr
    assert git(origin, "rev-parse", "main") == before
    assert git(origin, "tag", "-l") == "" and git(repo, "tag", "-l") == ""


def test_a_branch_that_only_bumps_the_version_is_refused(world):
    repo, origin, env = world
    branch(repo, "chore/v", {"VERSION": "1.2.4\n"})
    out = run(env, "chore/v", "patch", "v")
    assert out.returncode != 0 and "nothing but VERSION" in out.stderr
    assert git(origin, "show", "main:VERSION") == "1.2.3"


def test_a_composed_extension_file_is_refused(world):
    repo, origin, env = world
    git(repo, "checkout", "-q", "main")
    (repo / ".kura-extensions.json").write_text(json.dumps({"schema": 1, "extensions": [
        {"id": "lora", "files": ["scripts/lora_jobs.py"]}]}))
    (repo / ".gitignore").write_text(".kura-extensions.json\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore state")
    git(repo, "push", "-q", "origin", "main")
    branch(repo, "feat/z", {"scripts/lora_jobs.py": "x\n", "c.txt": "c\n"})
    wt = Path(env["KURA_MERGE_WORKTREE"])
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt), "origin/main"], check=True)
    (wt / ".kura-extensions.json").write_text((repo / ".kura-extensions.json").read_text())
    out = run(env, "feat/z", "patch", "z")
    assert out.returncode != 0 and "scripts/lora_jobs.py" in out.stderr
    assert git(origin, "tag", "-l") == ""


def test_a_refused_push_leaves_no_local_tag(world):
    repo, origin, env = world
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
    hook.chmod(0o755)
    branch(repo, "feat/p", {"d.txt": "d\n"})
    out = run(env, "feat/p", "patch", "p")
    assert out.returncode != 0
    assert git(Path(env["KURA_MERGE_WORKTREE"]), "tag", "-l") == ""
    assert git(origin, "show", "main:VERSION") == "1.2.3"


def test_a_tag_another_lane_took_is_skipped(world):
    repo, origin, env = world
    git(repo, "tag", "v1.2.4", "main")
    git(repo, "push", "-q", "origin", "v1.2.4")
    branch(repo, "fix/q", {"e.txt": "e\n"})
    out = run(env, "fix/q", "patch", "q")
    assert out.returncode == 0, out.stderr
    assert git(origin, "show", "main:VERSION") == "1.2.5"


def test_every_changelog_line_of_the_branch_is_kept(world):
    """kura-cc-web review 2026-12-05: a branch of several commits lost all but its last subject."""
    repo, origin, env = world
    git(repo, "checkout", "-q", "-b", "feat/many", "origin/main")
    for n in (1, 2):
        (repo / f"m{n}.txt").write_text("m\n")
        (repo / "VERSION").write_text(f"1.2.{3 + n}\n")
        cl = (repo / "CHANGELOG.md").read_text()
        (repo / "CHANGELOG.md").write_text(f"## 1.2.{3 + n} — 2026-12-05\nfeat(m): step {n}\n\n" + cl)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", f"feat(m): step {n}")
    git(repo, "checkout", "-q", "main")
    out = run(env, "feat/many", "minor", "many")
    assert out.returncode == 0, out.stderr
    head = git(origin, "show", "main:CHANGELOG.md").split("\n\n")[0].splitlines()
    assert head == ["## 1.3.0 — " + head[0].split(" — ")[1], "feat(m): step 2", "feat(m): step 1"]


def test_without_changelog_lines_every_commit_subject_is_kept(world):
    repo, origin, env = world
    git(repo, "checkout", "-q", "-b", "fix/two", "origin/main")
    for n in (1, 2):
        (repo / f"t{n}.txt").write_text("t\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", f"fix(t): part {n}")
    git(repo, "checkout", "-q", "main")
    assert run(env, "fix/two", "patch", "two").returncode == 0
    assert git(origin, "show", "main:CHANGELOG.md").splitlines()[1:3] == ["fix(t): part 1", "fix(t): part 2"]


def test_the_reload_step_is_named_or_run(world, tmp_path):
    repo, origin, env = world
    (repo / "scripts").mkdir()
    (repo / "scripts" / "kura_api_reload.py").write_text(
        f"open({str(tmp_path / 'reloaded')!r}, 'w').write('yes')\n")
    git(repo, "add", "scripts")
    git(repo, "commit", "-qm", "reload script")
    git(repo, "push", "-q", "origin", "main")
    branch(repo, "feat/r1", {"r1.txt": "r\n"})
    out = run(env, "feat/r1", "patch", "r1")
    assert out.returncode == 0 and "kura_api_reload.py" in out.stdout
    assert not (tmp_path / "reloaded").exists()
    branch(repo, "feat/r2", {"r2.txt": "r\n"})
    out = run(env, "--reload", "feat/r2", "patch", "r2")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "reloaded").read_text() == "yes"


def test_a_checkout_whose_origin_is_not_canonical_is_refused(world, tmp_path):
    """kuralead 2026-12-05: nodeb's ~/kura had origin = the GitHub mirror, and two merges went there alone."""
    repo, origin, env = world
    branch(repo, "docs/m", {"m.txt": "m\n"})
    out = run(dict(env, KURA_MERGE_CANONICAL=str(tmp_path / "canonical.git")), "docs/m", "patch", "m")
    assert out.returncode == 2 and "not the canonical" in out.stderr
    assert "push primary:kura docs/m:refs/heads/docs/m" in out.stderr and "ssh primary" in out.stderr
    assert git(origin, "show", "main:VERSION") == "1.2.3"
    assert git(origin, "tag", "-l") == ""


def test_the_handoff_command_runs_on_the_merge_host(world, tmp_path):
    """The printed ssh line, run as the merge host would, merges the handed-over branch (quoting survives)."""
    repo, origin, env = world
    branch(repo, "docs/q", {"q.txt": "q\n"})
    out = run(dict(env, KURA_MERGE_CANONICAL=str(tmp_path / "canonical.git")), "docs/q", "patch", "it's \"quoted\" text")
    line = [l for l in out.stderr.splitlines() if l.strip().startswith("ssh primary ")][0].strip()
    remote = subprocess.run(["bash", "-c", "printf '%s' " + line[len("ssh primary "):]], capture_output=True, text=True).stdout
    remote = remote.replace("bash ~/kura/scripts/merge_local.sh", f"bash {SCRIPT}")
    done = subprocess.run(["bash", "-c", remote], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "it's \"quoted\" text" in git(origin, "log", "-1", "--format=%B", "main")


def pins(version, commit="c" * 40, **extra):
    return json.dumps({"schema": 1, "extensions": {"lora": {"repository": "r", "commit": commit, "version": version, **extra}}})


def test_a_merge_that_takes_a_pin_back_is_refused(world):
    """kuralead 12-05 (version_collision): 3de9730a pinned kura-lora 0.52.0 on top of a main that had 0.52.1 (a pin
    made earlier, carried over a rebase) — no conflict, the newer pin silently went back."""
    repo, origin, env = world
    branch(repo, "feat/pin-new", {"release/extension_sources.json": pins("0.52.1")})
    assert run(env, "feat/pin-new", "patch", "new").returncode == 0
    git(repo, "fetch", "-q", "origin")
    branch(repo, "chore/pin-old", {"release/extension_sources.json": pins("0.52.0")})
    before = git(origin, "rev-parse", "main")
    out = run(env, "chore/pin-old", "patch", "old")
    assert out.returncode != 0 and "goes back from 0.52.1 to 0.52.0" in out.stderr, out.stderr
    assert git(origin, "rev-parse", "main") == before and git(origin, "tag", "-l") == "v1.2.4"
    branch(repo, "chore/pin-back", {"release/extension_sources.json": pins("0.52.0", downgrade={"from": "0.52.1", "why": "x"})})
    assert run(env, "chore/pin-back", "patch", "back").returncode == 0                  # meant: the mark lets it through


def test_the_pin_rules():
    import sys
    sys.path.insert(0, str(SCRIPT.parent))
    from pin_not_lowered import problems
    base = json.loads(pins("0.52.1"))
    assert problems("f", "extensions", base, json.loads(pins("0.53.0"))) == []
    assert "goes back" in problems("f", "extensions", base, json.loads(pins("0.52.0")))[0]
    meant = json.loads(pins("0.52.0", downgrade={"from": "0.52.1", "why": "0.52.1 breaks the queue"}))
    assert problems("f", "extensions", base, meant) == []
    assert problems("f", "extensions", base, json.loads(pins("0.52.0", downgrade={"from": "0.51.0", "why": "x"})))
    assert problems("f", "extensions", base, json.loads(pins("0.52.0", downgrade={"from": "0.52.1", "why": " "})))
    assert "take the mark out" in problems("f", "extensions", meant, json.loads(pins("0.53.0", downgrade={"from": "0.52.1", "why": "x"})))[0]
    assert problems("f", "extensions", None, json.loads(pins("0.1.0"))) == []         # a new pin


def _checks_on_main(repo, checks):
    """release/merge_checks.json on main (the checks a branch may name, #235)."""
    git(repo, "checkout", "-q", "main")
    (repo / "release").mkdir(exist_ok=True)
    (repo / "release/merge_checks.json").write_text(json.dumps({"schema": "merge-checks/1", "checks": checks}))
    git(repo, "add", "release/merge_checks.json")
    git(repo, "commit", "-q", "-m", "checks")
    git(repo, "push", "-q", "origin", "main")


def test_a_required_check_that_fails_stops_the_merge(world, tmp_path):
    repo, origin, env = world
    flag = tmp_path / "pgpass-ready"
    _checks_on_main(repo, {"ready": {"run": f"test -e {flag}"}})
    branch(repo, "fix/p", {"b.txt": "b\n"}, message="fix(db): read env only\n\nMerge-Requires: ready")
    before = git(origin, "rev-parse", "main")
    out = run(env, "fix/p", "patch", "p")
    assert out.returncode == 1 and "ready is not met" in out.stderr
    assert git(origin, "rev-parse", "main") == before
    flag.write_text("")
    out = run(env, "fix/p", "patch", "p")
    assert out.returncode == 0, out.stderr
    assert "ready met" in out.stdout


def test_an_unknown_check_is_refused(world):
    repo, origin, env = world
    branch(repo, "fix/u", {"b.txt": "b\n"}, message="fix: x\n\nMerge-Requires: nobody-declared-this")
    out = run(env, "fix/u", "patch", "u")
    assert out.returncode == 1 and "not a check on main" in out.stderr


def test_the_branch_cannot_bring_its_own_check(world):
    repo, origin, env = world
    branch(repo, "fix/s", {"b.txt": "b\n", "release/merge_checks.json":
                           json.dumps({"schema": "merge-checks/1", "checks": {"mine": {"run": "true"}}})},
           message="fix: x\n\nMerge-Requires: mine")
    out = run(env, "fix/s", "patch", "s")
    assert out.returncode == 1 and "not a check on main" in out.stderr


def test_a_changelog_that_waits_in_words_only_is_refused(world):
    repo, origin, env = world
    branch(repo, "fix/w", {"b.txt": "b\n", "CHANGELOG.md":
                           "## 1.2.4\n- MERGE ONLY AFTER the owner's step 1.\n## 1.2.3 — 2026-12-01\nchore: start\n"})
    out = run(env, "fix/w", "patch", "w")
    assert out.returncode == 1 and "no commit declares it" in out.stderr


# #186: the merge judges the public boundary with main's scanner and main's debts, and refuses only what a branch adds.
def _boundary_world(world):
    repo, origin, env = world
    root = Path(__file__).resolve().parents[1]
    for rel in ("scripts/devtools/public_operations_boundary.py", "scripts/devtools/boundary_excess.py",
                "scripts/public_artifact_manifest.py", "release/public_artifact_policy.json"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text((root / rel).read_text())
    (repo / "release/public_operations_boundary.json").write_text(json.dumps({
        "schema": "x", "source": "x", "operations_paths": ["scripts/**", "release/**", "tests/**"],
        "tokens": [{"id": "agent", "pattern": "kuralead|kura-ops\\b"}], "debts": {"old.py": 1}}))
    (repo / "old.py").write_text("# kuralead\n")                    # within its recorded debt
    (repo / "red.py").write_text("# kura-ops\n")                    # main is already red here
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "boundary")
    git(repo, "push", "-q", "origin", "main")
    return repo, origin, env


def test_a_branch_that_names_operations_is_refused_even_on_a_red_main(world):
    repo, origin, env = _boundary_world(world)
    branch(repo, "feat/named", {"new.py": "# asked by kuralead\n"})
    out = run(env, "feat/named", "patch", "named")
    assert out.returncode != 0 and "new.py" in out.stderr and "1: kuralead" in out.stderr
    assert "red.py" not in out.stderr and git(repo, "ls-remote", "--tags", str(origin)) == ""


def test_an_unrelated_branch_merges_while_main_is_red(world):
    repo, origin, env = _boundary_world(world)
    branch(repo, "feat/plain", {"c.txt": "c\n", "red.py": "# kura-ops\n# more\n"})
    out = run(env, "feat/plain", "patch", "plain")
    assert out.returncode == 0, out.stderr


def test_a_branch_cannot_raise_a_debt_to_pass(world):
    repo, origin, env = _boundary_world(world)
    b = json.loads((repo / "release/public_operations_boundary.json").read_text())
    b["debts"]["old.py"] = 3
    branch(repo, "feat/raise", {"old.py": "# kuralead\n# kuralead\n# kuralead\n",
                                "release/public_operations_boundary.json": json.dumps(b)})
    out = run(env, "feat/raise", "patch", "raise")
    assert out.returncode != 0 and "old.py  +2" in out.stderr


def _suite(world, tmp_path):
    """main with the test gate and a suite that already has one red (another lane's)."""
    import sys
    repo, origin, env = world
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts" / "merge_test_gate.py").write_text((SCRIPT.parent / "merge_test_gate.py").read_text())
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_t.py").write_text("def test_ok(): pass\ndef test_old_red(): assert 0\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "suite")
    git(repo, "push", "-q", "origin", "main")
    env = dict(env, KURA_MERGE_PYTHON=sys.executable, KURA_MERGE_TEST_WORKERS="1")
    env.pop("KURA_MERGE_TESTS", None)
    return repo, origin, env


def test_a_branch_that_adds_a_red_test_is_refused_by_name(world, tmp_path):
    repo, origin, env = _suite(world, tmp_path)
    before = git(origin, "rev-parse", "main")
    branch(repo, "feat/red", {"tests/test_new.py": "def test_breaks(): assert 0\n"})
    out = run(env, "feat/red", "patch", "red")
    assert out.returncode != 0 and "tests/test_new.py::test_breaks" in out.stderr and "test_old_red" not in out.stderr
    assert git(origin, "rev-parse", "main") == before and git(origin, "tag", "-l") == ""


def test_mains_own_red_does_not_stop_an_unrelated_merge(world, tmp_path):
    repo, origin, env = _suite(world, tmp_path)
    branch(repo, "feat/green", {"tests/test_more.py": "def test_more(): pass\n"})
    out = run(env, "feat/green", "patch", "green")
    assert out.returncode == 0, out.stderr
    assert "still red: 1" in out.stdout
    kept = list((tmp_path / "wt" / "test-gate" / "main").glob("*.json"))
    assert git(origin, "rev-parse", "main") + ".json" in [p.name for p in kept]   # the next merge reuses it
