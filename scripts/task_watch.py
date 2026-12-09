#!/usr/bin/env python3
"""Stalled work turns red by itself (#207; owner 12-05: 『なぜ仕事が止まっていたの』). Three facts from the task table and
the agents' status, no judgment (kura-ops docs/flow-design.md §#207):

  idle_with_open      an agent has been idle for `idle_hold_min` while it has a takeable task (rules' `takeable`)
  wait_without_target a waiting task names nothing it waits on (a `#<id>` or a known agent / the owner in its note),
                      or everything it names is finished or idle
  unmoved             testing/waiting with no event for `unmoved_hours`; requested for `requested_unmoved_hours`
  merge_refused       a branch the merge queue refused (#392): open on whoever queued it until they close it
  merge_queue_slow    a queued branch has waited `merge_wait_min` (60) minutes

The merge queue's state (waiting, in test, the last refusals and why — scripts/merge_queue.py's status file) is also
carried in the lead's status file as `merge_queue` (the lead 12-06: one place to look).

A waiting task's blocker is its pending waits (0246, #227); the note is read only for a task that has none yet
(before the migration). Each run first asks the API to sweep: passed times and done tasks satisfy their waits and
the freed tasks return to 依頼.

Where a red goes (kuralead 12-05): to its task owner's Review lane, as the dashboards' rows do — one status file per
owner, ~/.local/state/kura/status/kura-task-watch@<owner>.json (kura-status/1, owner_lane from Review's roster,
registry/agents.json lane_bindings; kura keeps no copy of that map). Reds of kuralead's tasks, and of an owner the
roster does not know, go to kura-task-watch.json with the lead's lane, and only those are told to the lead's pane, once
when they change. `--dry-run` prints and changes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kura_task  # noqa: E402

TZ = timezone(timedelta(hours=9))
SCHEMA = "kura-status/1"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"
MERGE_QUEUE = STATE_DIR / "status" / "kura-merge-queue.json"
HUMANS = ("owner",)
# A user unit's PATH has no ~/.local/bin, where herdr lives (12-05 21:10: "No such file or directory: 'herdr'" — the
# notice failed and every agent source read nothing, so idle_with_open could never fire).
LOCAL_BIN = str(Path.home() / ".local/bin")
if LOCAL_BIN not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + LOCAL_BIN


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def targets(note: str, names: set[str]) -> tuple[set[int], set[str]]:
    """What a waiting task's note names: task ids (#123) and agents/the owner (whole words)."""
    ids = {int(x) for x in re.findall(r"#(\d+)", note or "")}
    who = {n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", note or "")}
    return ids, who


def until(note: str, now: float) -> float | None:
    """The latest `MM-DD HH:MM` in a note (this year, or next if that is long past), as the time a task waits for."""
    year = datetime.fromtimestamp(now, TZ).year
    best = None
    for mo, d, h, mi in re.findall(r"(?<!\d)(\d{1,2})-(\d{2}) (\d{1,2}):(\d{2})(?!\d)", note or ""):
        try:
            at = datetime(year, int(mo), int(d), int(h), int(mi), tzinfo=TZ).timestamp()
        except ValueError:
            continue
        if at < now - 180 * 86400:
            at = datetime(year + 1, int(mo), int(d), int(h), int(mi), tzinfo=TZ).timestamp()
        best = at if best is None else max(best, at)
    return best


def roster_lanes(repo: Path, refs=("refs/remotes/origin/main", "refs/heads/main"), run=subprocess.run) -> dict[str, str]:
    """agent name → Review lane id, from Review's roster (registry/agents.json lane_bindings: host → lane → name); the
    first ref that has it. {} when it cannot be read (every red then goes to the lead)."""
    for ref in refs:
        try:
            r = run(["git", "-C", str(repo), "show", f"{ref}:registry/agents.json"], capture_output=True, text=True,
                    timeout=30)
            bindings = json.loads(r.stdout).get("lane_bindings") if r.returncode == 0 else None
        except (OSError, ValueError, subprocess.SubprocessError):
            bindings = None
        if bindings:
            return {name: lane for lanes in bindings.values() for lane, name in lanes.items()}
    return {}


def route(found: list[dict], lanes: dict[str, str], lead: str) -> dict[str, list[dict]]:
    """owner → their reds; the lead's own and the unknown owners' under `lead`."""
    out: dict[str, list[dict]] = {}
    for r in found:
        who = r.get("agent") or lead
        out.setdefault(who if who in lanes and who != lead else lead, []).append(r)
    return out


def _moves(w: dict, by_id: dict, agents: dict[str, str], now: float) -> bool:
    if w["on_kind"] == "task":
        return by_id.get(w["on_task"], {}).get("state") not in ("done", "withdrawn")
    if w["on_kind"] == "agent":
        return agents.get(w["on_ref"], "unknown") != "idle"
    if w["on_kind"] == "at":
        return (_ts(w.get("on_at")) or 0) > now
    return True                      # the owner, an event: something outside the table moves them


def merge_queue(path: Path = MERGE_QUEUE) -> dict | None:
    try:
        q = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return {"active": q.get("active", []), "pending": q.get("pending", []),
            "refused": [r for r in q.get("recent", []) if r.get("state") != "merged"][-5:], "at": q.get("updated_at")}


def reds(tasks: list[dict], agents: dict[str, str], idle_since: dict[str, float], rules: dict, now: float,
         queue: dict | None = None) -> list[dict]:
    """Every red, as {check, key, task?, agent?, why}. agents: name → herdr agent_status; idle_since: name → epoch."""
    w = rules["watch"]
    out = []
    by_id = {t["id"]: t for t in tasks}
    open_tasks = [t for t in tasks if t["state"] not in ("done", "withdrawn")]
    # 1 — idle with something takeable
    for name, status in sorted(agents.items()):
        if status != "idle":
            continue
        since = idle_since.get(name, now)
        if now - since < w["idle_hold_min"] * 60:
            continue
        mine = kura_task.pick(open_tasks, name, rules)
        if mine:
            out.append({"check": "idle_with_open", "key": f"idle:{name}", "agent": name, "task": mine[0]["id"],
                        "why": f"{name} idle {int((now - since) // 60)} min with {len(mine)} takeable (next #{mine[0]['id']})"})
    # 2 — waiting on nothing, or on something that does not move
    names = set(agents) | set(rules.get("stop_hook_agents", [])) | set(w.get("known_agents", [])) | set(HUMANS)
    for t in open_tasks:
        if t["state"] not in ("waiting", "owner_waiting"):
            continue
        if t.get("waits"):              # 0246: what it waits on is data
            if not any(_moves(x, by_id, agents, now) for x in t["waits"]):
                gone = ", ".join(kura_task.wait_text(x) for x in t["waits"])
                out.append({"check": "wait_without_target", "key": f"wait:{t['id']}", "task": t["id"], "agent": t["owner"],
                            "why": f"#{t['id']} waits on what no longer moves ({gone})"})
            continue
        if t["state"] != "waiting":
            continue
        ids, who = targets(t.get("note") or "", names - {t["owner"]})
        ids.discard(t["id"])
        when = until(t.get("note") or "", now)
        if when is not None:            # waiting on a time: fine until it passes
            if when > now:
                continue
            out.append({"check": "wait_without_target", "key": f"wait:{t['id']}", "task": t["id"], "agent": t["owner"],
                        "why": f"#{t['id']} waited for {datetime.fromtimestamp(when, TZ):%m-%d %H:%M}, which has passed"})
            continue
        if not ids and not who:
            out.append({"check": "wait_without_target", "key": f"wait:{t['id']}", "task": t["id"], "agent": t["owner"],
                        "why": f"#{t['id']} waits but names no task (#id) or agent it waits on"})
            continue
        moving_tasks = [i for i in ids if i in by_id and by_id[i]["state"] not in ("done", "withdrawn")]
        moving_who = [n for n in who if n in HUMANS or agents.get(n, "unknown") != "idle"]
        if not moving_tasks and not moving_who:
            gone = ", ".join([f"#{i} done" for i in sorted(ids)] + [f"{n} idle" for n in sorted(who)])
            out.append({"check": "wait_without_target", "key": f"wait:{t['id']}", "task": t["id"], "agent": t["owner"],
                        "why": f"#{t['id']} waits on what no longer moves ({gone})"})
    # 3 — unmoved
    for t in open_tasks:
        hours = (w["unmoved_hours"] if t["state"] in ("testing", "waiting")
                 else w["requested_unmoved_hours"] if t["state"] == "requested" else None)
        at = _ts(t.get("updated_at")) or _ts(t.get("created_at"))
        if hours is None or at is None or now - at < hours * 3600:
            continue
        out.append({"check": "unmoved", "key": f"unmoved:{t['id']}", "task": t["id"], "agent": t["owner"],
                    "why": f"#{t['id']} {t['state']} unmoved {int((now - at) // 3600)} h ({t['owner']})"})
    # 4 — main's red tests (#308): open while main is red, on the test's owner, whatever the task's state
    for t in open_tasks:
        if t.get("requested_by") == "merge-local" and t["title"].startswith(("main で赤: ", "並列だけで赤: ")):
            out.append({"check": "main_red", "key": f"main_red:{t['id']}", "task": t["id"], "agent": t["owner"],
                        "why": f"#{t['id']} {t['title']} — {(t.get('note') or '')[:120]}"})
    # 5 — the merge queue (#392): a refused branch is its queuer's red until they close the task; a long wait is red
    for t in open_tasks:
        if t.get("requested_by") == "merge-queue" and t["title"].startswith("merge の列から外された: "):
            out.append({"check": "merge_refused", "key": f"merge_refused:{t['id']}", "task": t["id"], "agent": t["owner"],
                        "why": f"#{t['id']} {t['title']} — {(t.get('note') or '')[:160]}"})
    limit = w.get("merge_wait_min", 60) * 60
    for r in (queue or {}).get("pending", []):
        if r.get("waiting_s", 0) >= limit:
            out.append({"check": "merge_queue_slow", "key": f"merge_slow:{r['branch']}", "agent": r.get("owner") or None,
                        "why": f"merge の列で {r['branch']} が {r['waiting_s'] // 60} 分待っている (検査中: "
                               f"{', '.join((queue or {}).get('active') or ['-'])})"})
    return out


def agent_status(sources: list[list[str]], run=subprocess.run, seqs: dict | None = None) -> dict[str, str]:
    """name → agent_status from every `herdr … agent list` in the rules (an unreachable source is skipped, not idle).
    seqs, when given, is filled with name → herdr's state_change_seq (it moves with every turn the agent takes)."""
    seen: dict[str, str] = {}
    for argv in sources:
        try:
            r = run(argv, capture_output=True, text=True, timeout=30)
            for a in json.loads(r.stdout or "{}").get("result", {}).get("agents", []):
                if a.get("name"):
                    seen[a["name"]] = a.get("agent_status") or "unknown"
                    if seqs is not None and a.get("state_change_seq") is not None:
                        seqs[a["name"]] = a["state_change_seq"]
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return seen


def track_idle(agents: dict[str, str], path: Path, now: float, seqs: dict | None = None) -> dict[str, float]:
    """Since when each agent has been idle (kept across runs); an agent seen working is forgotten. kura #208: the watch
    looks every 15 minutes, and an agent between two turns at each look was "idle 180 min" while it worked all along —
    if herdr's state_change_seq moved since the last look, the agent took a turn and its idle starts now."""
    try:
        prev = json.loads(path.read_text())
    except (OSError, ValueError):
        prev = {}
    seqs = seqs or {}
    cur, out = {}, {}
    for n, st in agents.items():
        if st != "idle":
            continue
        p = prev.get(n)
        since, seq = (p.get("since"), p.get("seq")) if isinstance(p, dict) else (p, None)
        if since is None or (seq is not None and seqs.get(n) is not None and seqs[n] != seq):
            since = now
        cur[n] = {"since": since, "seq": seqs.get(n)}
        out[n] = since
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cur))
    return out


