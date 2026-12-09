"""scripts/thermal_guard.py: Kura pauses before the machine gets hot (kawalead 2026-11-29, p52 at 90 C)."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("thermal_guard", REPO / "scripts/thermal_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
sys.path.insert(0, str(REPO))
from tagger import gpu_yield  # noqa: E402


def hwmon(tmp_path, name, temps):
    chip = tmp_path / f"hwmon{len(list(tmp_path.glob('hwmon*')))}"
    chip.mkdir()
    (chip / "name").write_text(name + "\n")
    for i, (label, milli) in enumerate(temps, 1):
        (chip / f"temp{i}_input").write_text(f"{milli}\n")
        if label:
            (chip / f"temp{i}_label").write_text(label + "\n")
    return tmp_path


def test_reads_the_labelled_sensor_of_the_named_chip(tmp_path):
    hwmon(tmp_path, "acpitz", [(None, 30000)])
    hwmon(tmp_path, "coretemp", [("Package id 0", 91000), ("Core 0", 70000)])
    hwmon(tmp_path, "k10temp", [("Tctl", 88500)])
    assert guard.read_celsius("coretemp:Package id 0", tmp_path) == 91.0
    assert guard.read_celsius("k10temp:Tctl", tmp_path) == 88.5
    assert guard.read_celsius("acpitz", tmp_path) == 30.0
    assert guard.read_celsius("coretemp:Package id 9", tmp_path) is None
    assert guard.read_celsius("nvme", tmp_path) is None


def test_hysteresis_and_an_unreadable_sensor_changes_nothing():
    assert guard.decide(False, 90.0, 90, 85) is True
    assert guard.decide(True, 87.0, 90, 85) is True      # between: stays paused
    assert guard.decide(True, 85.0, 90, 85) is False
    assert guard.decide(False, 89.9, 90, 85) is False
    assert guard.decide(True, None, 90, 85) is True
    assert guard.decide(False, None, 90, 85) is False


class FakeSystemd:
    def __init__(self, units):
        self.units, self.calls = dict(units), []

    def __call__(self, *args):
        self.calls.append(args)
        out = ""
        if args[0] == "list-units":
            out = "".join(f"{u} loaded active running x\n" for u in self.units)
        elif args[0] == "show":
            active, freezer = self.units[args[1]]
            out = f"ActiveState={active}\nFreezerState={freezer}\n"
        elif args[0] == "freeze":
            self.units[args[1]] = (self.units[args[1]][0], "frozen")
        elif args[0] == "thaw":
            self.units[args[1]] = (self.units[args[1]][0], "running")
        return subprocess.CompletedProcess(args, 0, out, "")


def test_hot_raises_the_flag_and_freezes_learning_jobs_cool_undoes_both(tmp_path):
    flag = tmp_path / "state/thermal-yield"
    systemd = FakeSystemd({"kura-learning-abc.service": ("active", "running"),
                           "kura-learning-old.service": ("failed", "running"),
                           "kura-tagger@wd14.service": ("active", "running")})
    hot = guard.act(True, 91.0, [str(flag)], ["kura-learning-*.service"], run=systemd)
    assert hot == {"frozen": ["kura-learning-abc.service"], "thawed": []}
    assert flag.read_text() == "thermal 91.0\n"
    assert systemd.units["kura-tagger@wd14.service"][1] == "running"      # the worker yields by flag
    assert guard.act(True, 92.0, [str(flag)], ["kura-learning-*.service"], run=systemd)["frozen"] == []
    cool = guard.act(False, 84.0, [str(flag)], ["kura-learning-*.service"], run=systemd)
    assert cool == {"frozen": [], "thawed": ["kura-learning-abc.service"]}
    assert not flag.exists()


def test_the_worker_yields_to_the_thermal_flag_on_its_own_file(tmp_path):
    thermal, trial = tmp_path / "thermal", tmp_path / "trial"
    env = {gpu_yield.ENV_THERMAL_FLAG: str(thermal), gpu_yield.ENV_FLAG: str(trial)}
    assert not gpu_yield.should_yield(env)
    thermal.write_text("thermal 91\n")
    assert gpu_yield.should_yield(env)
    thermal.unlink()
    trial.write_text("x")
    assert gpu_yield.should_yield(env)


def test_waiting_worker_starts_only_after_both_flags_are_down(tmp_path):
    thermal = tmp_path / "thermal"
    thermal.write_text("thermal 91\n")
    env = {gpu_yield.ENV_THERMAL_FLAG: str(thermal)}
    ticks = []

    def sleep(_):
        ticks.append(1)
        if len(ticks) == 3:
            thermal.unlink()
    gpu_yield.wait_from_environment(env, sleep=sleep, log=lambda *a, **k: None)
    assert len(ticks) == 3


def test_deploy_renders_p52s_guard_from_nodes_json():
    sys.path.insert(0, str(REPO / "scripts"))
    import tagger_deploy
    decl = json.loads((REPO / "tagger/deploy/nodes.json").read_text())
    home = decl["nodes"]["p52"]["home"]
    files = tagger_deploy.render(decl, "p52")
    unit = files[tagger_deploy.GUARD_UNIT]
    assert (f'"--sensor=coretemp:Package id 0" --pause-c=90 --resume-c=85 '
            f'--flag={home}/.local/state/kura-tagger/thermal-yield --freeze=kura-learning-*.service '
            '--freeze=kura-oneshot-*.service --immediate-c=95') in unit
    worker = files[tagger_deploy.UNIT]
    assert f"Environment=KURA_TAGGER_YIELD_THERMAL_FLAG={home}/.local/state/kura-tagger/thermal-yield" in worker
    assert tagger_deploy.GUARD_UNIT not in tagger_deploy.render(decl, "nodeb")


def test_a_spike_shorter_than_the_hold_pauses_nothing():
    """primary 2026-11-29: 95 C then 77 C ten seconds later; each yield costs ~45 s of reloading."""
    h = guard.Hold(88, 83, 30)
    assert [h.step(c, t) for t, c in [(0, 95), (10, 77), (20, 95), (30, 90)]] == [False] * 4
    assert h.step(95, 50) is True                 # >= 88 since t=20 for 30 s
    assert h.step(80, 60) is True and h.step(85, 70) is True   # between: the clock restarts
    assert h.step(80, 80) is True and h.step(82, 109) is True
    assert h.step(80, 110) is False               # <= 83 since t=80 for 30 s
    assert h.step(None, 120) is False


def test_a_spike_at_the_immediate_line_pauses_at_once():
    """kuralead 2026-11-29: at 95 C (Review's test stop) Kura stops without waiting for the hold."""
    h = guard.Hold(88, 83, 30, immediate_c=95)
    assert h.step(90, 0) is False
    assert h.step(95.25, 10) is True
    assert guard.Hold(88, 83, 30).step(99, 0) is False   # without the line, the hold applies


def test_the_worker_says_which_claimant_it_yields_to(tmp_path):
    thermal, trial = tmp_path / "thermal", tmp_path / "trial"
    env = {gpu_yield.ENV_THERMAL_FLAG: str(thermal), gpu_yield.ENV_FLAG: str(trial),
           gpu_yield.ENV_URL: "http://comfy"}
    idle = lambda url: False
    assert gpu_yield.yield_reason(env, busy=idle) is None
    trial.write_text("x")
    assert gpu_yield.yield_reason(env, busy=idle) == "trial"
    assert gpu_yield.yield_reason(env, busy=lambda url: True) == "comfyui"
    thermal.write_text("thermal 91")
    assert gpu_yield.yield_reason(env, busy=lambda url: True) == "thermal"
    assert set(gpu_yield.REASONS) == {"comfyui", "trial", "thermal", "learning"}


def test_the_hottest_of_several_sensors(tmp_path):
    """kuralead 2026-12-04: primary's limit is the hotter of the CPU and the GPU edge."""
    for i, (name, label, milli) in enumerate((("k10temp", "Tctl", 86000), ("amdgpu", "edge", 91000))):
        chip = tmp_path / f"hwmon{i}"
        chip.mkdir()
        (chip / "name").write_text(name + "\n")
        (chip / "temp1_label").write_text(label + "\n")
        (chip / "temp1_input").write_text(f"{milli}\n")
    assert guard.read_hottest("k10temp:Tctl,amdgpu:edge", tmp_path) == 91.0
    assert guard.read_hottest("k10temp:Tctl", tmp_path) == 86.0
    assert guard.read_hottest("k10temp:Tctl,nvidia:gpu", tmp_path) == 86.0
    assert guard.read_hottest("nvidia:gpu", tmp_path) is None
