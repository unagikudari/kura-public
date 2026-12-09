"""#205: one node takes every ComfyUI node's inbox; what was sent is keyed by host + name + mtime + size, and
the nodes' old states fold in so nothing is uploaded twice at the switch."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("intake", Path(__file__).resolve().parents[1] / "scripts/comfy_output_intake.py")
intake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(intake)


def test_an_old_key_becomes_the_same_key_a_pull_writes():
    old = "/home/u/ComfyUI/output/kura-send/anima_00002_.png|1794764188|739335"
    assert intake.adopt_key("node-b", old) == intake.pull_key("node-b", "anima_00002_.png", 1794764188.9, 739335)


def test_the_inbox_of_each_comfy_node_comes_from_the_declaration():
    decl = {"nodes": {"a": {"comfy": {"dir": "/x/ComfyUI/"}}, "b": {}, "c": {"comfy": {"dir": "/y"}}}}
    assert intake.comfy_inboxes(decl) == {"a": "/x/ComfyUI/output/kura-send", "c": "/y/output/kura-send"}


def test_a_node_not_reached_is_none_not_an_empty_inbox(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 255, "", "timeout"))
    assert intake.remote_ready("nowhere", "/in", 0.0) is None


def test_the_status_lane_is_the_longest_declared_prefix(monkeypatch):
    monkeypatch.setattr(intake, "OWNERS", {"": "catch-all", "comfy-intake:": "comfy-lane"})
    assert intake.owner_of("comfy-intake:node-c") == "comfy-lane"
    assert intake.owner_of("other") == "catch-all"
