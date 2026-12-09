"""scripts/comfy_place.py decides per file from the pin, the live tree and the last placement (kuralead 2026-12-05, #59):
Git is the source; a live change nobody committed stops the node instead of being overwritten; only a declared removal
deletes."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("comfy_place", REPO / "scripts/comfy_place.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)
W = cp.WILDCARDS
MANAGED = ["custom_nodes/preset_auto", W]


def test_newly_declared_and_unchanged_files_are_written():
    decl = {"custom_nodes/preset_auto/a.py": "new", f"{W}/x.txt": "x2"}
    now = {f"{W}/x.txt": "x1"}
    last = {f"{W}/x.txt": "x1"}
    p = cp.plan(decl, now, last, MANAGED)
    assert set(p["write"]) == {"custom_nodes/preset_auto/a.py", f"{W}/x.txt"}
    assert p["delete"] == p["changed"] == p["extra"] == p["deleted_live"] == []


def test_a_file_deleted_live_is_not_written_back():
    """the owner deleting a preset on desk is the right side (kuralead 2026-12-05): it stops the node, never reappears"""
    p = cp.plan({f"{W}/concept/x.txt": "x1"}, {}, {f"{W}/concept/x.txt": "x1"}, MANAGED)
    assert p["write"] == [] and p["deleted_live"] == [f"{W}/concept/x.txt"]


def test_the_first_run_writes_a_missing_file_only_when_asked():
    p = cp.plan({f"{W}/x.txt": "git"}, {}, {}, MANAGED)
    assert p["write"] == [] and p["missing"] == [f"{W}/x.txt"]
    assert cp.plan({f"{W}/x.txt": "git"}, {}, {}, MANAGED, write_missing=True)["write"] == [f"{W}/x.txt"]


def test_what_the_owner_removed_is_never_placed_and_a_live_copy_is_reported(tmp_path):
    (tmp_path / "declare").mkdir()
    (tmp_path / "declare/removed.json").write_text(json.dumps(
        {"authors": [], "loras": [{"file": "west/a.safetensors"}], "wildcards": ["style/anima/west.txt"]}))
    removed = cp.removed_paths(tmp_path)
    assert removed == {f"{W}/style/anima/west.txt", "models/loras/west/a.safetensors"}
    decl = {f"{W}/style/anima/west.txt": "w"}
    p = cp.plan(decl, {"models/loras/west/a.safetensors": "present"}, {f"{W}/style/anima/west.txt": "w"}, MANAGED, removed)
    assert p["write"] == [] and p["deleted_live"] == [] and p["delete"] == []
    assert p["removed_present"] == ["models/loras/west/a.safetensors"]
    assert cp.removed_paths(tmp_path / "none") == frozenset()      # pins before kura-comfy 0.17.1 have no list


def test_a_live_edit_nobody_committed_stops_instead_of_being_overwritten():
    decl = {f"{W}/x.txt": "x2"}
    p = cp.plan(decl, {f"{W}/x.txt": "owner"}, {f"{W}/x.txt": "x1"}, MANAGED)
    assert p["changed"] == [f"{W}/x.txt"] and p["write"] == []


def test_the_first_run_treats_every_difference_as_one_to_settle():
    p = cp.plan({f"{W}/x.txt": "git"}, {f"{W}/x.txt": "live"}, {}, MANAGED)
    assert p["changed"] == [f"{W}/x.txt"]


def test_only_a_declared_removal_deletes():
    last = {f"{W}/gone.txt": "g", f"{W}/edited.txt": "e"}
    now = {f"{W}/gone.txt": "g", f"{W}/edited.txt": "owner", f"{W}/new-live.txt": "n", "models/loras/z.safetensors": "z"}
    p = cp.plan({}, now, last, MANAGED)
    assert p["delete"] == [f"{W}/gone.txt"]
    assert p["changed"] == [f"{W}/edited.txt"]
    assert p["extra"] == [f"{W}/new-live.txt"]      # undeclared live files are reported; outside managed dirs ignored


def test_the_pin_and_the_targets_are_declared(monkeypatch):
    # the repository's declaration, not the node's live one (checkout-pull rewrites that every tick; #383)
    monkeypatch.setenv("KURA_NODES_DECLARATION", str(REPO / "tagger/deploy/nodes.json"))
    pin = json.loads((REPO / "release/placed_sources.json").read_text())["placed"]["comfy"]
    assert len(pin["commit"]) == 40 and pin["version"]
    targets = cp.targets()
    assert set(targets) == {"primary", "trainer", "desk"}
    assert targets["desk"]["restart"] == "queue_empty"     # the owner's ComfyUI restarts only when idle
    for t in targets.values():
        assert t["dir"].startswith("/home/") and ".." not in t["dir"]


def test_a_host_carries_its_own_custom_nodes_and_no_other_hosts(tmp_path):
    """kura-comfy 0.17.8: host_custom_nodes {desk: [scene_control, ComfyUI-Anima-LLLite]} — only where they are now."""
    (tmp_path / "declare").mkdir()
    (tmp_path / "declare/comfyui.snapshot.yaml").write_text(
        "custom_nodes:\n  overlay_custom_nodes: [preset_auto]   # every host\n"
        "  host_custom_nodes: {desk: [scene_control, ComfyUI-Anima-LLLite], primary: [x]}   # only there\n")
    for n in ("preset_auto", "scene_control", "ComfyUI-Anima-LLLite", "x"):
        (tmp_path / "overlay/custom_nodes" / n).mkdir(parents=True)
        (tmp_path / "overlay/custom_nodes" / n / "__init__.py").write_text(n)
    (tmp_path / "overlay/custom_wildcards").mkdir()
    files, managed = cp.declared(tmp_path, "desk")
    assert {"custom_nodes/preset_auto", "custom_nodes/scene_control", "custom_nodes/ComfyUI-Anima-LLLite"} <= set(managed)
    assert "custom_nodes/x" not in managed and "custom_nodes/scene_control/__init__.py" in files
    files, managed = cp.declared(tmp_path, "trainer")
    assert not any("scene_control" in d or "LLLite" in d for d in managed)
    assert cp.host_nodes("custom_nodes:\n  overlay_custom_nodes: [a]\n") == {}


# kura-ops #55: upstream packs one host carries (kura-comfy 0.18.2 host_git_custom_nodes) are checked, never changed
SNAP_GIT = """custom_nodes:
  overlay_custom_nodes: [preset_auto]
  host_git_custom_nodes:
    primary:
      https://github.com/ltdrdata/ComfyUI-Impact-Subpack:
        disabled: false
        hash: 50c7b71a6a224734cc9b21963c6d1926816a97f1
      https://github.com/neeltheninja/ComfyUI-ComfyEnhancedMultiRegion.git:
        disabled: false
        hash: 5fd1ecf56d8a504c1318ceaabc5429840aa25189