def write_status(path: Path, found: list[dict], now: float, owner_lane: str | None = None,
                 unit: str = "kura-task-watch", extra: dict | None = None) -> None:
    doc = {"schema": SCHEMA, "unit": unit, "host": os.uname().nodename, "project": "kura",
           **({"owner_lane": owner_lane} if owner_lane else {}),
           "at": datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"),
           "state": "error" if found else "idle",
           "detail": f"{len(found)} red: " + "; ".join(r["why"] for r in found[:5]) if found else "no stalled work",
           "reds": found, **(extra or {})}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def changed(found: list[dict], path: Path) -> tuple[list[dict], list[str]]:
    """(new reds, keys that cleared) against what was last told (remember() records it once the notice went out)."""
    try:
        before = set(json.loads(path.read_text()))
    except (OSError, ValueError):
        before = set()
    now_keys = {r["key"] for r in found}
    return [r for r in found if r["key"] not in before], sorted(before - now_keys)


def remember(found: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted({r["key"] for r in found})))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env", help="agent credentials (as kura_task.py)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--every", type=float, metavar="MIN", help="run again every MIN minutes (the unit); a failed run is "
                    "reported and retried at the next one")
    a = ap.parse_args(argv)
    if a.every and not a.dry_run:
        while True:
            try:
                once(a)
            except (SystemExit, Exception) as exc:      # the API restarting must not end the watcher
                print(f"task-watch: run failed: {exc}", file=sys.stderr, flush=True)
                failed(str(exc))
            time.sleep(a.every * 60)
    return once(a)


