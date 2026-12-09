"""kura-ops #17: scripts/comfy_regress.py — the Deck regresses a changed comfy pin; the canonical node delivers to it."""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("comfy_regress", REPO / "scripts/comfy_regress.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

DIFF = """## owner_nodes.json:a:3
  prompt:
    A: x
    B: y
## chosen:b
  report:
    A: []
    B: [1]
2 of 2493 cases differ; 0 A errors, 1 B errors, 31 A refused, 31 B refused
"""


def test_summary_reads_diff_py():
    s, ids = cr.summary_of(DIFF)
    assert s == {"differ": 2, "total": 2493, "a_errors": 0, "b_errors": 1, "a_refused": 31, "b_refused": 31}
    assert ids == ["owner_nodes.json:a:3", "chosen:b"]


def test_verdict():
    same = {"differ": 0, "total": 2493, "a_errors": 0, "b_errors": 0, "a_refused": 31, "b_refused": 31}
    assert cr.verdict(same, True) == "idle"
    assert cr.verdict(same, False) == "error"                        # an invariant fails
    assert cr.verdict({**same, "differ": 1}, True) == "error"        # one case differs → kura-cc-comfy's lane
    assert cr.verdict({**same, "b_errors": 1}, True) == "error"      # the new pin errors where the old did not
    assert cr.verdict({**same, "a_errors": 2, "b_errors": 1}, True) == "idle"


def test_requirements_skip_ui_and_non_essential(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "comfyui-frontend-package==1.0\ncomfyui-workflow-templates==0.1\ncomfyui-embedded-docs==0.5\ntorch\n"
        "psutil\n\n#non essential dependencies:\nkornia>=0.7.1\n")
    assert cr.requirements(tmp_path) == ["torch", "psutil"]


def test_regress_nodes_are_the_declared_ones():
    nodes = json.loads((REPO / "tagger/deploy/nodes.json").read_text())["nodes"]
    hosts = cr.regress_nodes(nodes)
    assert list(hosts) == ["steamdeck"]
    for host, node in hosts.items():
        assert "kura-oneshot-comfy-regress.timer" in node["repo_units"]
        gate = node["units"]["kura-ac-gate"]["args"]
        assert "kura-oneshot-comfy-regress.service" in gate      # stops with the worker when unplugged


def test_push_runs_on_the_canonical_node():
    nodes = json.loads((REPO / "tagger/deploy/nodes.json").read_text())
    canonical = nodes["canonical"]["host"]
    assert "kura-comfy-regress-push.timer" in nodes["nodes"][canonical]["repo_units"]


def test_units_exist_and_are_oneshots():
    for name in ("kura-oneshot-comfy-regress.service", "kura-comfy-regress-push.service"):
        text = (REPO / "systemd/user" / name).read_text()
        assert "Type=oneshot" in text and "scripts/comfy_regress.py" in text
    assert "ExecCondition=%h/kura/scripts/node/kura_ac_gate.sh --check" in (
        REPO / "systemd/user/kura-oneshot-comfy-regress.service").read_text()


def test_gate_starts_without_blocking():
    assert 'systemctl --user start --no-block "$@"' in (REPO / "scripts/node/kura_ac_gate.sh").read_text()


def test_previous_pin_is_an_earlier_commit():
    now = cr.pin_at()
    prev = cr.previous_pin(now["commit"])
    assert prev is None or prev["commit"] != now["commit"]


def test_lora_placeholders_follow_the_delivered_names(tmp_path):
    names = tmp_path / "lora-names.txt"
    names.write_text("a.safetensors\nscat/b.safetensors\n../escape.safetensors\n")
    root = tmp_path / "ComfyUI"
    (root / "models/loras").mkdir(parents=True)
    (root / "models/loras/stale.safetensors").touch()
    assert cr.lora_placeholders(root, names) == 2
    got = sorted(p.relative_to(root / "models/loras").as_posix() for p in (root / "models/loras").rglob("*") if p.is_file())
    assert got == ["a.safetensors", "scat/b.safetensors"]
    assert (root / "models/loras/a.safetensors").stat().st_size == 0


def test_each_step_is_written_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("KURA_STATUS_DIR", str(tmp_path))
    cr.status("working", "step 1")
    cr.status("working", "step 2")
    assert json.loads((tmp_path / "kura-comfy-regress.json").read_text())["detail"] == "step 2"