"""


def test_host_git_packs_are_read_per_host():
    packs = cp.host_git_nodes(SNAP_GIT)
    assert list(packs) == ["primary"]
    assert {cp.pack_dir(u) for u in packs["primary"]} == {"ComfyUI-Impact-Subpack", "ComfyUI-ComfyEnhancedMultiRegion"}
    assert cp.host_git_nodes("custom_nodes:\n  overlay_custom_nodes: [a]\n") == {}


def test_a_pack_at_its_upstream_and_commit_passes():
    want = cp.host_git_nodes(SNAP_GIT)["primary"]
    have = {"ComfyUI-Impact-Subpack": {"url": "https://github.com/ltdrdata/ComfyUI-Impact-Subpack.git",
                                       "head": "50c7b71a6a224734cc9b21963c6d1926816a97f1", "dirty": 0},
            "ComfyUI-ComfyEnhancedMultiRegion": {"url": "https://github.com/neeltheninja/ComfyUI-ComfyEnhancedMultiRegion",
                                                 "head": "5fd1ecf56d8a504c1318ceaabc5429840aa25189", "dirty": 0}}
    assert cp.git_differences(want, have) == []


def test_a_moved_dirty_or_missing_pack_is_reported():
    want = cp.host_git_nodes(SNAP_GIT)["primary"]
    have = {"ComfyUI-Impact-Subpack": {"url": "https://example.invalid/fork/ComfyUI-Impact-Subpack",
                                       "head": "0" * 40, "dirty": 2}}
    got = cp.git_differences(want, have)
    assert any("origin is" in d for d in got) and any("declared 50c7b71a6a22" in d for d in got)
    assert any("2 uncommitted" in d for d in got)
    assert "ComfyUI-ComfyEnhancedMultiRegion: not there" in got


def test_a_disabled_pack_is_not_checked():
    want = {"https://github.com/x/Pack": {"disabled": True, "hash": "a" * 40}}
    assert cp.git_differences(want, {}) == []


def test_a_hosts_source_checkout_moves_only_when_clean_and_behind(tmp_path):
    """kura-ops #265: ~/kura-comfy follows the pin by fast-forward; dirty, off main or diverged is reported, not touched"""
    import subprocess as sp
    home = tmp_path / "home"; d = home / "kura-comfy"; d.mkdir(parents=True)
    g = lambda *a: sp.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@e", *a], check=True,
                          capture_output=True, text=True).stdout.strip()
    g("init", "-q", "-b", "main"); (d / "f").write_text("1"); g("add", "f"); g("commit", "-qm", "a")
    old = g("rev-parse", "HEAD"); (d / "f").write_text("2"); g("commit", "-qam", "b"); new = g("rev-parse", "HEAD")
    g("reset", "-q", "--hard", old)
    sh = lambda pin: sp.run(["sh", "-c", cp.SOURCE_SH, "x", pin], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True).stdout.strip()
    (d / "notes.md").write_text("lab")
    assert sh(new) == "dirty:1"
    (d / "notes.md").unlink()
    assert sh(new) == "moved" and g("rev-parse", "HEAD") == new
    assert sh(new) == "at_pin"
    assert sh(old) == "not_ff"
    g("checkout", "-q", "-b", "side")
    assert sh(new) == "not_main:side"
    assert sp.run(["sh", "-c", cp.SOURCE_SH, "x", new], env={"HOME": str(tmp_path / "nobody"), "PATH": "/usr/bin:/bin"},
                  capture_output=True, text=True).stdout.strip() == "none"


