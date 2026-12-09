"""kura #91 (#66, 12-05 07:03): a node's own files resolve to the main checkout from a worktree too, so an owner
script's check and its apply read the same api/env whichever tree runs them."""
import re
import subprocess
from pathlib import Path

from ops.install.node_files import describe, main_checkout, node_file

ROOT = Path(__file__).resolve().parents[1]


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def test_a_worktree_finds_the_main_checkouts_api_env(tmp_path):
    main = tmp_path / "kura"
    main.mkdir()
    git("init", "-q", cwd=main)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x", cwd=main)
    (main / "api").mkdir()
    (main / "api/env").write_text("DATABASE_URL=postgresql+asyncpg://kura@localhost/kura\n")
    wt = tmp_path / "wt"
    git("worktree", "add", "-q", str(wt), cwd=main)
    assert not (wt / "api/env").exists()                      # what #66 tripped on
    assert main_checkout(wt).resolve() == main.resolve()
    assert node_file("api/env", wt).resolve() == (main / "api/env").resolve()
    assert "present" in describe(node_file("api/env", wt), wt) and "worktree of" in describe(node_file("api/env", wt), wt)
    assert main_checkout(main).resolve() == main.resolve()


def test_not_a_git_tree_is_itself(tmp_path):
    assert main_checkout(tmp_path) == tmp_path


def test_no_script_looks_for_api_env_next_to_itself():
    """`Path(__file__)…/ "api/env"` or `REPO / "api/env"` finds nothing from a worktree: use node_file."""
    bad = re.compile(r"""(__file__\)[^\n]*|\bREPO\s*)/\s*["']api/env["']""")
    hits = []
    for f in subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout.split():
        if f.startswith("tests/") or f == "ops/install/node_files.py":   # its docstring shows the old way
            continue
        for n, line in enumerate((ROOT / f).read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if bad.search(line):
                hits.append(f"{f}:{n}")
    assert not hits, hits
