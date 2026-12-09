#!/usr/bin/env python3
# Description: measure how far each node's kura checkout lags origin/main and write it for the fleet health panel.
# Kind: oneshot (timer, every 10 min on the canonical node)
# Effects: writes ~/.local/state/kura-tagger/checkout-lag.json; read-only on every checkout (ssh git rev-parse);
#          for nodes declared "delivery": "push" (p52), places a bundle of what they lack of origin/main
#          and its declaration in ~/.local/state/kura/canonical-push/ (they take it on their next pull)
# Requires: ssh to each node in tagger/deploy/nodes.json; git
# Runs-on: primary (the canonical node, whose ~/kura holds origin/main)
"""checkout_lag.py — is every node running what main says? (kuralead 2026-11-29)

2026-11-29: nodec's pull failed on every tick for hours (Wi-Fi fetch, `unpack-objects
failed`) and it ran three versions behind — 1.368.2 / 1.369.1 / 1.370.0 never reached it —
while nobody knew. The pull timer reports failure only on the node itself.

This measures it from the canonical node: each declared node's checkout HEAD (ssh, read
only) against this node's origin/main. A node is *behind* for as long as the oldest
origin/main commit it lacks has existed; past ``--max-lag`` (default 1 h) the fleet health
panel says so (api/services/lifecycle_health.py). A node that cannot be measured is
reported as such, never as current.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kura_http_key import install_api_key_opener  # noqa: E402  (kura-bound requests carry this node's machine key)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.node_declaration import path as declaration_path  # noqa: E402  (the delivered copy, #192)
from node_reach import away  # noqa: E402  (an away node is quiet, not failing)
install_api_key_opener()   # SERVING_PY's GET /api/build runs on the node itself; this covers this process's calls

REPO = Path(__file__).resolve().parent.parent
SCHEMA = "kura-checkout-lag/1"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura-tagger" / "checkout-lag.json"


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                          check=True, timeout=60).stdout.strip()


def node_head(host: str, checkout: str, *, here: str) -> str | None:
    cmd = ["git", "-C", checkout, "rev-parse", "--verify", "--quiet", "HEAD^{commit}"]
    if host != here:
        cmd = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, " ".join(cmd)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=40).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if len(out) == 40 and all(c in "0123456789abcdef" for c in out) else None


PUSH_DIR = ".local/state/kura/canonical-push"


def push_declaration(host: str, remote: str, *, run=subprocess.run, source: Path | None = None) -> bool:
    """A push node cannot read the ops repository (no key there), so the node declaration this node holds goes
    with the bundle, as canonical-push/nodes.json; the node's pull takes it from there (#192:
    kura_checkout_pull.sh fetch_nodes_declaration). False when there is none here or it could not be placed."""
    src = source or declaration_path()
    try:
        data = src.read_bytes()
        json.loads(data)["nodes"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
             f"mkdir -p {remote} && cat > {remote}/nodes.json.tmp && mv {remote}/nodes.json.tmp {remote}/nodes.json"],
            input=data, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def deliver(host: str, home: str, head: str | None, target: str, *, known, workdir: Path,
            run=subprocess.run) -> dict:
    """Give a node that cannot fetch (no GitHub credential, no ssh to here) what it lacks.

    p52 2026-11-29 (kuralead): the owner's token is not placed on a machine that also runs
    Review's test containers, and no new trust direction is added, so this node pushes. The
    bundle holds origin/main minus the node's HEAD (everything when HEAD is unknown here);
    the declaration names the commit. The node takes it only when the bundle's tip equals the
    declaration, fast-forward only (scripts/kura_checkout_pull.sh fetch_from_pushed)."""
    remote = f"{home}/{PUSH_DIR}"
    bundle = workdir / f"{host}.bundle"
    spec = ["refs/remotes/origin/main"] + (["--not", head] if head and known(head) else [])
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host]
    try:
        run(["git", "-C", str(REPO), "bundle", "create", str(bundle), *spec],
            check=True, capture_output=True, timeout=300)
        run([*ssh, f"mkdir -p {remote}"], check=True, capture_output=True, timeout=60)
        run(["rsync", "-a", "--partial", "--timeout=60", str(bundle), f"{host}:{remote}/origin-main.bundle.partial"],
            check=True, capture_output=True, timeout=600)
        declaration = json.dumps({"schema": "kura-canonical-push/1", "commit": target,
                                  "from": socket.gethostname().split(".")[0], "at": int(time.time())})
        run([*ssh, f"mv {remote}/origin-main.bundle.partial {remote}/origin-main.bundle && "
                   f"cat > {remote}/origin-main.json.tmp && mv {remote}/origin-main.json.tmp {remote}/origin-main.json"],
            input=declaration.encode(), check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"delivered": None, "error": type(exc).__name__}
    finally:
        bundle.unlink(missing_ok=True)
    return {"delivered": target, "declaration": push_declaration(host, remote, run=run)}


def declare(host: str, home: str, target: str, *, run=subprocess.run) -> dict:
    """A push node already at main still gets the declaration, so its pull has something to
    verify against and is quiet (no bundle: nothing is missing)."""
    remote = f"{home}/{PUSH_DIR}"
    declaration = json.dumps({"schema": "kura-canonical-push/1", "commit": target,
                              "from": socket.gethostname().split(".")[0], "at": int(time.time())})
    try:
        run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
             f"mkdir -p {remote} && cat > {remote}/origin-main.json.tmp && mv {remote}/origin-main.json.tmp {remote}/origin-main.json"],
            input=declaration.encode(), check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"declared": None, "error": type(exc).__name__}
    return {"declared": target, "declaration": push_declaration(host, remote, run=run)}


SERVING_PY = ("import json,subprocess,urllib.request as u\n"
              "a=subprocess.run(['systemctl','--user','is-active','--quiet','kura-api']).returncode==0\n"
              "s=set()\n"
              "for _ in range(6 if a else 0):\n"
              "  try: s.add(json.load(u.urlopen('http://127.0.0.1:8001/api/build',timeout=5))['commit'])\n"
              "  except Exception: s.add('?')\n"
              "print(json.dumps(sorted(s)))")


def node_served(host: str, *, here: str, run=subprocess.run) -> list[str] | None:
    """The commits this node's kura-api answers /api/build with ([] = no API here, None = unknown)."""
    cmd = ["python3", "-c", SERVING_PY]
    if host != here:
        cmd = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "python3 -c " + shlex.quote(SERVING_PY)]
    try:
        return json.loads(run(cmd, capture_output=True, text=True, timeout=60).stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def serving(row: dict, served: list[str] | None) -> dict:
    """A node whose checkout is current but whose API answers another commit is not deployed."""
    if served is None or not row.get("head"):
        return row
    row["served"] = served
    if served and any(c == "?" or not row["head"].startswith(c) for c in served) and row["state"] in ("current", "catching_up", "behind"):
        row["checkout_state"], row["state"] = row["state"], "serving_stale"
    return row


def measure(host: str, head: str | None, target: str, *, now: float, max_lag_s: float,
            known=None, missing=None) -> dict:
    """One node's row. ``known(sha)``: is the commit in this repo; ``missing(head)``: the
    origin/main commits head lacks, oldest first, as (sha, commit time)."""
    if head is None:
        return {"host": host, "state": "unreachable", "head": None}
    if head == target:
        return {"host": host, "state": "current", "head": head, "behind_commits": 0, "lag_s": 0}
    if not known(head):
        return {"host": host, "state": "unknown_commit", "head": head}
    lacking = missing(head)
    if not lacking:  # head is a descendant of origin/main: not behind (the pull refuses to deploy it)
        return {"host": host, "state": "ahead", "head": head, "behind_commits": 0, "lag_s": 0}
    lag = max(0, int(now - lacking[0][1]))
    return {"host": host, "state": "behind" if lag > max_lag_s else "catching_up", "head": head,
            "behind_commits": len(lacking), "behind_since": int(lacking[0][1]), "lag_s": lag}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-lag", type=float, default=3600.0, help="seconds behind before a node is 'behind'")
    ap.add_argument("--out", default=str(STATE))
    args = ap.parse_args()
    nodes = json.loads(declaration_path().read_text())["nodes"]
    here = socket.gethostname().split(".")[0]
    target = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}")

    def known(sha):
        return subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", sha + "^{commit}"],
                              capture_output=True).returncode == 0

    def missing(head):
        out = git("log", "--reverse", "--format=%H %ct", f"{head}..{target}")
        return [(line.split()[0], int(line.split()[1])) for line in out.splitlines() if line]

    now = time.time()
    rows = []
    for host, node in sorted(nodes.items()):
        row = measure(host, node_head(host, node["checkout"], here=here), target, now=now,
                      max_lag_s=args.max_lag, known=known, missing=missing)
        if node.get("delivery") == "push" and row["state"] in ("behind", "catching_up", "unknown_commit"):
            row.update(deliver(host, node["home"], row["head"], target, known=known,
                               workdir=Path(args.out).parent))
        elif node.get("delivery") == "push" and row["state"] == "current":
            row.update(declare(host, node["home"], target))
        if row["state"] == "unreachable" and host != here and away(host):
            row["state"] = "away"     # carried or off (owner 12-06): not a lag problem; measured again when back
        rows.append(serving(row, node_served(host, here=here)))
    doc = {"schema": SCHEMA, "observed_at": int(now), "origin_main": target,
           "max_lag_s": args.max_lag, "nodes": rows}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, out)
    print(json.dumps({r["host"]: r["state"] for r in rows}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
