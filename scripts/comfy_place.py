#!/usr/bin/env python3
# Description: place the pinned kura-comfy (ComfyUI preset system) into each node's ComfyUI from Git
# Kind: oneshot (kura-comfy-place.timer on primary)
# Effects: dry run: read-only on the nodes, writes the status file; --apply: writes declared files into each node's
#          ComfyUI (custom nodes, preset wildcards), deletes only what the declaration dropped, never what it does not know
# Runs-on: primary (reaches trainer and desk over ssh, like comfy-preset-sync did)
"""kura-comfy is the source of truth for the ComfyUI preset system (kuralead 2026-12-05, #59: Git first, live second).
release/placed_sources.json pins it (a repository the core does not compose — kura-comfy has no extension manifest);
tagger/deploy/nodes.json says where each node's ComfyUI is ("comfy": {"dir", "restart"}).

Per node, three views of every managed file: the pin (declared), the node (live), and what this script last placed
there (~/.local/state/kura-comfy-place/<node>.json). Only these change a node:
* a declared file whose live copy is still what was last placed, or that this script never placed there before, is
  written (on a node's first run, a missing file is written only with --write-missing: it may be one the owner deleted);
* a file the pin dropped is deleted only if its live copy is still what was last placed (a declared removal);
Everything else stops the node and is reported, nothing written there (kuralead: never erase the owner's changes):
* a declared file that was placed and is now gone from the node (deleted live — on desk, the owner): the owner's
  deletion is the right side (kuralead 2026-12-05) — it is never written back; add it to kura-comfy's
  declare/removed.json or drop it from the declaration, then the node places again;
* a file kura-comfy's declare/removed.json lists (what the owner removed for good, owner 2026-12-05 「根本的に削除して」)
  is never written; a live copy is reported as removed_present (taking it away is a node deletion: list, kuralead, archive);
* a live file that differs from both the pin and the last placement (written live by someone — intake, a release
  connect, the owner's UI) — commit it to kura-comfy, then it places;
* a live file inside a managed directory that neither the pin nor the last placement knows is reported as extra.
The first run has no last placement: every live file that differs from the pin is a difference to settle first.
LoRAs (#332, kuralead 2026-12-06): models/loras is compared with Kura's rulings, nothing is moved. Red rows
(kind=lora) for (a) a file whose newest lora_use/lora_retire ruling is a retirement, and (b) a file named like a LoRA
Kura trained (lora_asset origin=trained) with no current lora_use. LoRAs from outside are not judged here (#376).
A changed .py takes effect at that ComfyUI's next restart; desk's restart is the owner-safe one (queue empty), asked
for through comfy-desk-restart's pending file.
    comfy_place.py            report only (kura-comfy-place.service runs --apply since 2026-12-05)
    comfy_place.py --apply    place where a node has no differences
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from api.node_declaration import path as declaration_path  # noqa: E402  (the delivered copy, #192)
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
MANIFESTS = STATE / "kura-comfy-place"
STATUS = STATE / "kura" / "status" / "kura-comfy-place.json"
WILDCARDS = "custom_nodes/ComfyUI-Impact-Pack/custom_wildcards"
SKIP = re.compile(r"(^|/)(__pycache__)(/|$)|\.bak[^/]*$|\.pyc$")
LIVE_SCRIPT = r"""
import hashlib, json, os, sys
root, dirs = sys.argv[1], sys.argv[2:]
out = {}
for d in dirs:
    base = os.path.join(root, d)
    for dp, dn, fn in os.walk(base):
        dn[:] = [x for x in dn if x != "__pycache__"]
        for f in fn:
            p = os.path.join(dp, f)
            if os.path.islink(p) or ".bak" in f or f.endswith(".pyc"):
                continue
            with open(p, "rb") as h:
                out[os.path.relpath(p, root)] = hashlib.sha256(h.read()).hexdigest()
