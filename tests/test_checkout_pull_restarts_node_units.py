"""kura-ops #249: kura_checkout_pull.sh restarts a node's nodes.json "units" when their code changes (kura-task-watch ran
1.498.4 for an hour after 1.498.5 landed, 12-05 21:11-22:34). node_units lists them with the files their exec imports."""
import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = (REPO / "scripts/kura_checkout_pull.sh").read_text()


DECL = REPO / "tagger/deploy/nodes.json"


def node_units(host: str) -> dict:
    # NODES_DECL is set by the script before the function (#192); without it the function reads nothing, and the
    # test passed only where the caller's environment happened to carry it
    fn = re.search(r"^node_units\(\) \{\n.*?^PY\n\}\n", SCRIPT, re.S | re.M).group(0)
    out = subprocess.run(["bash", "-c", f'hostname() {{ echo {host}; }}\nREPO={REPO}\nNODES_DECL={DECL}\n{fn}node_units'],
                         capture_output=True, text=True, check=True).stdout
    return dict(line.split("\t", 1) for line in out.splitlines())


def test_every_declared_unit_is_listed_with_its_code():
    nodes = json.loads(DECL.read_text())["nodes"]
    for host, node in nodes.items():
        got = node_units(host)
        assert set(got) == {f"{n}.service" for n in (node.get("units") or {})}, host
        for name, unit in (node.get("units") or {}).items():
            assert unit["exec"] in got[f"{name}.service"].split(), (host, name)


def test_a_python_exec_brings_what_it_imports():
    units = node_units("primary")
    assert "scripts/kura_task.py" in units["kura-task-watch.service"].split()


def test_an_undeclared_host_lists_nothing():
    assert node_units("no-such-node") == {}


def test_node_units_join_the_restart_list():
    assert "done < <(node_units)" in SCRIPT
    assert "{ extension_units; node_units; }" in SCRIPT
