"""#303: the merge refuses the reds it adds, names them, and is not stopped by main's own reds."""
import json
import subprocess
import sys
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts/merge_test_gate.py"


def gate(*args, env=None):
    import os
    return subprocess.run([sys.executable, str(GATE), *map(str, args)], capture_output=True, text=True,
                          env={**os.environ, "KURA_MERGE_PYTHON": sys.executable, "KURA_MERGE_TEST_WORKERS": "1", **(env or {})})


def tree(tmp_path, name, tests):
    t = tmp_path / name
    (t / "tests").mkdir(parents=True)
    (t / "tests" / "test_x.py").write_text(tests)
    return t


def test_a_new_red_is_refused_by_name_and_main_reds_do_not_count(tmp_path):
    main = tree(tmp_path, "main", "def test_ok(): pass\ndef test_old_red(): assert 0\n")
    merged = tree(tmp_path, "merged", "def test_ok(): pass\ndef test_old_red(): assert 0\ndef test_new(): assert 0\n")
    assert gate("run", main, tmp_path / "m.json").returncode == 0
    assert gate("run", merged, tmp_path / "g.json").returncode == 0
    assert json.loads((tmp_path / "m.json").read_text())["failed"] == ["tests/test_x.py::test_old_red"]
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json")
    assert said.returncode == 1 and "tests/test_x.py::test_new" in said.stderr and "test_old_red" not in said.stderr


def test_main_already_red_does_not_stop_an_unrelated_merge(tmp_path):
    main = tree(tmp_path, "main", "def test_ok(): pass\ndef test_old_red(): assert 0\n")
    merged = tree(tmp_path, "merged", "def test_ok(): pass\ndef test_old_red(): assert 0\ndef test_more(): pass\n")
    gate("run", main, tmp_path / "m.json"); gate("run", merged, tmp_path / "g.json")
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json")
    assert said.returncode == 0 and "2 passed" in said.stdout and "still red: 1" in said.stdout


def test_a_suite_that_does_not_run_is_a_red(tmp_path):
    main = tree(tmp_path, "main", "def test_ok(): pass\n")
    broken = tree(tmp_path, "broken", "import no_such_module_anywhere\ndef test_ok(): pass\n")
    gate("run", main, tmp_path / "m.json"); gate("run", broken, tmp_path / "g.json")
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json")
    assert said.returncode == 1 and "did not run" in said.stderr and "no_such_module_anywhere" in said.stderr
    (tmp_path / "empty").mkdir()
    gate("run", tmp_path / "empty", tmp_path / "e.json")
    assert json.loads((tmp_path / "e.json").read_text())["failed"][0].startswith("<the suite did not run")


def test_a_red_that_passes_alone_is_a_flake_not_the_branchs(tmp_path):
    main = tree(tmp_path, "main", "def test_ok(): pass\n")
    merged = tree(tmp_path, "merged", "def test_ok(): pass\ndef test_shared(): pass\n")
    (tmp_path / "m.json").write_text(json.dumps({"failed": [], "passed": 1}))
    (tmp_path / "g.json").write_text(json.dumps({"failed": ["tests/test_x.py::test_shared"], "passed": 1}))
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json", merged)
    assert said.returncode == 0 and "green alone" in said.stdout
    still = tree(tmp_path, "still", "def test_ok(): pass\ndef test_shared(): assert 0\n")
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json", still)
    assert said.returncode == 1 and "tests/test_x.py::test_shared" in said.stderr


def test_run_keeps_a_red_that_passes_alone_as_flaky(tmp_path):
    t = tree(tmp_path, "t", "import os\ndef test_ok(): pass\ndef test_only_in_a_crowd():\n"
                            "    assert os.environ.get('MERGE_GATE_ALONE') == '1'\n")
    # the first run (the 'crowd') sees no marker; the rerun alone gets it from a conftest the run cannot see first
    (t / "conftest.py").write_text("import os, sys\n"
                                   "def pytest_configure(config):\n"
                                   "    if len(config.args) == 1 and config.args[0].endswith('.py'): os.environ['MERGE_GATE_ALONE']='1'\n")
    gate("run", t, tmp_path / "r.json")
    r = json.loads((tmp_path / "r.json").read_text())
    assert r["failed"] == [] and r["flaky"] == ["tests/test_x.py::test_only_in_a_crowd"]


def test_a_red_that_leans_on_its_module_is_rerun_with_its_whole_file(tmp_path):
    t = tree(tmp_path, "t", "state = {}\ndef test_setup(): state['x'] = 1\ndef test_leans(): assert state.get('x') == 1\n")
    (tmp_path / "m.json").write_text(json.dumps({"failed": [], "passed": 2}))
    (tmp_path / "g.json").write_text(json.dumps({"failed": ["tests/test_x.py::test_leans"], "passed": 1}))
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json", t)
    assert said.returncode == 0 and "green alone" in said.stdout


def test_a_red_keeps_what_it_said(tmp_path):        # #382: a red only beside other workers must name what it saw
    main = tree(tmp_path, "main", "def test_ok(): pass\n")
    merged = tree(tmp_path, "merged", "def test_ok(): pass\ndef test_new():\n    assert 1 == 2, 'HOME=/the/leak'\n")
    assert gate("run", main, tmp_path / "m.json").returncode == 0
    assert gate("run", merged, tmp_path / "g.json").returncode == 0
    why = json.loads((tmp_path / "g.json").read_text())["why"]
    assert "HOME=/the/leak" in why["tests/test_x.py::test_new"]
    said = gate("compare", tmp_path / "m.json", tmp_path / "g.json")
    assert said.returncode == 1 and "HOME=/the/leak" in said.stderr


def test_a_suite_tree_goes_to_disk_not_tmpfs_and_stays_short():   # #528 (the lead 12-07)
    import importlib.util
    spec = importlib.util.spec_from_file_location("gate528", Path(__file__).resolve().parents[1] / "scripts/merge_test_gate.py")
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    with g.tmpdir() as t:
        assert Path(t).parent == Path("/var/tmp") and Path(t).name.startswith("kura-mtg-")
        # a test cluster's socket under the deepest usual test dir must fit in sun_path (107 bytes)
        sock = f"{t}/t/popen-gw11/test_two_servers_on_one_port_b1/b/data/.s.PGSQL.55432"
        assert len(sock.encode()) < 107, len(sock)          # #537: sun_path holds 107 bytes and a NUL
        assert len(t) <= len("/tmp/merge-test-gate-xxxxxxxx")
