#!/usr/bin/env python3
# Description: main's red tests become one task per test file for their declared owner, and close when green (#308)
# Kind: operations
# Effects: reads the merge gate's kept result for a main commit; adds, updates and closes tasks in the task table
"""#308 (the lead, 12-06: main had 18 red tests and 5 red only in parallel, handed out by nobody). Design:
the operations repository's docs/main-red-owners.md.

The merge keeps each new main's suite result (merge_test_gate.py, `<dir>/<sha>.json`: failed, flaky). For that commit
this makes the table agree with it:
  - one open task per red test file: `main で赤: tests/<file>.py` (`並列だけで赤: …` for a file red only beside other
    workers), the failing ids and the commit in the note; a second red in the same file updates the same task
  - the owner is the agent bound to the lane `kura_signal_owner` names for `test:<module>` (the longest `test:`
    prefix wins); a file nobody declared goes to whoever the catch-all '' row names (as an undeclared signal does),
    and its task says the declaration is missing
  - a task whose file is green on this commit is closed with the commit; one whose declared owner changed is moved —
    only a declaration moves a task: an undeclared file never overwrites the owner a person gave it
  - a parallel-only task (並列だけで赤) closes after two results in a row without it: such a red comes and goes by
    where the workers put the test (12-06: #319 closed and #320 opened a merge later)
  - a file red again reopens its own closed task (the newest with that title), never a new number
A commit with no kept result (a push that skipped the merge tool) changes nothing. Run by kura-main-red-tasks@.path
whenever merge_local.sh writes a result (no timer); task_watch.py shows the open tasks as `main_red`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LABELS = {"failed": "main で赤", "flaky": "並列だけで赤"}
REQUESTED_BY = "merge-local"
GREEN_ONCE = "緑 1 回"
NOTE_MAX = 900


def file_of(node: str) -> str | None:
    head = node.split("::", 1)[0]
    return head if head.endswith(".py") else None


def owner_of(path: str, owners: dict[str, str], lane_to_agent: dict[str, str]) -> tuple[str, bool]:
    """(task owner, declared?) for a test file. Undeclared: the catch-all '' row's owner."""
    key = "test:" + Path(path).stem
    best = max((p for p in owners if p.startswith("test:") and key.startswith(p)), key=len, default=None)
    if best is not None and owners[best] in lane_to_agent:
        return lane_to_agent[owners[best]], True
    if best is not None and owners[best] in set(lane_to_agent.values()):    # a row naming the agent itself (12-06)
        return owners[best], True
    return lane_to_agent.get(owners.get("", ""), "owner"), False


def wanted(result: dict, sha: str, owners: dict[str, str], lane_to_agent: dict[str, str]) -> dict[str, dict]:
    """title → {owner, note} for every red file of this result."""
    out: dict[str, dict] = {}
    for kind, label in LABELS.items():
        by_file: dict[str, list[str]] = {}
        for node in result.get(kind, []):
            by_file.setdefault(file_of(node) or "(the suite)", []).append(node)
        for path, nodes in sorted(by_file.items()):
            owner, declared = owner_of(path, owners, lane_to_agent)
            body = f"{len(nodes)} 件 — " + ", ".join(n.split("::", 1)[-1] for n in sorted(nodes))
            if not declared:
                body = f"持ち主未宣言 (kura_task.py owner set test:{Path(path).stem} <lane>) — " + body
            body = body[:NOTE_MAX]
            out[f"{label}: {path}"] = {"owner": owner, "declared": declared, "body": body, "note": f"{body} ({sha[:8]})"}
    return out


def sync(tasks: list[dict], want: dict[str, dict], sha: str, call, owner=lambda path: (None, False)) -> list[str]:
    """Make the open auto tasks equal `want`; returns what was done, one line each."""
    did, open_auto, closed_auto = [], {}, {}
    for t in sorted(tasks, key=lambda t: int(t["id"])):
        if t.get("requested_by") != REQUESTED_BY or not any(t["title"].startswith(l + ": ") for l in LABELS.values()):
            continue
        if t["state"] not in ("done", "withdrawn"):
            open_auto[t["title"]] = t
        elif t["state"] == "done":
            closed_auto[t["title"]] = t                 # the newest closed one per title
    for title, w in want.items():
        t = open_auto.get(title)
        if t is None and title in closed_auto:
            t = closed_auto[title]
            back = {"state": "requested", "note": w["note"]} | ({"owner": w["owner"]} if w["declared"] else {})
            call("PATCH", f"/api/tasks/{t['id']}", back)
            did.append(f"#{t['id']} reopened {title} → {w['owner']}")
            continue
        if t is None:
            made = call("POST", "/api/tasks", {"area": "test", "kind": "fix", "title": title, "owner": w["owner"],
                                               "requested_by": REQUESTED_BY, "state": "requested", "note": w["note"]})
            did.append(f"#{made.get('id')} added {title} → {w['owner']}")
            continue
        change = {}
        # only a declaration moves a task: an undeclared file never takes back an owner a person set (the lead 12-06, #322)
        if w["declared"] and t["owner"] != w["owner"]:
            change["owner"] = w["owner"]
        if not (t.get("note") or "").startswith(w["body"]) or GREEN_ONCE in (t.get("note") or ""):
            change["note"] = w["note"]
        if change:
            call("PATCH", f"/api/tasks/{t['id']}", change)
            did.append(f"#{t['id']} updated {title} ({', '.join(change)})")
    for title, t in open_auto.items():
        if title in want:
            continue
        note = t.get("note") or ""
        if title.startswith(LABELS["flaky"] + ": ") and GREEN_ONCE not in note:
            who, declared = owner(title.split(": ", 1)[1])
            moved = {"owner": who} if declared and who != t["owner"] else {}       # green once still follows a declaration
            call("PATCH", f"/api/tasks/{t['id']}", {"note": f"{GREEN_ONCE} ({sha[:8]}) — 次も緑なら閉じる; {note}"[:NOTE_MAX + 60]}
                 | moved)
            did.append(f"#{t['id']} green once {title}")
            continue
        call("PATCH", f"/api/tasks/{t['id']}", {"state": "done", "note": f"緑に戻った ({sha[:8]})"})
        did.append(f"#{t['id']} closed {title}")
    return did


RESULTS = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "kura-wt/test-gate/main"   # merge_local.sh's TDIR/main


def head(repo: Path = Path.home() / "kura") -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def run(results_dir: Path, sha: str, call, lane_to_agent: dict[str, str]) -> list[str]:
    kept = results_dir / f"{sha}.json"
    if not kept.is_file():
        return []
    result = json.loads(kept.read_text())
    owners = {r["prefix"]: r["owner_lane"] for r in call("GET", "/api/tasks/signal-owners", None).get("owners", [])}
    return sync(call("GET", "/api/tasks", None)["tasks"], wanted(result, sha, owners, lane_to_agent), sha, call,
                lambda path: owner_of(path, owners, lane_to_agent))


if __name__ == "__main__":
    import argparse
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import kura_task
    from task_watch import roster_lanes
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--repo", default=str(Path.home() / "kura"))
    ap.add_argument("--results", default=str(RESULTS))
    ap.add_argument("--roster", default=str(Path.home() / "review"))
    a = ap.parse_args()
    cred = kura_task.credentials(a.env)
    lanes = {lane: name for name, lane in roster_lanes(Path(a.roster)).items()}
    for line in run(Path(a.results), head(Path(a.repo)), lambda m, p, b: kura_task.call(cred, m, p, b), lanes):
        print(line)
