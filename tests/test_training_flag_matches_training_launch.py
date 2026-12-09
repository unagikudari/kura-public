"""The LoRA training flag's patterns match how training is launched today (kuralead 2026-12-05, #150).

kura_lora_training_flag.sh raises the flag only while a train-window.sh and a trainer process run. When train-window.sh
moved from ~/lora-train/ into the lora extension, the pattern 'lora-train/train-window.sh' stopped matching and the flag
stayed down all day: a tagger learning job kept trainer's GPU beside training 145. This test reads the patterns from the
script and checks them against where the pinned lora extension puts train-window.sh and against the trainer scripts it
names — moving train-window.sh again, or launching a trainer the pattern does not know, fails here first."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import REAL_HOME  # the real home, read only (tests run in their own HOME)

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts/node/kura_lora_training_flag.sh"
EXTENSION = REAL_HOME / ".cache/kura-extensions/lora"      # follows the pin (scripts/extension_sync.py)
# Trainers the run scripts launch (trainer ~/lora-train/run-train-*.sh, 12-05: anima for every queue run).
LAUNCHED = ("anima_train_network.py", "sdxl_train_network.py", "train_network.py", "flux_train_network.py")


def _var(name):
    m = re.search(rf'^{name}="([^"]+)"', SCRIPT.read_text(), re.M)
    assert m, f"{name}= not found in {SCRIPT.name}"
    return m.group(1).replace("\\\\", "\\")


def test_the_window_pattern_matches_where_the_extension_runs_train_window():
    if not EXTENSION.is_dir():
        pytest.skip("the lora extension is not on this machine")
    windows = sorted(p.relative_to(EXTENSION) for p in EXTENSION.rglob("train-window.sh"))
    assert windows, "the lora extension no longer ships train-window.sh — the flag needs its new launcher"
    pattern = re.compile(_var("WINDOW"))
    for rel in windows:
        # The command line systemd-run starts: bash <stable extension path>/<rel> <run script> ...
        cmd = f"/usr/bin/bash /home/tester/.cache/kura-extensions/lora/{rel} /home/tester/lora-train/run-train-x.sh"
        assert pattern.search(cmd), f"{rel}: WINDOW {pattern.pattern!r} does not match {cmd!r}"


def test_the_trainer_pattern_matches_every_trainer_launched_or_named():
    pattern = re.compile(_var("TRAINER"))
    named = set(LAUNCHED)
    if EXTENSION.is_dir():
        for path in EXTENSION.rglob("*"):
            if path.suffix in (".py", ".sh") and path.is_file():
                named |= set(re.findall(r"\b[a-z_]*train[a-z_]*_network\.py", path.read_text(errors="replace")))
    for script in sorted(named):
        cmd = f"/home/tester/lora-train/venv-anima/bin/python3 {script} --dit_path x"
        assert pattern.search(cmd), f"TRAINER {pattern.pattern!r} misses {script}"


def test_the_old_location_is_not_what_the_flag_depends_on():
    assert "lora-train/train-window.sh" not in _var("WINDOW")
