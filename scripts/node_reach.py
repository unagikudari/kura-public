#!/usr/bin/env python3
# Description: is a node away (powered off, carried, off the network), as opposed to failing?
# Kind: library
# Effects: one ssh connection attempt (BatchMode, short timeout); nothing on the node
"""A carried laptop is a normal state, not an error (owner 12-06: "a node's absence must not make red or a storm of
retries"). Watchers ask `away(host)` when a step on a node failed: away means ssh could not connect at all, so the
watcher says so quietly and tries again next time; anything else (the node answered and the step failed) is a real
failure and is reported as one."""
from __future__ import annotations

import re
import subprocess

_CONNECT_FAILED = re.compile(r"Connection timed out|No route to host|Connection refused|Could not resolve hostname|"
                             r"Network is unreachable|Operation timed out|connect to host .* port \d+: ", re.I)


def away(host: str, *, timeout: int = 8, run=subprocess.run) -> bool:
    try:
        r = run(["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={max(1, timeout - 2)}", host, "true"],
                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False
    return r.returncode == 255 and bool(_CONNECT_FAILED.search(r.stderr or ""))
