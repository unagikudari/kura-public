#!/usr/bin/env python3
# Description: kura-comfy's preset regression on a CPU node: when the comfy pin changes, run the old and new pins over the
#              owner's corpus and the invariants on the new one, and say the result in a kura-status/1 file
# Kind: oneshot (push: kura-comfy-regress-push.timer on the canonical node; run: kura-oneshot-comfy-regress.timer on
#       the nodes whose repo_units name it)
# Effects: push: reads ~/kura-comfy and the corpus host, writes a kura-comfy bundle and the corpus onto each regress
#          node over ssh; run: writes only under ~/.local/share/kura-comfy-regress and the status file
# Runs-on: push on the canonical node (primary); run on the Steam Deck
"""kura-ops #17 (owner 12-04 via kuralead: a check that may take its time is worth running on the Deck; kura-cc-comfy 12-05
chose the part that needs no GPU). The Deck cannot reach the canonical node or nodeb (it is a "delivery": "push" node),
so the canonical node brings it what it lacks, the way scripts/checkout_lag.py brings it kura:

  push   (canonical) for every node whose repo_units name kura-oneshot-comfy-regress.service: a bundle of ~/kura-comfy
         when the pin is not yet delivered, and the corpus (the owner's real settings — data, never in git; kura-cc-comfy
         collects it on --corpus HOST:DIR) when it changed. Writes ~/.local/state/kura/status/kura-comfy-regress-push.json.
  run    (the node) when the pin in release/placed_sources.json differs from the last one regressed here:
         tools/regress/run.py of the NEW pin over the old and the new preset_auto, tools/regress/diff.py, then
         tools/invariants/check.py on the new pin. ComfyUI is a shallow clone of the public repository at COMFYUI_TAG
         (only folder_paths and comfy.options are used, no model is loaded: PA_CPU=1) with its own venv built from that
         tag's requirements (the tagger venv lacks most of them; the build is logged, never silent).
         Result: ~/.local/state/kura/status/kura-comfy-regress.json, owner_lane trainer-cc-kura-comfy — Review pushes an
         `error` (a case differs, a run errors, an invariant fails) to that lane (kawalead 12-05).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tagger import status_file  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.node_declaration import path as declaration_path  # noqa: E402  (the delivered copy, #192)

HOME = Path.home()
UNIT = "kura-oneshot-comfy-regress.service"
DATA = HOME / ".local/share/kura-comfy-regress"
PUSHED = HOME / ".local/state/kura/comfy-regress-push"       # what the canonical node put here
STATE = HOME / ".local/state/kura/comfy-regress.json"
PUSH_STATE = HOME / ".local/state/kura/comfy-regress-push-sent.json"
#: the ComfyUI kura-cc-comfy measured the regression on (trainer, 0 of 2493 on 12-05); a newer tag is a deliberate change
COMFYUI_TAG = os.environ.get("KURA_COMFY_REGRESS_COMFYUI", "v0.44.0")
COMFYUI_URL = "https://github.com/comfyanonymous/ComfyUI"
#: the UI and docs packages, and the section ComfyUI itself calls non-essential, are never imported by the harness
REQ_SKIP = re.compile(r"^(comfyui-frontend-package|comfyui-workflow-templates|comfyui-embedded-docs)\b")
OWNER_LANE = "trainer-cc-kura-comfy"
CORPUS_FILES = ("owner_nodes.json", "cmp_cases.json", "chosen_cases.json", "owner-template.json")
#: preset_auto offers a preset only when its LoRA file is in ComfyUI's `loras` list; the harness never loads one, so the
#: node gets the NAMES (one relative path a line) and empty placeholder files — without them 2308 of 2493 cases were
#: refused on the Deck's first trial (12-05) and the regression compared next to nothing
LORA_NAMES = "lora-names.txt"
LORA_SUFFIXES = (".safetensors", ".pt", ".ckpt", ".bin", ".pth", ".sft")
KEEP_RUNS = 5
DIFFER_IDS = 20


def log(msg: str) -> None:
    print(f"comfy-regress: {msg}", flush=True)


def nodes() -> dict:
    return json.loads(declaration_path().read_text())["nodes"]


def regress_nodes(declared: dict) -> dict:
    """The nodes that run the regression: their repo_units name the oneshot."""
    return {h: n for h, n in declared.items() if UNIT in n.get("repo_units", [])}


def pin_at(rev: str | None = None) -> dict:
    """The comfy pin in release/placed_sources.json, now (rev None) or at a kura commit."""
    if rev is None:
        text = (REPO / "release/placed_sources.json").read_text()
    else:
        text = subprocess.run(["git", "-C", str(REPO), "show", f"{rev}:release/placed_sources.json"],
                              capture_output=True, text=True, check=True).stdout
    return json.loads(text)["placed"]["comfy"]


def previous_pin(current: str) -> dict | None:
    """The last comfy pin before `current` in kura's history (the first run on a node has no regressed pin yet)."""
    revs = subprocess.run(["git", "-C", str(REPO), "log", "--format=%H", "--", "release/placed_sources.json"],
                          capture_output=True, text=True).stdout.split()
    for rev in revs:
        try:
            p = pin_at(rev)
        except (subprocess.CalledProcessError, KeyError, json.JSONDecodeError):
            continue
        if p["commit"] != current:
            return p
    return None


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    os.replace(tmp, path)