def failed(why: str, now: float | None = None) -> None:
    """A run that could not read the table says so (kuralead 12-05: a watcher that breaks and goes quiet is the worst
    case): the lead's status turns error with the reason, so a stale 'no stalled work' is never left standing."""
    rules = kura_task.rules()
    now = time.time() if now is None else now
    write_status(STATE_DIR / "status/kura-task-watch.json",
                 [{"check": "watch_failed", "key": "watch:failed", "why": f"task-watch could not run: {why[:200]}"}],
                 now, rules["watch"].get("owner_lane"))


def once(a) -> int:
    rules = kura_task.rules()
    now = time.time()
    cred = kura_task.credentials(a.env)
    if not a.dry_run:
        try:                            # passed times and done tasks free their waiters first (0246)
            kura_task.call(cred, "POST", "/api/tasks/sweep", allow=(404, 405))
        except SystemExit as exc:
            print(f"task-watch: sweep failed: {exc}", file=sys.stderr, flush=True)
    tasks = kura_task.call(cred, "GET", "/api/tasks")["tasks"]
    seqs: dict = {}
    agents = agent_status(rules["watch"]["agent_sources"], seqs=seqs)
    if a.dry_run:
        idle_since = {n: now - 10 ** 6 for n, s in agents.items() if s == "idle"}
        for r in reds(tasks, agents, idle_since, rules, now):
            print(f"[{r['check']}] {r['why']}")
        return 0
    idle_since = track_idle(agents, STATE_DIR / "task-watch-idle.json", now, seqs)
    queue = merge_queue()
    all_found = reds(tasks, agents, idle_since, rules, now, queue)
    w = rules["watch"]
    lanes = roster_lanes(Path(os.path.expanduser(w.get("roster_repo", "~/review"))))
    groups = route(all_found, lanes, w.get("lead", "kuralead"))
    found = groups.pop(w.get("lead", "kuralead"), [])
    status_dir = STATE_DIR / "status"
    write_status(status_dir / "kura-task-watch.json", found, now, w.get("owner_lane"),
                 extra={"merge_queue": queue} if queue else None)
    for old in status_dir.glob("kura-task-watch@*.json"):        # an owner whose reds all cleared turns idle
        groups.setdefault(old.stem.split("@", 1)[1], [])
    for owner, theirs in sorted(groups.items()):
        write_status(status_dir / f"kura-task-watch@{owner}.json", theirs, now, lanes.get(owner),
                     unit=f"kura-task-watch@{owner}")
    new, cleared = changed(found, STATE_DIR / "task-watch-seen.json")
    still = {r["key"] for r in all_found}
    moved = [k for k in cleared if k in still]          # now another owner's red, not solved (12-05 23:19: "解けた 65")
    cleared = [k for k in cleared if k not in still]
    if new or cleared or moved:
        msg = ("task-watch: " + (f"赤 {len(new)} 件 — " + " / ".join(r["why"] for r in new[:8]) if new else "")
               + (f" 解けた {len(cleared)} 件 ({', '.join(cleared[:8])})" if cleared else "")
               + (f" 持ち主の lane へ移した {len(moved)} 件" if moved else "")
               + f" (あなたへ {len(found)} 件、全体 {len(all_found)} 件)")
        notify = [w.replace("{msg}", msg) for w in rules["watch"]["notify"]]
        try:
            r = subprocess.run(notify, capture_output=True, text=True, timeout=30)
            told = r.returncode == 0 and '"error"' not in (r.stdout or "")
            why = (r.stdout or r.stderr or "").strip()[:200]
        except (OSError, subprocess.SubprocessError) as exc:
            told, why = False, str(exc)[:200]
        if not told:                    # not remembered: the next run tells again (the lead's pane may be busy)
            print(f"task-watch: notice not delivered: {why}", file=sys.stderr, flush=True)
            print(f"{len(found)} red, {len(new)} new, {len(cleared)} cleared (untold)", flush=True)
            return 0
    remember(found, STATE_DIR / "task-watch-seen.json")
    print(f"{len(all_found)} red ({len(found)} to the lead, the rest to {len(groups)} owners' lanes), "
          f"{len(new)} new, {len(cleared)} cleared", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
