#!/usr/bin/env python3
"""Run a branch's API once on production data before merging, next to main, and compare (#84,
docs/notes/branch-smoke-on-production-shape.md).

Mocks pass where the production shape breaks (a proxy's headers, a real row's shape, two million files). On the canonical
node this starts the branch's API beside the running one — loopback, one worker, as a rehearsal (no migration, no boot
hooks, no warm task, every non-GET refused) on a database session that refuses writes (KURA_DB_READ_ONLY) — calls the
same GETs on both with the caller's agent token, prints status, median ms, bytes and the answers' shape difference, and
stops the branch's API (a hard timeout ends it whatever happens). One smoke at a time.

    python3 scripts/devtools/branch_smoke.py <branch> --get '/api/pools?limit=40' [--get …] [--once '/api/similar']
        [--agent-env ~/.config/kura/agent/<me>.env]

A branch that adds a migration cannot run here: the production database is not at its head (merge it first)."""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MAIN = "http://127.0.0.1:8001"
HARD_LIMIT_S = 90
SLOW_MS = 200
PROXY_HEADERS = {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https", "X-Real-IP": "127.0.0.1"}


def git(*args: str, cwd: Path = REPO, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=check).stdout.strip()


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines, as systemd's EnvironmentFile reads them; the values are never printed."""
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip().removeprefix("export ").strip()] = v.strip().strip('"').strip("'")
    return out


def api_python() -> str:
    """The python the running API uses (its unit's ExecStart)."""
    show = subprocess.run(["systemctl", "--user", "show", "kura-api", "-p", "ExecStart"], capture_output=True, text=True).stdout
    for part in show.replace(";", " ").split():
        if part.startswith("path="):
            return part[5:]
    return sys.executable


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def shape(o, depth: int = 0):
    if depth > 6:
        return "…"
    if isinstance(o, dict):
        return {k: shape(v, depth + 1) for k, v in sorted(o.items())}
    if isinstance(o, list):
        return [shape(o[0], depth + 1)] if o else []
    return "null" if o is None else type(o).__name__


def shape_diff(a, b, path: str = "$") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f"{path}.{k}: only on main" for k in a.keys() - b.keys()]
        out += [f"{path}.{k}: only on the branch" for k in b.keys() - a.keys()]
        for k in a.keys() & b.keys():
            out += shape_diff(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        return shape_diff(a[0], b[0], f"{path}[0]") if a and b else []
    if a != b and "null" not in (a, b):
        return [f"{path}: {a} on main, {b} on the branch"]
    return []


def call(base: str, path: str, auth: str) -> tuple[int, float, int, object]:
    req = urllib.request.Request(base + path, headers={"Authorization": auth, "Accept": "application/json", **PROXY_HEADERS})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        body, status = e.read(), e.code
    ms = (time.perf_counter() - t) * 1000
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    return status, ms, len(body), parsed


def measure(base: str, path: str, auth: str, runs: int) -> dict:
    rows = [call(base, path, auth) for _ in range(runs)]
    return {"status": rows[-1][0], "ms": statistics.median(r[1] for r in rows), "bytes": rows[-1][2], "body": rows[-1][3]}


def wait_up(base: str, proc: subprocess.Popen, limit_s: float = 60) -> None:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"the branch's API stopped while starting (exit {proc.returncode})")
        try:
            urllib.request.urlopen(base + "/api/info", timeout=2)
            return
        except urllib.error.HTTPError:
            return            # it answers
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("the branch's API did not answer within a minute")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("branch")
    ap.add_argument("--get", action="append", default=[], help="a GET path, measured 3 times")
    ap.add_argument("--once", action="append", default=[], help="a heavy GET path, measured once")
    ap.add_argument("--agent-env", default=os.environ.get("KURA_AGENT_ENV"), help="the caller's agent env (KURA_AGENT_USER/TOKEN)")
    a = ap.parse_args()
    if not (a.get or a.once):
        ap.error("name at least one --get or --once path")
    agent = read_env_file(Path(a.agent_env).expanduser()) if a.agent_env else os.environ
    auth = "Token " + base64.b64encode(f"{agent['KURA_AGENT_USER']}:{agent['KURA_AGENT_TOKEN']}".encode()).decode()

    lock = open("/dev/shm/kura-branch-smoke.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another branch smoke is running here — one at a time", file=sys.stderr)
        return 2

    git("fetch", "-q", "origin")
    sha = git("rev-parse", f"origin/{a.branch}")
    new_migrations = git("diff", "--name-only", "--diff-filter=A", f"origin/main...{sha}", "--", "api/alembic/versions")
    if new_migrations:
        print(f"{a.branch} adds a migration ({new_migrations.split()[0]}): production is not at its head — cannot smoke",
              file=sys.stderr)
        return 2

    tree = Path(f"/dev/shm/kura-smoke-{sha[:12]}")
    git("worktree", "prune")
    shutil.rmtree(tree, ignore_errors=True)
    git("worktree", "add", "-q", "--detach", str(tree), sha)
    proc = None
    try:
        sys.path.insert(0, str(REPO / "scripts"))
        import extension_sync
        trees = [extension_sync.checkout(ext, spec["commit"]) for ext, spec in sorted(extension_sync.pins(tree).items())]
        compose = [sys.executable, str(tree / "scripts" / "compose_extensions.py"), "--runtime", str(tree)]
        for t in trees:
            compose += ["--extension", str(t)]
        subprocess.run(compose, check=True, capture_output=True, text=True)

        port = free_port()
        env = {**os.environ, **read_env_file(REPO / "api" / "env"),
               "KURA_DB_ROLE": "rehearsal", "KURA_DB_READ_ONLY": "1", "KURA_DB_APP": "kura-branch-smoke"}
        log = open(tree / "smoke-api.log", "w")
        proc = subprocess.Popen(["timeout", "-k", "5", str(HARD_LIMIT_S), api_python(), "-m", "uvicorn", "api.main:app",
                                 "--host", "127.0.0.1", "--port", str(port), "--workers", "1", "--no-server-header"],
                                cwd=tree, env=env, stdout=log, stderr=subprocess.STDOUT)
        branch = f"http://127.0.0.1:{port}"
        wait_up(branch, proc)

        red = 0
        print(f"branch {a.branch} {sha[:8]} vs main — status · median ms · bytes · shape")
        for path, runs in [(p, 3) for p in a.get] + [(p, 1) for p in a.once]:
            m, b = measure(MAIN, path, auth, runs), measure(branch, path, auth, runs)
            diff = shape_diff(shape(m["body"]), shape(b["body"]))
            bad = b["status"] >= 500 or b["ms"] > SLOW_MS or (m["status"] == b["status"] == 200 and diff) \
                or (b["status"] != m["status"])
            red += bad
            print(f"{'RED ' if bad else 'ok  '}{path}\n      main   {m['status']} {m['ms']:.0f} ms {m['bytes']} B"
                  f"\n      branch {b['status']} {b['ms']:.0f} ms {b['bytes']} B")
            for line in diff[:12]:
                print(f"      shape  {line}")
        return 1 if red else 0
    except Exception:
        log_path = tree / "smoke-api.log"
        if log_path.exists():
            print("the branch's API log (tail):\n" + "\n".join(log_path.read_text(errors="replace").splitlines()[-20:]),
                  file=sys.stderr)
        raise
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        git("worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
