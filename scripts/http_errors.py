#!/usr/bin/env python3
# Description: count what users were answered with an error in the last hour — kura-api 5xx and web proxy upstream failures
# Kind: oneshot (timer kura-http-errors.timer, every 5 min, on nodes that run kura-api)
# Effects: writes ~/.local/state/kura/http-errors.json (read by the health panel)
# Runs-on: primary (and any API node)
"""Owner 2026-11-29: 「500 が頻繁でまともに閲覧できない」. Like the 40 ms / 200 ms rule for
page time, the target for errors is zero: any 5xx in the hour is an incident, shown with when
and where it came from. Two sources, because the evening's errors never reached kura-api:
the web proxy's upstream fetch failures (kura-web, `[m-proxy] ... upstream fetch failed`) and
kura-api's own 5xx responses (uvicorn access lines)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

OUT = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "http-errors.json"
API_5XX = re.compile(r'"(?P<method>[A-Z]+) (?P<path>/[^ ?"]*)[^"]* HTTP/[0-9.]+" (?P<status>5[0-9][0-9])')
PROXY_FAIL = re.compile(r"\[m-proxy\] (?P<method>[A-Z]+) (?P<path>/\S*) upstream fetch failed(?P<retry> \(retry\))?")
# The machine workers not listening (docs/notes/machine-workers.md): the API served those requests instead — not an
# error a user saw, but the split silently gone, so it counts as one (#579, 12-07).
MACHINE_DOWN = re.compile(r"\[m-proxy\] machine workers down: (?P<method>[A-Z]+) (?P<path>/\S*) served by the API")
WINDOW_S = 3600


def journal(units: list[str], since_s: int, run=subprocess.run) -> list[tuple[int, str]]:
    out = run(["journalctl", "--user", *[a for u in units for a in ("-u", u)], "--since", f"-{since_s}s", "--no-pager", "-o", "json",
               "--output-fields=MESSAGE,__REALTIME_TIMESTAMP"], capture_output=True, text=True, timeout=120).stdout
    rows = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
            msg = d.get("MESSAGE")
            if isinstance(msg, list):
                msg = bytes(msg).decode(errors="replace")
            rows.append((int(d["__REALTIME_TIMESTAMP"]) // 1_000_000, msg or ""))
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def _prefix(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    return "/" + "/".join(parts[:2]) if parts else "/"


def measure(api: list[tuple[int, str]], web: list[tuple[int, str]], now: float) -> dict:
    api_hits = [(t, m) for t, m in ((t, API_5XX.search(msg)) for t, msg in api) if m]
    # A read the proxy retried and then answered is not an error the user saw: count the first
    # failure of each request only once, and only where no answer followed (the proxy logs
    # every attempt; the error a user sees is the transport failure it finally returns).
    web_hits = [(t, m) for t, m in ((t, PROXY_FAIL.search(msg)) for t, msg in web) if m and not m.group("retry")]
    machine_down = [(t, m) for t, m in ((t, MACHINE_DOWN.search(msg)) for t, msg in web) if m]
    minutes = Counter(time.strftime("%H:%M", time.localtime(t)) for t, _ in api_hits + web_hits + machine_down)
    return {"schema": "kura-http-errors/1", "at": int(now), "window_s": WINDOW_S,
            "api_5xx": len(api_hits), "proxy_upstream_failures": len(web_hits), "machine_workers_down": len(machine_down),
            "api_paths": Counter(f"{m['status']} {m['method']} {_prefix(m['path'])}" for _, m in api_hits).most_common(5),
            "proxy_paths": Counter(f"{m['method']} {_prefix(m['path'])}" for _, m in web_hits).most_common(5),
            "busiest_minutes": minutes.most_common(5)}


def main() -> int:
    now = time.time()
    # The web users reach is a kura-web-release@<sha> unit (docs/notes/web-release-runbook.md);
    # the older kura-web unit is read too, for nodes that still serve from it.
    doc = measure(journal(["kura-api", "kura-api-machine"], WINDOW_S), journal(["kura-web-release@*", "kura-web"], WINDOW_S), now)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc))
    os.replace(tmp, OUT)
    print(json.dumps({k: doc[k] for k in ("api_5xx", "proxy_upstream_failures", "machine_workers_down")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