def status(state: str, detail: str, unit: str = "kura-comfy-regress", **extra) -> None:
    # status_file writes a same-state change at most every 30 s (the tagger's loop); here every step is news
    status_file._by_unit.pop(unit, None)
    status_file.write(state, detail=detail, unit_name=unit, app="kura-comfy-regress", project="kura", **extra)


# ---------------------------------------------------------------------------------------------------------- push --

def ssh(host: str, cmd: str, *, input: bytes | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, cmd],
                          input=input, capture_output=True, timeout=timeout)


def corpus_digest(directory: Path) -> str:
    h = hashlib.sha256()
    for name in (*CORPUS_FILES, LORA_NAMES):
        p = directory / name
        h.update(name.encode() + b"\0" + (p.read_bytes() if p.exists() else b"-") + b"\0")
    return h.hexdigest()


def fetch_corpus(source: str, cache: Path) -> None:
    """HOST:DIR → cache, the four corpus files only (the collection directory holds work files too)."""
    host, _, directory = source.partition(":")
    cache.mkdir(parents=True, exist_ok=True)
    names = " ".join(CORPUS_FILES)
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
                        f"cd {directory} && tar -c --ignore-failed-read {names} 2>/dev/null"],
                       capture_output=True, timeout=300)
    if r.returncode not in (0, 2) or not r.stdout:
        raise RuntimeError(f"corpus: {source} gave nothing (rc {r.returncode})")
    new = cache.with_name(cache.name + ".new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir()
    subprocess.run(["tar", "-x", "-C", str(new)], input=r.stdout, check=True)
    shutil.rmtree(cache, ignore_errors=True)
    new.rename(cache)


def fetch_lora_names(source: str, cache: Path) -> int:
    """HOST:DIR (a ComfyUI models/loras) → cache/lora-names.txt, the relative paths of its model files."""
    host, _, directory = source.partition(":")
    find = (f"cd {directory} && find -L . -type f \\( " + " -o ".join(f"-name '*{s}'" for s in LORA_SUFFIXES)
            + " \\) -printf '%P\\n'")
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, find],
                       capture_output=True, text=True, timeout=120)
    names = sorted({n for n in r.stdout.splitlines() if n and ".." not in n.split("/")})
    if r.returncode or not names:
        raise RuntimeError(f"lora names: {source} gave none (rc {r.returncode})")
    (cache / LORA_NAMES).write_text("\n".join(names) + "\n")
    return len(names)


