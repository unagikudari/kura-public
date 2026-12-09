"""scripts/github_mirror.sh: GitHub follows gitlab's main, fast-forward only (kuralead 2026-11-29)."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/github_mirror.sh"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout.strip()


def world(tmp_path):
    work = tmp_path / "work"; work.mkdir()
    git(work, "init", "-q", "-b", "main"); git(work, "commit", "-q", "--allow-empty", "-m", "one")
    gitlab, github = tmp_path / "gitlab.git", tmp_path / "github.git"
    for bare in (gitlab, github):
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    git(work, "commit", "-q", "--allow-empty", "-m", "two"); git(work, "tag", "v1.0.1")
    git(work, "push", "-q", str(gitlab), "main", "v1.0.1")
    primary = tmp_path / "primary"
    subprocess.run(["git", "clone", "-q", str(gitlab), str(primary)], check=True)
    git(primary, "remote", "add", "github", str(github)); git(primary, "fetch", "-q", "--tags", "origin")
    return primary, gitlab, github


def run(primary):
    return subprocess.run(["bash", str(SCRIPT)], env=dict(os.environ, KURA_REPO=str(primary)),
                          capture_output=True, text=True, timeout=120)


def test_github_catches_up_with_gitlab_and_gets_the_tags(tmp_path):
    primary, gitlab, github = world(tmp_path)
    out = run(primary)
    assert out.returncode == 0, out.stderr
    assert git(github, "rev-parse", "main") == git(gitlab, "rev-parse", "main")
    assert git(github, "tag", "--list", "v1.0.1") == "v1.0.1"
    assert run(primary).returncode == 0          # already equal: nothing to do


def test_a_diverged_github_is_reported_never_forced(tmp_path):
    primary, gitlab, github = world(tmp_path)
    side = tmp_path / "side"
    subprocess.run(["git", "clone", "-q", str(github), str(side)], check=True)
    git(side, "commit", "-q", "--allow-empty", "-m", "only on GitHub"); git(side, "push", "-q", "origin", "main")
    before = git(github, "rev-parse", "main")
    out = run(primary)
    assert out.returncode == 1 and "not forced" in out.stderr
    assert git(github, "rev-parse", "main") == before