def test_targets_read_the_declaration_and_the_live_script_runs_alone(tmp_path, monkeypatch):
    """12-06 01:48: #192 put the declaration import inside LIVE_SCRIPT (the text sent to each host) instead of the
    module, so targets() raised NameError and the script would have failed on every host; no test ran either."""
    import json, subprocess, sys
    from scripts import comfy_place
    decl = tmp_path / "nodes.json"
    decl.write_text(json.dumps({"nodes": {"a": {"home": "/h", "comfy": {"dir": "/h/C", "restart": "next"}}, "b": {"home": "/x"}}}))
    monkeypatch.setenv("KURA_NODES_DECLARATION", str(decl))
    assert comfy_place.targets() == {"a": {"dir": "/h/C", "restart": "next", "home": "/h"}}
    (tmp_path / "c" / "n").mkdir(parents=True); (tmp_path / "c" / "n" / "f.py").write_text("x")
    out = subprocess.run([sys.executable, "-I", "-c", comfy_place.LIVE_SCRIPT, str(tmp_path / "c"), "n"],
                         capture_output=True, text=True, check=True).stdout
    assert list(json.loads(out)) == ["n/f.py"]


def test_python_packages_are_compared_with_the_declared_list():
    """#55 (c): the declared freeze against the node's; names are normalized, the python line counts too."""
    from scripts import comfy_place
    declared = "# python 3.12.3\n# frozen …\nNumPy==1.26.4\ntorch @ http://x/torch-2.9.whl\nsafetensors==0.4.5\n"
    live = "Python 3.12.3\nnumpy==1.26.4\ntorch @ http://x/torch-2.9.whl\nsafetensors==0.5.0\nextra_pkg==1\n"
    assert comfy_place.python_differences(declared, declared) == []
    assert comfy_place.python_differences(declared, live) == ["extra-pkg==1: not declared",
                                                              "safetensors==0.5.0 (declared ==0.4.5)"]
    assert comfy_place.python_differences(declared, "Python 3.14.4\n")[0] == "python 3.14.4 (declared 3.12.3)"


