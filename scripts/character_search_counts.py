#!/usr/bin/env python3
"""What a character search shows, recorded before and after the tagger's character rows move to candidates (#238 stage 2,
#514; the lead 12-07: the owner's view must not change — the same counts for the top characters).

  character_search_counts.py snapshot before --token-file F [--top 50]   # the top characters' search totals, as served
  character_search_counts.py compare before after                         # every difference; exit 1 if any

A snapshot asks the API itself (GET /api/posts?query=<tag>&candidates=1, the search's default: candidates included and
marked) as a signed-in reviewer, so it is what a person sees. Snapshots are kept in the tagger's state directory.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.kura_http_key import install_api_key_opener  # noqa: E402

install_api_key_opener()   # the machine key on calls to Kura only


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "kura-tagger" / "character-search"


def top_characters(n: int) -> list[str]:
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))
    with conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("""SELECT n.name FROM tag t JOIN tag_category k ON k.id = t.category_id AND k.name = 'character'
                       JOIN tag_name n ON n.tag_id = t.id AND n.ord = 0
                       ORDER BY t.post_count DESC NULLS LAST, t.id LIMIT %s""", (n,))
        names = [r[0] for r in cur.fetchall()]
    conn.close()
    return names


def search_total(base: str, auth: str, tag: str) -> dict:
    q = urllib.parse.urlencode({"query": tag, "limit": 1, "candidates": 1})
    req = urllib.request.Request(f"{base}/api/posts?{q}", headers={"Authorization": auth})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    return {"total": d.get("total"), "approx": bool(d.get("totalApprox")), "query": d.get("query")}


def snapshot(name: str, token_file: str, top: int, base: str) -> Path:
    raw = Path(token_file).read_text().strip()
    user, token = raw.split(":", 1) if ":" in raw else ("tagger-verifier", raw)
    auth = "Token " + base64.b64encode(f"{user}:{token}".encode()).decode()
    counts = {tag: search_total(base, auth, tag) for tag in top_characters(top)}
    out = state_dir() / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema": "kura-character-search-counts/1", "name": name,
                               "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                               "counts": counts}, ensure_ascii=False, indent=1))
    return out


def compare(a: dict, b: dict) -> list[dict]:
    diffs = []
    for tag in sorted(set(a["counts"]) | set(b["counts"])):
        x, y = a["counts"].get(tag), b["counts"].get(tag)
        if x is None or y is None or x["total"] != y["total"]:
            diffs.append({"tag": tag, "before": x and x["total"], "after": y and y["total"]})
    return diffs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("name")
    s.add_argument("--token-file", required=True)
    s.add_argument("--top", type=int, default=50)
    s.add_argument("--base", default="http://127.0.0.1:8001")
    c = sub.add_parser("compare")
    c.add_argument("before")
    c.add_argument("after")
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        path = snapshot(args.name, args.token_file, args.top, args.base)
        print(json.dumps({"written": str(path)}))
        return 0
    load = lambda n: json.loads((state_dir() / f"{n}.json").read_text())   # noqa: E731
    diffs = compare(load(args.before), load(args.after))
    print(json.dumps({"differences": len(diffs), "detail": diffs}, ensure_ascii=False))
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
