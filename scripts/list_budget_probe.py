#!/usr/bin/env python3
"""Measure every declared list API in production (#172, docs/notes/list-api-budget.md) and write kura-status/1.

Each list without path parameters (or with a declared `sample`) is fetched at its default page and at its limit cap
(when it has one): bytes, milliseconds, and the heaviest single field of any row. GET only, with an agent token from
the environment (KURA_URL, KURA_AGENT_USER, KURA_AGENT_TOKEN — the agent env file of whoever runs it).

A row per list: name lists:<area>:<path> (area = the extension, else the first path segment), observed = the slower
page's ms, state error (> 200 ms, or a field > 4 KB: a detail column in a list), warn (> 40 ms or a page > 100 KB),
ok. owner_lane from kura_signal_owner (GET /api/tasks/signal-owners), the longest matching prefix.

    scripts/list_budget_probe.py [--out PATH] [--dry-run]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import ssl
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.list_budget import DETAIL_FIELD_BYTES, INCIDENT_MS, PAGE_BYTES, TARGET_MS, load_budgets  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kura_http_key import install_api_key_opener  # noqa: E402

install_api_key_opener()   # kura#43: X-Api-Key on requests to Kura (does nothing without a key)

ROW_KEYS = ("rows", "results", "items", "entries", "tasks", "runs", "loras")


def _client():
    url = os.environ["KURA_URL"].rstrip("/")
    tok = base64.b64encode(f'{os.environ["KURA_AGENT_USER"]}:{os.environ["KURA_AGENT_TOKEN"]}'.encode()).decode()
    ctx = ssl.create_default_context()
    if url.startswith("https://") and os.environ.get("KURA_INSECURE_TLS") == "1":
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

    def get(path: str) -> tuple[int, bytes, float]:
        req = urllib.request.Request(url + path, headers={"Authorization": f"Token {tok}", "Accept": "application/json"})
        t = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                body = r.read()
                return r.status, body, (time.perf_counter() - t) * 1000
        except urllib.error.HTTPError as e:
            return e.code, e.read(), (time.perf_counter() - t) * 1000
    return get


def heaviest_field(body: bytes) -> tuple[str, int]:
    try:
        doc = json.loads(body)
    except ValueError:
        return "", 0
    rows = doc if isinstance(doc, list) else next((doc[k] for k in ROW_KEYS if isinstance(doc.get(k), list)), [])
    best = ("", 0)
    for row in rows:
        if isinstance(row, dict):
            for k, v in row.items():
                n = len(json.dumps(v, ensure_ascii=False).encode())
                if n > best[1]:
                    best = (k, n)
    return best


def judge(pages: list[dict]) -> str:
    if any(p["status"] >= 500 or p["ms"] > INCIDENT_MS or p["field_bytes"] > DETAIL_FIELD_BYTES for p in pages):
        return "error"
    if any(p["status"] != 200 or p["ms"] > TARGET_MS or p["bytes"] > PAGE_BYTES for p in pages):
        return "warn"
    return "ok"


def signal_name(budget: dict) -> str:
    area = budget.get("extension") or budget["path"].split("/")[2]
    return f"lists:{area}:{budget['path']}"


def owner_of(name: str, owners: dict[str, str]) -> str | None:
    best = max((p for p in owners if name.startswith(p)), key=len, default=None)
    return owners.get(best) if best is not None else None


def probe(get, budgets: dict[str, dict], caps: dict[str, int | None]) -> list[dict]:
    rows = []
    for path, b in sorted(budgets.items()):
        concrete = path
        for k, v in (b.get("sample") or {}).items():
            concrete = concrete.replace("{" + k + "}", str(v))
        if "{" in concrete:
            continue
        pages = []
        for limit in [None] + ([caps[path]] if caps.get(path) else []):
            sep = "&" if "?" in concrete else "?"
            status, body, ms = get(concrete + (f"{sep}limit={limit}" if limit else ""))
            field, fb = heaviest_field(body)
            pages.append({"limit": limit, "status": status, "bytes": len(body), "ms": round(ms, 1),
                          "field": field, "field_bytes": fb})
        rows.append({"path": path, "budget": b, "pages": pages, "state": judge(pages)})
    return rows


def status_doc(results: list[dict], owners: dict[str, str], host: str, at: str) -> dict:
    out = []
    for r in results:
        name = signal_name(r["budget"])
        row = {"host": host, "kind": "list_budget", "name": name, "declared": TARGET_MS,
               "observed": max(p["ms"] for p in r["pages"]), "state": r["state"],
               "bytes": max(p["bytes"] for p in r["pages"])}
        lane = owner_of(name, owners)
        if lane:
            row["owner_lane"] = lane
        out.append(row)
    worst = "error" if any(r["state"] == "error" for r in out) else "warn" if any(r["state"] == "warn" for r in out) else "ok"
    return {"schema": "kura-status/1", "app": "kura-list-budget", "host": host, "project": "kura", "at": at,
            "state": worst, "rows": out}


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    a.add_argument("--out", type=Path, default=state_dir / "kura" / "status" / "kura-list-budget.json")
    a.add_argument("--dry-run", action="store_true", help="print the rows, write nothing")
    args = a.parse_args(argv)
    get = _client()
    from api.main import app
    from api.list_budget import list_routes
    caps = {p: r["le"] for p, r in list_routes(app).items()}
    budgets = {p: b for p, b in load_budgets().items() if p in caps}
    status, body, _ = get("/api/tasks/signal-owners")
    owners = {}
    if status == 200:
        doc = json.loads(body)
        owners = {r["prefix"]: r["owner_lane"] for r in doc.get("owners", [])}
    results = probe(get, budgets, caps)
    doc = status_doc(results, owners, socket.gethostname(), datetime.now().astimezone().isoformat(timespec="seconds"))
    if args.dry_run:
        for r in results:
            print(r["state"], r["path"], json.dumps(r["pages"], ensure_ascii=False))
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, args.out)
    print(json.dumps({"lists": len(doc["rows"]), "state": doc["state"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
