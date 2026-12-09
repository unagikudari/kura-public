"""#192: a push node (no key for the ops repository) takes the node declaration the canonical node placed with its
bundle; a broken file is refused and the node keeps the copy it has."""
import re
import subprocess
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[1] / "scripts/kura_checkout_pull.sh").read_text()
FN = re.search(r"^fetch_nodes_declaration\(\) \{\n.*?^\}\n", SCRIPT, re.S | re.M).group(0)
NAME = re.search(r'\$PUSHED/([\w.]+)', FN).group(1)                 # the file the canonical node places
KEPT = re.search(r'mv "\$tmp" "\$dir/([\w.]+)"', FN).group(1)        # the copy the product reads


def fetch(home: Path, pushed: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'HOME={home}\nPUSHED={pushed}\nKURA_OPS_REMOTE=/nonexistent\n{FN}'
                                         'fetch_nodes_declaration'], capture_output=True, text=True)


def test_a_push_node_takes_the_declaration_from_the_canonical_push(tmp_path):
    pushed = tmp_path / "push"; pushed.mkdir()
    (pushed / NAME).write_text('{"nodes": {"deck": {"delivery": "push"}}}')
    assert fetch(tmp_path, pushed).returncode == 0
    assert (tmp_path / ".config/kura" / KEPT).read_text() == (pushed / NAME).read_text()


def test_a_broken_pushed_declaration_is_refused_and_the_copy_kept(tmp_path):
    pushed = tmp_path / "push"; pushed.mkdir()
    (pushed / NAME).write_text('{"not": "a declaration"}')
    kept = tmp_path / ".config/kura" / KEPT; kept.parent.mkdir(parents=True); kept.write_text('{"nodes": {}}')
    assert fetch(tmp_path, pushed).returncode != 0
    assert kept.read_text() == '{"nodes": {}}' and not list(kept.parent.glob("." + KEPT + ".*"))