def push(args) -> int:
    targets = regress_nodes(nodes())
    pin = pin_at()
    source = HOME / "kura-comfy"
    sent = load(PUSH_STATE)
    problems, done = [], []
    have = subprocess.run(["git", "-C", str(source), "cat-file", "-e", f"{pin['commit']}^{{commit}}"]).returncode == 0
    if not have:
        subprocess.run(["git", "-C", str(source), "fetch", "-q", "origin"], check=False)
        have = subprocess.run(["git", "-C", str(source), "cat-file", "-e", f"{pin['commit']}^{{commit}}"]).returncode == 0
    cache = HOME / ".cache/kura-comfy-regress/corpus"
    try:
        from node_reach import away
    except ImportError:
        from scripts.node_reach import away
    absent = []                       # carried or off (owner 12-06): said, not a problem; tried again next run
    try:
        fetch_corpus(args.corpus, cache)
        fetch_lora_names(args.loras, cache)
        digest = corpus_digest(cache)
    except (RuntimeError, subprocess.SubprocessError, OSError) as e:
        source = args.corpus.partition(":")[0]
        if away(source):
            absent.append(f"{source} (corpus source)")
        else:
            problems.append(str(e)[:200])
        digest = None
    for host, node in sorted(targets.items()):
        mine = sent.setdefault(host, {})
        remote = f"{node['home']}/.local/state/kura/comfy-regress-push"
        try:
            if have and mine.get("pin") != pin["commit"]:
                bundle = HOME / ".cache/kura-comfy-regress/kura-comfy.bundle"
                bundle.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["git", "-C", str(source), "bundle", "create", "-q", str(bundle), "--all"], check=True)
                r = ssh(host, f"mkdir -p {remote} && cat > {remote}/kura-comfy.bundle.partial && "
                              f"mv {remote}/kura-comfy.bundle.partial {remote}/kura-comfy.bundle",
                        input=bundle.read_bytes())
                if r.returncode:
                    raise RuntimeError(f"bundle: rc {r.returncode}")
                mine["pin"] = pin["commit"]
                done.append(f"{host} kura-comfy {pin['version']}")
            if digest and mine.get("corpus") != digest:
                tar = subprocess.run(["tar", "-c", "-C", str(cache), *(f for f in (*CORPUS_FILES, LORA_NAMES)
                                                                         if (cache / f).exists())], capture_output=True,
                                     check=True).stdout
                d = f"{node['home']}/.local/share/kura-comfy-regress"
                r = ssh(host, f"mkdir -p {d} && rm -rf {d}/corpus.new && mkdir {d}/corpus.new && "
                              f"tar -x -C {d}/corpus.new && rm -rf {d}/corpus && mv {d}/corpus.new {d}/corpus",
                        input=tar, timeout=600)
                if r.returncode:
                    raise RuntimeError(f"corpus: rc {r.returncode}")
                mine["corpus"] = digest
                done.append(f"{host} corpus")
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            if away(host):
                absent.append(host)
            else:
                problems.append(f"{host}: {str(e)[:160]}")
    save(PUSH_STATE, sent)
    if not have:
        problems.append(f"~/kura-comfy lacks the pin {pin['commit'][:12]}")
    detail = "; ".join(problems) if problems else (", ".join(done) + " delivered" if done else
                                                   f"up to date ({', '.join(sorted(targets))}): kura-comfy {pin['version']} and the corpus")
    if absent:
        detail += f"; away now, next run tries again: {', '.join(absent)}"
    log(detail)
    status("error" if problems else "idle", detail, unit="kura-comfy-regress-push", owner_lane=args.owner_lane)
    return 1 if problems else 0


# ----------------------------------------------------------------------------------------------------------- run --