print(json.dumps(out))
"""


def pin() -> dict:
    return json.loads((REPO / "release/placed_sources.json").read_text())["placed"]["comfy"]


def targets() -> dict:
    nodes = json.loads(declaration_path().read_text())["nodes"]
    return {host: dict(n["comfy"], home=n["home"]) for host, n in nodes.items() if n.get("comfy")}


def checkout(commit: str) -> Path:
    """The pinned commit as a detached worktree of ~/kura-comfy (cloned from the pin's repository when missing)."""
    source = Path.home() / "kura-comfy"
    if not (source / ".git").exists():
        subprocess.run(["git", "clone", "-q", pin()["repository"], str(source)], check=True)
    tree = Path.home() / ".cache/kura-extensions" / f"comfy-{commit[:12]}"
    if not tree.exists():
        subprocess.run(["git", "-C", str(source), "fetch", "-q", "origin"], check=True)
        subprocess.run(["git", "-C", str(source), "worktree", "add", "-q", "--detach", str(tree), commit], check=True)
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    if head != commit:
        raise SystemExit(f"comfy-place: {tree} is at {head}, the pin says {commit}")
    return tree


def host_nodes(snap: str) -> dict[str, list[str]]:
    """host_custom_nodes: {host: [node, ...], ...} — custom nodes only some ComfyUI hosts carry (kura-comfy 0.17.8,
    kuralead 12-05: only where they are now)."""
    m = re.search(r"^\s*host_custom_nodes:\s*\{(.*)\}", snap, re.M)
    if not m:
        return {}
    return {h: [n.strip() for n in ns.split(",") if n.strip()]
            for h, ns in re.findall(r"([\w.-]+)\s*:\s*\[(.*?)\]", m.group(1))}


def host_git_nodes(snap: str) -> dict[str, dict[str, dict]]:
    """host_git_custom_nodes: {host: {upstream url: {hash, disabled}}} — upstream packs only one host carries (kura-comfy
    0.18.2, kura-ops #55: kuralead's rule, a pack in use is declared, not archived). Same shape as git_custom_nodes."""
    import yaml
    doc = yaml.safe_load(snap) or {}
    return (doc.get("custom_nodes") or {}).get("host_git_custom_nodes") or {}


#: Check only (kura-cc-comfy 12-05: until comfy_place reads it, leave primary's two as they are): a declared pack must be
#: a git checkout of that upstream at that commit with nothing uncommitted. A difference stops the node and is
#: reported; nothing clones, checks out or deletes here — the owner or kura-cc-comfy settles it.
GIT_STATE = r"""
import json, os, subprocess, sys
root, names = sys.argv[1], sys.argv[2:]
out = {}
for n in names:
    d = os.path.join(root, "custom_nodes", n)
    if not os.path.isdir(d):
        out[n] = None; continue
    g = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True).stdout.strip()
    out[n] = {"url": g("remote", "get-url", "origin"), "head": g("rev-parse", "HEAD"),
              "dirty": len([l for l in g("status", "--porcelain").splitlines() if l.strip()])}
print(json.dumps(out))
"""


def _norm(url: str) -> str:
    url = url.strip().rstrip("/")
    return url[:-4] if url.endswith(".git") else url


def pack_dir(url: str) -> str:
    return _norm(url).rsplit("/", 1)[-1]


def git_differences(want: dict[str, dict], have: dict[str, dict | None]) -> list[str]:
    """What differs between the declared packs ({url: {hash, disabled}}) and the host's checkouts ({dir: state})."""
    out = []
    for url, spec in sorted(want.items()):
        n = pack_dir(url)
        if (spec or {}).get("disabled"):
            continue
        h = have.get(n)
        if h is None:
            out.append(f"{n}: not there")
            continue
        if _norm(h.get("url") or "") != _norm(url):
            out.append(f"{n}: origin is {h.get('url') or '(none)'}, declared {url}")
        if h.get("head") != spec.get("hash"):
            out.append(f"{n}: at {(h.get('head') or '?')[:12]}, declared {str(spec.get('hash'))[:12]}")
        if h.get("dirty"):
            out.append(f"{n}: {h['dirty']} uncommitted changes")
    return out


#: #55 (c) (kuralead 12-06: fix today's versions before changing any): the python packages each node's ComfyUI runs on
#: are declared in kura-comfy declare/python/<host>.txt (first line "# python X.Y.Z", then a freeze). The node's
#: comfy entry says where they live: {"venv": dir} or {"image": docker image}. A difference is reported, never fixed.
PY_FREEZE_SH = r"""
set -u
kind="$1"; where="$2"
if [ "$kind" = image ]; then exec docker run --rm --entrypoint sh "$where" -c 'python3 -V; python3 -m pip freeze 2>/dev/null'; fi
P="$where/bin/python"
"$P" -V
for u in uv "$HOME/.local/bin/uv"; do command -v "$u" >/dev/null 2>&1 && exec "$u" pip freeze --python "$P"; done
exec "$P" -m pip freeze
"""


def parse_freeze(text: str) -> tuple[str | None, dict[str, str]]:
    """(python version, {normalized name: '==1.2' or '@ url'}) from a freeze or a declared list."""
    python, pkgs = None, {}
    for line in text.splitlines():
        s = line.strip()
        m = re.fullmatch(r"#?\s*python\s+(\d[\w.+]*)", s, re.I)
        if m:
            python = python or m.group(1)
            continue
        if not s or s.startswith("#"):
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(==.*|@.*)?$", s)
        if m:
            pkgs[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = (m.group(3) or "").replace(" ", "")
    return python, pkgs


def python_differences(declared_text: str, live_text: str) -> list[str]:
    wp, want = parse_freeze(declared_text)
    hp, have = parse_freeze(live_text)
    out = [] if wp == hp else [f"python {hp} (declared {wp})"]
    for n in sorted(set(want) | set(have)):
        if n not in have:
            out.append(f"{n}: missing (declared {want[n]})")
        elif n not in want:
            out.append(f"{n}{have[n]}: not declared")
        elif want[n] != have[n]:
            out.append(f"{n}{have[n]} (declared {want[n]})")
    return out


def python_live(host: str, spec: dict) -> str:
    """The node's freeze. An image is read once per image id (a docker run each quarter hour is waste)."""
    kind, where = ("image", spec["image"]) if "image" in spec else ("venv", spec["venv"])
    cache = None
    if kind == "image":
        r = run(host, ["docker", "image", "inspect", "-f", "{{.Id}}", where])
        if r.returncode != 0:
            raise RuntimeError(f"{host}: no image {where}: {r.stderr.decode()[:200]}")
        cache = MANIFESTS / f"python-{host}-{r.stdout.decode().strip().replace(':', '-')}.txt"
        if cache.exists():
            return cache.read_text()
    r = run(host, ["sh", "-c", PY_FREEZE_SH, "sh", kind, where])
    if r.returncode != 0:
        raise RuntimeError(f"{host}: cannot read the python packages ({kind} {where}): {r.stderr.decode()[:200]}")
    if cache:
        cache.write_text(r.stdout.decode())
    return r.stdout.decode()


def git_state(host: str, root: str, names: list[str]) -> dict[str, dict | None]:
    r = run(host, ["python3", "-c", GIT_STATE, root, *names])
    if r.returncode != 0:
        raise RuntimeError(f"{host}: cannot read the git packs in {root}: {r.stderr.decode()[:200]}")
    return json.loads(r.stdout)


#: kura-ops #265 (kura-cc-comfy 12-05): each host's own ~/kura-comfy checkout (primary-cc-2's release.sh runs connect and
#: the invariants from it) stayed at 0.17.2 while the pin moved to 0.19.x. After a place, its main is fast-forwarded
#: to the pin — only when it is on main, clean, and the pin is ahead of it; anything else is left and reported.
SOURCE_SH = r"""
set -u
d="$HOME/kura-comfy"; pin="$1"
[ -d "$d/.git" ] || { echo none; exit 0; }
br=$(git -C "$d" symbolic-ref --short -q HEAD || echo detached)
[ "$br" = main ] || { echo "not_main:$br"; exit 0; }
[ "$(git -C "$d" rev-parse HEAD)" = "$pin" ] && { echo at_pin; exit 0; }
n=$(git -C "$d" status --porcelain | wc -l)
[ "$n" = 0 ] || { echo "dirty:$n"; exit 0; }
git -C "$d" cat-file -e "$pin^{commit}" 2>/dev/null || git -C "$d" fetch -q origin || { echo fetch_failed; exit 0; }
git -C "$d" merge-base --is-ancestor HEAD "$pin" || { echo not_ff; exit 0; }
git -C "$d" merge -q --ff-only "$pin" && echo moved || echo merge_failed
"""


def align_source(host: str, commit: str) -> str:
    """none / at_pin / moved, or why not: not_main:<branch>, dirty:<n>, not_ff, fetch_failed, merge_failed."""
    r = run(host, ["sh", "-c", SOURCE_SH, "comfy-source", commit])
    return (r.stdout.decode().strip() or f"error:{r.stderr.decode()[:80]}") if r.returncode == 0 else \
        f"error:{r.stderr.decode()[:80]}"


def declared(tree: Path, host: str | None = None) -> tuple[dict[str, str], list[str]]:
    """{dest path relative to the ComfyUI dir: sha256} and the managed directories — for every host
    (overlay_custom_nodes) and, given a host, its own (host_custom_nodes)."""
    snap = (tree / "declare/comfyui.snapshot.yaml").read_text()
    m = re.search(r"overlay_custom_nodes:\s*\[(.*?)\]", snap)
    if not m:
        raise SystemExit("comfy-place: declare/comfyui.snapshot.yaml names no overlay_custom_nodes")
    nodes = [n.strip() for n in m.group(1).split(",") if n.strip()]
    nodes += [n for n in host_nodes(snap).get(host, []) if n not in nodes]
    pairs = [(tree / "overlay/custom_nodes" / n, f"custom_nodes/{n}") for n in nodes]
    pairs.append((tree / "overlay/custom_wildcards", WILDCARDS))
    files = {}
    for src, dest in pairs:
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src).as_posix()
            if p.is_file() and not p.is_symlink() and not SKIP.search(rel):
                files[f"{dest}/{rel}"] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files, [dest for _, dest in pairs]


def run(host: str, args: list[str], *, input: bytes | None = None) -> subprocess.CompletedProcess:
    cmd = args if host == "primary" else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
                                      " ".join(shlex.quote(a) for a in args)]
    return subprocess.run(cmd, input=input, capture_output=True, timeout=600)