def test_apply_renames_whole_files_into_place_and_leaves_no_staging(tmp_path):
    """12-06 13:15: a ComfyUI read bases.json while tar wrote it. Files now land by rename: the live inode is replaced, never
    written into, and the staging folder is gone afterwards."""
    import os
    tree = tmp_path / "tree"
    (tree / "overlay/custom_nodes/preset_auto").mkdir(parents=True)
    (tree / "overlay/custom_nodes/preset_auto/bases.json").write_text('{"new": 1}')
    (tree / "overlay/custom_nodes/preset_auto/sub dir").mkdir()
    (tree / "overlay/custom_nodes/preset_auto/sub dir/a b.txt").write_text("x")
    root = tmp_path / "live"
    (root / "custom_nodes/preset_auto").mkdir(parents=True)
    live = root / "custom_nodes/preset_auto/bases.json"
    live.write_text('{"old": 1}')
    reader = open(live)                      # a ComfyUI holding the old file open keeps reading the old file whole
    before = os.stat(live).st_ino
    cp.apply("primary", str(root), tree, {}, {"write": ["custom_nodes/preset_auto/bases.json",
                                                    "custom_nodes/preset_auto/sub dir/a b.txt"], "delete": []}, "")
    assert live.read_text() == '{"new": 1}' and os.stat(live).st_ino != before
    assert reader.read() == '{"old": 1}'
    reader.close()
    assert (root / "custom_nodes/preset_auto/sub dir/a b.txt").read_text() == "x"
    assert not list(root.glob(".kura-place.*"))


def test_loras_are_red_only_when_retired_or_trained_without_a_use_ruling():
    """#332: (a) the newest ruling retires it, (b) Kura trained it and nothing allows it; LoRAs from outside are not judged."""
    files = ["fisting-anima-v1.safetensors", "sub/footjob-anima-v1.safetensors", "Jessie.safetensors",
             "spread-ass-anima-v1.safetensors", "AM_Judy_Hopps.safetensors"]
    verdict = {"footjob-anima-v1": "use", "Jessie": "retire", "spread-ass-anima-v1": "retire"}
    trained = {"fisting-anima-v1", "footjob-anima-v1", "spread-ass-anima-v1"}
    rows = cp.lora_findings(files, verdict, trained)
    assert [(r["name"], r["state"]) for r in rows] == [
        ("Jessie.safetensors", "retired_present"), ("fisting-anima-v1.safetensors", "undeclared"),
        ("spread-ass-anima-v1.safetensors", "retired_present")]
    assert all(r["kind"] == "lora" and r["observed"] == "present" for r in rows)


def test_a_check_copy_counts_only_after_its_job_ends(tmp_path):
    """kuralead 12-06: _unapproved/ copies are not counted while the check job that names them runs; left after, red."""
    q = tmp_path / "queue"; (q / "run").mkdir(parents=True); (q / "pending").mkdir()
    (q / "pending/156-defecation-v3.sh").write_text("# gate: defecation-anima-v3 x 1 abc\nstagecheck defecation-anima-v3\n")
    (q / "run/156-defecation-v3.running").write_text("")
    files = ["_unapproved/eval/defecation-anima-v3.safetensors", "_unapproved/eval/defecation-anima-v2.safetensors"]
    trained = {"defecation-anima-v2", "defecation-anima-v3"}
    running = cp.lora_jobs_in_flight(q)
    assert [r["name"] for r in cp.lora_findings(files, {}, trained, running)] == ["_unapproved/eval/defecation-anima-v2.safetensors"]
    (q / "run/156-defecation-v3.running").unlink()
    assert len(cp.lora_findings(files, {}, trained, cp.lora_jobs_in_flight(q))) == 2
