#!/usr/bin/env python3
# Description: move what each waiting task waits on from its note into waits (0246, kura-ops #227); a dry run first
# Kind: one-off (run by hand, dry run first; kuralead reads the dry run's list)
# Effects: --apply: PATCH /api/tasks/{id} blocked_by for each waiting task it can read, then POST /api/tasks/sweep;
#          the dry run changes nothing
"""kuralead 12-05 (#227): the waits that exist only as sentences move into rows. From each 待ち / owner待ち task's note:
every `#id` of another task → a task wait, every `MM-DD HH:MM` → an at wait, every agent name Review's roster knows →
an agent wait (with the sentence around it as `what`), and owner待ち → an owner wait. Then the sweep runs, so a task
whose blocker is already done (#28 waits on #43, done) returns to 依頼 at once. A task where nothing was found is
listed per owner: that owner is asked once to add `--on` (kura_task.py set N --on …).

  task_wait_migrate.py [--env E]            the dry run: what each task would get, and the ones nothing was found for
  task_wait_migrate.py --apply [--env E]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kura_task  # noqa: E402
import task_watch  # noqa: E402


def sentence(note: str, word: str) -> str:
    """The clause of the note that names `word` (for a wait's `what`)."""
    for part in re.split(r"[。;\n]|、(?=待)", note):
        if word in part:
            return part.strip()[:300]
    return ""


#: "kuralead 12-05 22:4x:" / "owner 12-05:" credits who said something; it is not what the task waits on
_CREDIT = r"(?<![\w-]){name}\s+(?:\d{{1,2}}-\d{{2}}|\d{{1,2}}:\d)"
#: the owner is waited on only when the note says so (owner の判断・判定・承認・確認・選択・一言, owner 待ち)
_OWNER_WAIT = re.compile(r"owner\s*(?:の|に|が)?\s*(?:判断|判定|承認|確認|選択|一言|決定|返事|待ち)|owner待ち")


def waits_for(t: dict, ids: set[int], names: set[str], now: float) -> list[dict]:
    note = t.get("note") or ""
    found_ids, who = task_watch.targets(note, names - {t["owner"]})
    who = {n for n in who if re.sub(_CREDIT.format(name=re.escape(n)), "", note).find(n) >= 0
           and task_watch.targets(re.sub(_CREDIT.format(name=re.escape(n)), "", note), {n})[1]}
    out = [{"on": "task", "ref": str(i), "what": sentence(note, f"#{i}")} for i in sorted(found_ids)
           if i in ids and i != t["id"]]
    when = task_watch.until(note, now)
    if when is not None:
        out.append({"on": "at", "ref": datetime.fromtimestamp(when, task_watch.TZ).isoformat(timespec="minutes")})
    out += [{"on": "agent", "ref": n, "what": sentence(note, n)} for n in sorted(who) if n != "owner"]
    if t["state"] == "owner_waiting" or _OWNER_WAIT.search(note):
        out.append({"on": "owner", "ref": "owner", "what": sentence(note, "owner") or note[:300]})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--roster-repo", default="~/review")
    a = ap.parse_args(argv)
    cred = kura_task.credentials(a.env)
    tasks = kura_task.call(cred, "GET", "/api/tasks")["tasks"]
    lanes = task_watch.roster_lanes(Path(os.path.expanduser(a.roster_repo)))
    rules = kura_task.rules()
    names = set(lanes) | set(rules.get("stop_hook_agents", [])) | set(rules["watch"].get("known_agents", [])) | {"owner"}
    ids = {t["id"] for t in tasks}
    now = time.time()
    unread: dict[str, list[dict]] = {}
    for t in tasks:
        if t["state"] not in ("waiting", "owner_waiting") or t.get("waits"):
            continue
        waits = waits_for(t, ids, names, now)
        if not waits:
            unread.setdefault(t["owner"], []).append(t)
            continue
        print(f"#{t['id']:<4} {t['owner']:<16} ← " + ", ".join(
            f"{w['on']}:{w['ref']}" + (f" ({w['what'][:50]})" if w.get("what") and w["on"] != "owner" else "") for w in waits))
        if a.apply:
            kura_task.call(cred, "PATCH", f"/api/tasks/{t['id']}", {"blocked_by": waits})
    for owner, ts in sorted(unread.items()):
        print(f"\n{owner}: 読めなかった待ち {len(ts)} 件 — kura_task.py set N --on … で待つ相手を")
        for t in ts:
            print(f"  #{t['id']:<4} {t['title'][:60]} — {(t.get('note') or '(note なし)')[:120]}")
    if a.apply:
        out = kura_task.call(cred, "POST", "/api/tasks/sweep")
        print(f"\nsweep: 依頼 に戻った {out['returned'] or '—'}")
    else:
        print("\n(dry run — --apply で書く)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
