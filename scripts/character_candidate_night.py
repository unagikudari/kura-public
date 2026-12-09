#!/usr/bin/env python3
"""One night of #238 stage 2 — the tagger's character rows move to candidates, in the order the lead set (12-07):

  the first night      one batch of 2,000 posts; the top 50 characters' search totals and their 'N + candidates M' are
                       recorded just before and just after; no difference → the next nights run continuous
  continuous nights    batches until 07:00 (or until nothing is left), each after the heat pace and the replica's lag
  a difference         every batch of that night is undone (the undo never overwrites a person), the plan stops, and
                       the one line says so — the lead is told from the line, never by this script

  character_candidate_night.py run --token-file F [--stop-at 07:00]
  character_candidate_night.py status

The plan is ~/.local/state/kura-tagger/character-move/plan.json ({"phase": "first" | "continuous" | "stopped"}); each
night appends one line to night.jsonl beside it. A difference is a search total that went DOWN (the move can only hide
a post from a search that counts candidates; a tagger or a person adding tags in the same minutes only raises one), or a
character whose N + M went down.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIRST_POSTS = 2000
TOP = 50


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "kura-tagger" / "character-move"


def read_plan() -> dict:
    try:
        return json.loads((state_dir() / "plan.json").read_text())
    except (OSError, ValueError):
        return {"phase": "first"}


def write_plan(plan: dict) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    tmp = state_dir() / "plan.json.tmp"
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    tmp.replace(state_dir() / "plan.json")


TAG_COUNTS = """
SELECT n.name, t.post_count, coalesce(c.n, 0)
FROM tag t JOIN tag_name n ON n.tag_id = t.id AND n.ord = 0
LEFT JOIN character_candidate_count c ON c.tag_id = t.id
WHERE n.name = ANY(%s)"""

TOP_CHARACTERS = """
SELECT n.name FROM tag t JOIN tag_category k ON k.id = t.category_id AND k.name = 'character'
JOIN tag_name n ON n.tag_id = t.id AND n.ord = 0
ORDER BY t.post_count DESC NULLS LAST, t.id LIMIT %s"""


def snapshot(conn, tags: list[str], total) -> dict:
    """{tag: {"total": search total with candidates, "n": the tag's count, "m": its candidates}} for these tags."""
    with conn, conn.cursor() as cur:
        cur.execute(TAG_COUNTS, (tags,))
        nm = {name: (n or 0, m) for name, n, m in cur.fetchall()}
    return {tag: {"total": total(tag), "n": nm.get(tag, (0, 0))[0], "m": nm.get(tag, (0, 0))[1]} for tag in tags}


def differences(before: dict, after: dict) -> list[dict]:
    """The tags whose search total, or whose N + M, went down."""
    out = []
    for tag, b in before.items():
        a = after.get(tag) or {}
        if (a.get("total") or 0) < (b.get("total") or 0) or a.get("n", 0) + a.get("m", 0) < b["n"] + b["m"]:
            out.append({"tag": tag, "before": b, "after": a})
    return out


def next_phase(phase: str, diffs: list, moved_posts: int) -> str:
    if diffs:
        return "stopped"
    if phase == "first" and moved_posts:
        return "continuous"
    return phase


def run(args) -> int:
    plan = read_plan()
    if plan.get("phase") == "stopped":
        print(json.dumps({"skipped": "the plan is stopped", "plan": plan}, ensure_ascii=False))
        return 0
    move = _load("character_candidate_move")
    counts = _load("character_search_counts")
    raw = Path(args.token_file).expanduser().read_text().strip()
    user, token = raw.split(":", 1) if ":" in raw else ("tagger-verifier", raw)
    auth = "Token " + base64.b64encode(f"{user}:{token}".encode()).decode()

    def total(tag):
        return counts.search_total(args.base, auth, tag)["total"]

    conn = move.connect()
    with conn, conn.cursor() as cur:
        cur.execute(TOP_CHARACTERS, (TOP,))
        tags = [r[0] for r in cur.fetchall()]
    phase = plan.get("phase", "first")
    started = dt.datetime.now(dt.timezone.utc)
    before = snapshot(conn, tags, total)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    if phase == "first":
        outs = move.run_moves(conn, FIRST_POSTS, 1, args.max_lag_s, stamp)
    else:
        outs = move.run_moves(conn, FIRST_POSTS, 0, args.max_lag_s, stamp, stop_at=move.next_local(args.stop_at))
    after = snapshot(conn, tags, total)
    diffs = differences(before, after)
    undone = None
    if diffs:
        undone = [move.undo(conn, o["batch"], f"undo-{stamp}-{i:05d}") for i, o in enumerate(outs) if o.get("posts")]
    conn.close()
    moved_posts = sum(o.get("posts", 0) for o in outs)
    line = {"night": stamp, "phase": phase, "batches": sum(1 for o in outs if o.get("posts")), "posts": moved_posts,
            "rows": sum(o.get("rows", 0) for o in outs), "differences": diffs[:10], "difference_count": len(diffs),
            "undone": undone, "next_phase": next_phase(phase, diffs, moved_posts),
            "minutes": round((dt.datetime.now(dt.timezone.utc) - started).total_seconds() / 60, 1)}
    write_plan({**plan, "phase": line["next_phase"], "last_night": stamp})
    state_dir().mkdir(parents=True, exist_ok=True)
    with (state_dir() / "night.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(json.dumps(line, ensure_ascii=False), flush=True)
    return 1 if diffs else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--token-file", required=True)
    r.add_argument("--stop-at", default="07:00")
    r.add_argument("--max-lag-s", type=float, default=60.0)
    r.add_argument("--base", default="http://127.0.0.1:8001")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(read_plan(), ensure_ascii=False))
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