def git(*a: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--git-dir", str(DATA / "kura-comfy.git"), *a], capture_output=True, text=True, **kw)


def receive() -> None:
    """Take what the canonical node pushed into a bare repository here (refs/pushed/*; fetch only adds objects)."""
    bare = DATA / "kura-comfy.git"
    if not bare.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    bundle = PUSHED / "kura-comfy.bundle"
    if bundle.exists() and git("bundle", "verify", "-q", str(bundle)).returncode == 0:
        git("fetch", "-q", str(bundle), "+refs/*:refs/pushed/*", check=True)


def has(commit: str) -> bool:
    return git("cat-file", "-e", f"{commit}^{{commit}}").returncode == 0


def tree(commit: str) -> Path:
    """The pin as plain files (no worktree: nothing here is ever committed); invariants read declare/ too."""
    out = DATA / "trees" / commit[:12]
    if not (out / "overlay").exists() or not (out / "declare").exists():
        tmp = out.with_name(out.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        archive = subprocess.run(["git", "--git-dir", str(DATA / "kura-comfy.git"), "archive", commit],
                                 capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(tmp)], input=archive, check=True)
        shutil.rmtree(out, ignore_errors=True)
        tmp.rename(out)
    return out


def comfyui() -> Path:
    root = DATA / "ComfyUI"
    tag = subprocess.run(["git", "-C", str(root), "describe", "--tags", "--exact-match"], capture_output=True,
                         text=True).stdout.strip() if root.exists() else ""
    if tag != COMFYUI_TAG:
        log(f"ComfyUI {tag or '(none)'} → {COMFYUI_TAG}: shallow clone of {COMFYUI_URL}")
        tmp = DATA / "ComfyUI.new"
        shutil.rmtree(tmp, ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", COMFYUI_TAG, COMFYUI_URL, str(tmp)],
                       check=True, timeout=900)
        shutil.rmtree(root, ignore_errors=True)
        tmp.rename(root)
    return root


def lora_placeholders(root: Path, names_file: Path) -> int:
    """Empty files named like the delivered LoRAs under ComfyUI/models/loras (this clone's only models); stale ones go."""
    loras = root / "models/loras"
    want = {n for n in names_file.read_text().splitlines() if n and ".." not in n.split("/") and not n.startswith("/")}
    loras.mkdir(parents=True, exist_ok=True)
    for p in loras.rglob("*"):
        if p.is_file() and p.relative_to(loras).as_posix() not in want and p.suffix in LORA_SUFFIXES:
            p.unlink()
    for n in want:
        q = loras / n
        if not q.exists():
            q.parent.mkdir(parents=True, exist_ok=True)
            q.touch()
    return len(want)


def requirements(root: Path) -> list[str]:
    out = []
    for line in (root / "requirements.txt").read_text().splitlines():
        line = line.strip()
        if line.startswith("#non essential"):
            break
        if line and not line.startswith("#") and not REQ_SKIP.match(line):
            out.append(line)
    return out


def venv(root: Path) -> Path:
    """A venv for this ComfyUI tag (CPU torch); rebuilt only when the requirements change."""
    env = DATA / "venv"
    py = env / "bin/python"
    reqs = requirements(root)
    want = hashlib.sha256(("\n".join(reqs) + COMFYUI_TAG).encode()).hexdigest()
    stamp = env / "kura-requirements.sha256"
    if py.exists() and stamp.exists() and stamp.read_text().strip() == want:
        return py
    uv = shutil.which("uv") or str(HOME / ".local/bin/uv")
    log(f"building {env} for ComfyUI {COMFYUI_TAG} ({len(reqs)} requirements, CPU torch) with {uv}")
    shutil.rmtree(env, ignore_errors=True)
    subprocess.run([uv, "venv", "-q", "--python", "3.13", str(env)], check=True)
    base = [uv, "pip", "install", "-q", "--python", str(py)]
    subprocess.run([*base, "--index-url", "https://download.pytorch.org/whl/cpu", "torch", "torchvision"],
                   check=True, timeout=3600)
    subprocess.run([*base, *reqs], check=True, timeout=3600)
    stamp.write_text(want + "\n")
    return py


def summary_of(diff_out: str) -> tuple[dict, list[str]]:
    """diff.py's last line and the ids of the cases it printed."""
    ids = [line[3:].strip() for line in diff_out.splitlines() if line.startswith("## ")]
    m = re.search(r"(\d+) of (\d+) cases differ; (\d+) A errors, (\d+) B errors, (\d+) A refused, (\d+) B refused",
                  diff_out)
    if not m:
        raise ValueError("diff.py printed no summary")
    keys = ("differ", "total", "a_errors", "b_errors", "a_refused", "b_refused")
    return dict(zip(keys, map(int, m.groups()))), ids[:DIFFER_IDS]


def verdict(s: dict, invariants_ok: bool) -> str:
    return "error" if s["differ"] or s["b_errors"] > s["a_errors"] or not invariants_ok else "idle"


def prune(runs: Path) -> None:
    done = sorted((p for p in runs.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    for p in done[:-KEEP_RUNS]:
        shutil.rmtree(p, ignore_errors=True)


def run(args) -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    new = pin_at()
    last = load(STATE)
    if last.get("to") == new["commit"] and not args.force:
        return 0                                   # nothing changed: the status keeps the last result
    if args.against:
        old = {"commit": args.against, "version": args.against[:12]}
    elif last.get("to"):
        old = {"commit": last["to"], "version": last.get("to_version", last["to"][:12])}
    else:
        old = previous_pin(new["commit"])
    if not old:
        status("error", f"no earlier comfy pin than {new['version']} to compare with", owner_lane=OWNER_LANE)
        return 1
    label = f"pin {old['version']}→{new['version']}"
    receive()
    missing = [p["version"] for p in (old, new) if not has(p["commit"])]
    if missing:
        status("waiting", f"{label}: kura-comfy {', '.join(missing)} not delivered yet (the canonical node pushes it)",
               wait_reason="delivery", owner_lane=OWNER_LANE)
        return 0
    corpus = DATA / "corpus"
    if not all((corpus / f).exists() for f in ("owner_nodes.json", "owner-template.json")):
        status("waiting", f"{label}: the corpus is not delivered yet", wait_reason="delivery", owner_lane=OWNER_LANE)
        return 0
    status("working", f"{label}: preparing", owner_lane=OWNER_LANE)
    try:
        root = comfyui()
        if not (corpus / LORA_NAMES).exists():
            status("waiting", f"{label}: the LoRA names are not delivered yet", wait_reason="delivery",
                   owner_lane=OWNER_LANE)
            return 0
        lora_placeholders(root, corpus / LORA_NAMES)
        py = venv(root)
        a, b = tree(old["commit"]) / "overlay", tree(new["commit"]) / "overlay"
    except (subprocess.SubprocessError, OSError) as e:
        status("error", f"{label}: preparing failed: {str(e)[:200]}", owner_lane=OWNER_LANE)
        return 1
    out = DATA / "runs" / f"{old['commit'][:8]}-{new['commit'][:8]}"
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "COMFY_ROOT": str(root), "PA_CPU": "1", "REGRESS_CORPUS": str(corpus),
           "NP": os.environ.get("NP", "2"), "COMFY_PY": str(py)}
    harness = b / "tools/regress"
    started = time.time()
    for side, overlay in (("a", a), ("b", b)):
        status("working", f"{label}: run {side.upper()} ({overlay.parent.name})", owner_lane=OWNER_LANE)
        r = subprocess.run([str(py), str(harness / "run.py"), str(overlay / "custom_nodes/preset_auto"),
                            str(out / f"{side}.jsonl")], env={**env, "PA_WILD": str(overlay / "custom_wildcards")},
                           capture_output=True, text=True)
        (out / f"{side}.log").write_text(r.stdout + r.stderr)
        if r.returncode or not (out / f"{side}.jsonl").exists():
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
            status("error", f"{label}: run {side.upper()} failed: {tail[0][:200]}", owner_lane=OWNER_LANE,
                   **{"from": old["version"], "to": new["version"]})
            return 1
    d = subprocess.run([str(py), str(harness / "diff.py"), str(out / "a.jsonl"), str(out / "b.jsonl"),
                        str(DIFFER_IDS)], capture_output=True, text=True)
    (out / "diff.txt").write_text(d.stdout + d.stderr)
    inv = subprocess.run([str(py), str(b / "tools/invariants/check.py"), str(b / "custom_nodes/preset_auto"),
                          "--comfy", str(root)], env={**env, "PA_WILD": str(b / "custom_wildcards")},
                         capture_output=True, text=True)
    (out / "invariants.txt").write_text(inv.stdout + inv.stderr)
    try:
        s, ids = summary_of(d.stdout)
    except ValueError as e:
        status("error", f"{label}: {e}", owner_lane=OWNER_LANE)
        return 1
    inv_line = ((inv.stdout + inv.stderr).strip().splitlines() or ["(no output)"])[-1][:160]
    detail = (f"{label}: {s['differ']} of {s['total']} differ · errors {s['a_errors']}/{s['b_errors']} · "
              f"refused {s['a_refused']}/{s['b_refused']} · invariants {'OK' if inv.returncode == 0 else inv_line}")
    state = verdict(s, inv.returncode == 0)
    status(state, detail, owner_lane=OWNER_LANE, differ_ids=ids or None, at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           runs=str(out), **{"from": old["version"], "to": new["version"]})
    log(f"{detail} ({int(time.time() - started)} s) → {state}")
    if not args.against:
        save(STATE, {"to": new["commit"], "to_version": new["version"], "from": old["commit"], "state": state,
                     "detail": detail})
    prune(DATA / "runs")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push", help="canonical node: deliver kura-comfy and the corpus to the regress nodes")
    p.add_argument("--corpus", required=True, help="HOST:DIR where kura-cc-comfy collects the corpus")
    p.add_argument("--loras", required=True, help="HOST:DIR of the ComfyUI models/loras whose file names the node mirrors")
    p.add_argument("--owner-lane", default=None, help="Review lane a failed delivery goes to")
    r = sub.add_parser("run", help="regress node: regress a changed pin")
    r.add_argument("--force", action="store_true", help="run even when this pin was regressed already")
    r.add_argument("--against", help="compare with this kura-comfy commit instead (a test; the state is not kept)")
    args = ap.parse_args()
    return push(args) if args.cmd == "push" else run(args)


if __name__ == "__main__":
    sys.exit(main())
