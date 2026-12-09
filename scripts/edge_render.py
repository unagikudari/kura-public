#!/usr/bin/env python3
"""Render the kura-edge ingress (nginx h2+h3) from web/ops/edge-nginx.conf (#223, docs/notes/kura-edge-in-git.md).

The node that holds the ingress carries `edge: {}` in the node declaration (tagger/deploy/nodes.json). HOST and PORT
come from the declaration's canonical origin (one fact, not repeated under edge); ADDR4 is this node's tailnet IPv4
address, read from `tailscale ip -4` when rendering.

    python3 scripts/edge_render.py --check     # print the difference from the running config, write nothing
    python3 scripts/edge_render.py             # write nginx.conf and edge.env, `nginx -t`, then reload (never restart)

A config nginx refuses is put back before anything reloads; the previous file is kept as nginx.conf.pre-render."""
from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.node_declaration import path as declaration_path  # noqa: E402  (the delivered copy, #192)

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "web" / "ops" / "edge-nginx.conf"
DECLARATION = declaration_path()
EDGE_DIR = Path(os.environ.get("KURA_EDGE_DIR") or Path.home() / ".local" / "share" / "kura-edge")
NGINX = ["/usr/sbin/nginx", "-p", str(EDGE_DIR), "-c", str(EDGE_DIR / "nginx.conf")]


def edge_values(declaration: dict, node: str, addr4: str) -> dict[str, str]:
    nodes = declaration["nodes"]
    if "edge" not in nodes.get(node, {}):
        raise SystemExit(f"{node} does not hold the ingress (no `edge` in its declaration)")
    origin = urlsplit(declaration["canonical"]["origin"])
    if origin.scheme != "https" or not origin.hostname or not origin.port:
        raise SystemExit(f"canonical origin {declaration['canonical']['origin']!r} is not https://host:port")
    return {"HOST": origin.hostname, "PORT": str(origin.port), "ADDR4": addr4}


def render(template: str, values: dict[str, str]) -> str:
    out = template
    for key in ("ADDR4", "HOST", "PORT"):          # ADDR4 first: HOST is not a substring of it, PORT is last
        out = out.replace(key, values[key])
    return out


def tailnet_ipv4() -> str:
    addr = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, check=True).stdout.split()[0]
    socket.inet_aton(addr)
    return addr


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default=socket.gethostname().split(".")[0])
    ap.add_argument("--check", action="store_true", help="print the difference from the running config; write nothing")
    a = ap.parse_args()
    values = edge_values(json.loads(DECLARATION.read_text()), a.node, tailnet_ipv4())
    conf = render(TEMPLATE.read_text(), values)
    env = f"KURA_EDGE_HOST={values['HOST']}\n"
    target, env_file = EDGE_DIR / "nginx.conf", EDGE_DIR / "edge.env"
    current = target.read_text() if target.exists() else ""
    diff = list(difflib.unified_diff(current.splitlines(), conf.splitlines(), "running", "rendered", lineterm="", n=0))
    if a.check:
        print("\n".join(diff) if diff else "no difference")
        cur_env = env_file.read_text() if env_file.exists() else ""
        print("edge.env: same" if cur_env == env else f"edge.env: would write {env.strip()}")
        return 0
    if not (EDGE_DIR / "certs" / "host.crt").exists():
        raise SystemExit("certs/host.crt is missing: copy the node's certificate and key to certs/host.crt and host.key first")
    if target.exists():
        shutil.copy2(target, EDGE_DIR / "nginx.conf.pre-render")
    target.write_text(conf)
    test = subprocess.run([*NGINX, "-t"], capture_output=True, text=True)
    if test.returncode:
        if (EDGE_DIR / "nginx.conf.pre-render").exists():
            shutil.copy2(EDGE_DIR / "nginx.conf.pre-render", target)
        print(f"nginx refused the rendered config; the previous one is back:\n{test.stderr.strip()}", file=sys.stderr)
        return 1
    env_file.write_text(env)
    if diff:
        subprocess.run(["systemctl", "--user", "reload", "kura-edge.service"], check=True)
        print(f"rendered and reloaded ({len(diff)} changed lines)")
    else:
        print("no difference; nothing reloaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