def live(host: str, root: str, dirs: list[str]) -> dict[str, str]:
    r = run(host, ["python3", "-c", LIVE_SCRIPT, root, *dirs])
    if r.returncode != 0:
        raise RuntimeError(f"{host}: cannot read {root}: {r.stderr.decode()[:200]}")
    return json.loads(r.stdout)


LORA_SCRIPT = r"""
import os, sys
base = os.path.join(sys.argv[1], "models", "loras")
for dp, dn, fn in os.walk(base, followlinks=True):
    for f in fn:
        if f.endswith(".safetensors"):
            print(os.path.relpath(os.path.join(dp, f), base))
"""


def lora_rulings() -> tuple[dict[str, str], set[str]]:
    """({subject: "use" | "retire"} from each subject's newest current lora_use/lora_retire ruling, names Kura trained)."""
    import psycopg2
    from ops.install.node_files import node_file   # the main checkout's api/env, also when run from a worktree
    f = node_file("api/env")
    env = f.read_text() if f.is_file() else ""
    url = os.environ.get("DATABASE_URL") or next(
        (line.split("=", 1)[1].strip() for line in env.splitlines() if line.startswith("DATABASE_URL=")), "")
    with psycopg2.connect(re.sub(r"\+asyncpg", "", url)) as conn, conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT ON (subject_ref) subject_ref, topic FROM public.ruling_current
                       WHERE topic IN ('lora_use', 'lora_retire') AND subject_kind = 'lora'
                       ORDER BY subject_ref, decided_at DESC, id DESC""")
        verdict = {ref: ("use" if topic == "lora_use" else "retire") for ref, topic in cur.fetchall()}
        cur.execute("SELECT name FROM public.lora_asset WHERE origin = 'trained'")
        trained = {r[0] for r in cur.fetchall()}
    return verdict, trained


def lora_jobs_in_flight(queue: Path = Path.home() / "lora-data/queue") -> str:
    """the text of every LoRA job running now (kura-lora's queue: run/<n>.running → pending/<n>.sh; a check unit
    lora-job-<n>-checks… → run/<n>-checks*.sh). A check copy under _unapproved/ that one of them names is not counted."""
    texts = []
    for m in (queue / "run").glob("*.running"):
        f = queue / "pending" / (m.name[: -len(".running")] + ".sh")
        texts.append(f.read_text(errors="ignore") if f.exists() else "")
    r = subprocess.run(["systemctl", "--user", "list-units", "--state=active", "--no-legend", "--plain", "lora-job-*"],
                       capture_output=True, text=True)
    for unit in re.findall(r"^lora-job-(\d+)-checks\S*\.service", r.stdout, re.M):
        texts += [f.read_text(errors="ignore") for f in (queue / "run").glob(f"{unit}-checks*.sh")]
    return "\n".join(texts)


def lora_findings(files: list[str], verdict: dict[str, str], trained: set[str], in_flight: str = "") -> list[dict]:
    """kura-status/1 rows for the LoRA files a node holds that the rulings do not allow (#332). A check copy under
    _unapproved/ is not counted while the job that put it there runs; left after the job, it is red (kuralead 12-06)."""
    out = []
    for rel in sorted(files):
        name = Path(rel).name[: -len(".safetensors")]
        if rel.startswith("_unapproved/") and name in in_flight:
            continue
        v = verdict.get(name)
        if v == "retire":
            out.append({"kind": "lora", "name": rel, "declared": "retired", "observed": "present", "state": "retired_present"})
        elif v != "use" and name in trained:
            out.append({"kind": "lora", "name": rel, "declared": "none", "observed": "present", "state": "undeclared"})
    return out


def plan(decl: dict, now: dict, last: dict, managed: list[str], removed: frozenset = frozenset(),
         write_missing: bool = False) -> dict:
    write, delete, changed, extra, deleted_live, missing, removed_present = [], [], [], [], [], [], []
    for path, sha in sorted(decl.items()):
        have = now.get(path)
        if path in removed or have == sha:
            continue
        if have is None:
            if path in last:
                deleted_live.append(path)        # placed, then deleted on the node: the deletion wins
            elif last or write_missing:
                write.append(path)               # newly declared since the last placement
            else:
                missing.append(path)             # first run: may be one the owner deleted before
        elif have == last.get(path):
            write.append(path)
        else:
            changed.append(path)
    for path, sha in sorted(last.items()):
        if path in decl or path not in now:
            continue
        (delete if now[path] == sha else changed).append(path)
    for path in sorted(now):
        if path in removed:
            removed_present.append(path)
        elif path not in decl and path not in last and any(path.startswith(d + "/") for d in managed):
            extra.append(path)
    return {"write": write, "delete": [d for d in delete if d not in removed], "changed": changed, "extra": extra,
            "deleted_live": deleted_live, "missing": missing, "removed_present": removed_present}


def present(host: str, root: str, paths: list[str]) -> dict[str, str]:
    """{path: "present"} for those of paths (outside the managed dirs: removed LoRA files) that exist on the node"""
    if not paths:
        return {}
    r = run(host, ["python3", "-c", "import json,os,sys; print(json.dumps({p: 'present' for p in sys.argv[2:] "
                   "if os.path.lexists(os.path.join(sys.argv[1], p))}))", root, *paths])
    if r.returncode != 0:
        raise RuntimeError(f"{host}: cannot check removed files: {r.stderr.decode()[:200]}")
    return json.loads(r.stdout)


def removed_paths(tree: Path) -> frozenset:
    """dest paths of what the owner removed for good (kura-comfy declare/removed.json; absent in pins before 0.17.1)"""
    f = tree / "declare/removed.json"
    if not f.exists():
        return frozenset()
    r = json.loads(f.read_text())
    loras = {l["file"] if l["file"].endswith(".safetensors") else l["file"] + ".safetensors" for l in r.get("loras", [])}
    return frozenset({f"{WILDCARDS}/{w}" for w in r.get("wildcards", [])} | {f"models/loras/{l}" for l in loras})


# Unpack into a staging folder inside the ComfyUI root (the same file system), then rename each file over its live path:
# a running ComfyUI reads either the old file or the new one, never a half-written one (12-06 13:15: desk's ComfyUI read
# bases.json while tar was writing it and stopped on a JSONDecodeError). The staging folder is removed whatever happens.
SWAP_SCRIPT = r"""set -euo pipefail
root=$1; s=$(mktemp -d "$root/.kura-place.XXXXXX"); trap 'rm -rf "$s"' EXIT
tar -x -C "$s" -f -
cd "$s"
find . -type f -print0 | while IFS= read -r -d '' f; do f=${f#./}; mkdir -p "$root/$(dirname "$f")"; mv -f "$f" "$root/$f"; done
"""


def apply(host: str, root: str, tree: Path, decl: dict, p: dict, wildcards_src: str) -> None:
    def src_of(path: str) -> Path:
        if path.startswith(WILDCARDS + "/"):
            return tree / "overlay/custom_wildcards" / path[len(WILDCARDS) + 1:]
        return tree / "overlay" / path
    if p["write"]:
        import io, tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for path in p["write"]:
                tar.add(str(src_of(path)), arcname=path)
        r = run(host, ["bash", "-c", SWAP_SCRIPT, "swap", root], input=buf.getvalue())
        if r.returncode != 0:
            raise RuntimeError(f"{host}: writing failed: {r.stderr.decode()[:200]}")
    for path in p["delete"]:
        run(host, ["rm", "-f", "--", f"{root}/{path}"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="place where a node has no differences (default: report)")
    ap.add_argument("--host", action="append", help="only these nodes")
    ap.add_argument("--write-missing", action="store_true",
                    help="on a node's first run, also write declared files it lacks (check first: the owner may have deleted them)")
    a = ap.parse_args(argv)
    pinned = pin()
    tree = checkout(pinned["commit"])
    removed = removed_paths(tree)
    rows, worst, lora_red = [], 0, False
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    try:
        in_flight = lora_jobs_in_flight()
    except OSError:
        in_flight = ""
    try:
        rulings = lora_rulings()
    except Exception as exc:  # the database is down or unreadable: say so, place the files anyway
        rulings = None; lora_error = f"rulings unreadable: {str(exc)[:160]}"; worst = max(worst, 1)
    for host, t in sorted(targets().items()):
        if a.host and host not in a.host:
            continue
        decl, managed = declared(tree, host)
        mf = MANIFESTS / f"{host}.json"
        last = json.loads(mf.read_text())["files"] if mf.exists() else {}
        try:
            now = live(host, t["dir"], managed)
            now.update(present(host, t["dir"], sorted(x for x in removed if not any(x.startswith(d + "/") for d in managed))))
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            try:
                from node_reach import away
            except ImportError:
                from scripts.node_reach import away
            if away(host):                    # carried or off: quiet, not counted, checked again next run (owner 12-06)
                rows.append({"host": host, "state": "away", "detail": "not reachable now; checked again next run"})
                continue
            rows.append({"host": host, "state": "unreachable", "detail": str(exc)[:200]}); worst = max(worst, 1)
            continue
        want = host_git_nodes((tree / "declare/comfyui.snapshot.yaml").read_text()).get(host) or {}
        try:
            git_diff = git_differences(want, git_state(host, t["dir"], sorted({pack_dir(u) for u in want}))) if want else []
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            git_diff = [str(exc)[:200]]
        py_decl = tree / "declare/python" / f"{host}.txt"
        py_diff, py_n = [], 0
        if t.get("python") and py_decl.exists():
            py_n = len(parse_freeze(py_decl.read_text())[1])
            try:
                py_diff = python_differences(py_decl.read_text(), python_live(host, t["python"]))
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                py_diff = [str(exc)[:200]]
        p = plan(decl, now, last, managed, removed, a.write_missing)
        stop = p["changed"] or p["deleted_live"] or p["missing"] or p["removed_present"] or git_diff
        state = ("differs" if p["changed"] else "deleted_live" if p["deleted_live"] else "missing" if p["missing"]
                 else "removed_present" if p["removed_present"] else "git_differs" if git_diff
                 else "python_differs" if py_diff else "extra" if p["extra"] else "ok")
        row = {"host": host, "state": state, "write": len(p["write"]), "delete": len(p["delete"]),
               "changed": p["changed"][:200], "extra": p["extra"][:200],
               "changed_count": len(p["changed"]), "extra_count": len(p["extra"])}
        if want:
            row["git_packs"] = len(want)
        if git_diff:
            row["git_differs"] = git_diff[:50]
        if py_n:
            row["python_packages"] = py_n
        if py_diff:
            row["python_differs"] = py_diff[:50]; worst = max(worst, 2)   # reported; placing files goes on
        for k in ("deleted_live", "missing", "removed_present"):
            if p[k]:
                row[k] = p[k][:200]; row[f"{k}_count"] = len(p[k])
        if stop:
            worst = 2          # stop this node: someone wrote or deleted live, or the owner's removal is still there
        elif a.apply and (p["write"] or p["delete"]):
            apply(host, t["dir"], tree, decl, p, WILDCARDS)
            mf.write_text(json.dumps({"commit": pinned["commit"], "files": decl}, sort_keys=True))
            py = [x for x in p["write"] + p["delete"] if x.endswith(".py")]
            row["placed"] = True
            if py and t.get("restart") == "queue_empty":
                pending = Path.home() / ".local/state/comfy-desk-restart.pending"
                with pending.open("a") as f:
                    f.write(f"{time.strftime('%F %T')} kura-comfy {pinned['version']} node code changed: {len(py)} .py\n")
                row["restart_requested"] = True
        elif a.apply and not mf.exists():
            mf.write_text(json.dumps({"commit": pinned["commit"], "files": decl}, sort_keys=True))
        if a.apply and not stop:
            row["source"] = align_source(host, pinned["commit"])
        if rulings is None:
            row["loras_error"] = lora_error
        else:
            r = run(host, ["python3", "-c", LORA_SCRIPT, t["dir"]])
            if r.returncode != 0:
                row["loras_error"] = f"cannot list models/loras: {r.stderr.decode()[:160]}"; worst = max(worst, 1)
            else:
                found = lora_findings(r.stdout.decode().splitlines(), *rulings, in_flight)
                row["loras"] = [dict(f, host=host) for f in found]; row["loras_count"] = len(found)
                if found:          # red in the status, nothing moved: lora-held/ is a person's call (kuralead 12-06).
                    lora_red = True    # Not the exit code: these stay red until the owner answers, and a unit failed
                                       # every run would hide a node that really stopped placing
        rows.append(row)
        if row.get("loras_count"):
            print(f"  loras not allowed by the rulings: {row['loras_count']} — "
                  + ", ".join(f"{f['name']} ({f['state']})" for f in row["loras"][:8]), flush=True)
        print(f"comfy-place {host}: {state} — write {len(p['write'])}, delete {len(p['delete'])}, "
              f"changed live {len(p['changed'])}, deleted live {len(p['deleted_live'])}, missing {len(p['missing'])}, "
              f"removed present {len(p['removed_present'])}, extra {len(p['extra'])}"
              f"{f', git packs {len(want)} ({len(git_diff)} differ)' if want else ''}"
              f"{f', python {py_n} packages ({len(py_diff)} differ)' if py_n else ''}{'' if a.apply else ' (report only)'}", flush=True)
        for d in git_diff:
            print(f"  git pack: {d}", flush=True)
        for d in py_diff[:20]:
            print(f"  python: {d}", flush=True)
        if row.get("source") not in (None, "none", "at_pin"):
            print(f"  ~/kura-comfy: {row['source']}", flush=True)
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps({"schema": "kura-status/1", "app": "kura-comfy-place",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "version": pinned["version"], "commit": pinned["commit"],
        "mode": "apply" if a.apply else "report", "state": ["ok", "unreachable", "differs"][max(worst, 2 if lora_red else 0)],
        "rows": rows}, ensure_ascii=False, indent=1))
    return worst


if __name__ == "__main__":
    sys.exit(main())
