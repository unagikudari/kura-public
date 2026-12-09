#!/usr/bin/env python3
# Description: the merge queue (#392): lanes' merges wait in order; one runner merges a batch, runs the suite once, bisects a red
# Kind: operations
# Effects: submit writes a request file and waits for its result; run (kura-merge-queue@.service, started by its .path) holds the merge lock,
#          merges, tests, pushes main and tags, fast-forwards ~/kura, writes results, opens a task for a rejected branch
# Runs-on: the merge host (the canonical checkout's node)
"""Design: docs/notes/merge-queue.md (the lead 12-06: eight branches waited on merge_local.sh's lock at once, each with
its own six-minute suite, and the eighth gave up after 30 minutes).

    merge_queue.py submit <branch> <minor|patch> <description> [--reload] [--no-wait] [--owner AGENT]
        called by merge_local.sh: put the request in the queue (kura-merge-queue@.path starts the runner), wait for the result and print it
        (exit 0 merged, 1 not merged); --no-wait returns at once (the result is in the status and, when refused,
        in a task for --owner)
    merge_queue.py run          the runner (kura-merge-queue@<credential>.service): until the queue is empty
    merge_queue.py status       the queue: waiting, in progress, the last results
    merge_queue.py urgent <branch> --task N --reason WHY
                                the lead's mark (#478): a waiting request leads the next batch, when task N carries an
                                event by the lead; the reason is kept in the request and its result

A batch is the first BATCH waiting requests. Each is merged in order on top of the ones before it by merge_local.sh in
stage mode (its own checks, its own merge commit, version and tag; nothing pushed). One that cannot be staged is
refused at once with merge_local's reason. The suite runs once on the batch's tree and is judged against main's kept
result (#303: only reds the batch adds count). Green: the batch is pushed in one atomic push. Red: the smallest prefix
that adds the red is found by halving; the requests before it are pushed, the one that adds it is refused with its
reds, the rest wait for the next round. A batch whose changes are all documentation (docs/ and markdown outside the
code folders) runs no suite.

Every request names who asks for it, found by submit itself (the lead 12-06): --owner, KURA_AGENT_USER, REVIEW_LANE_ID,
the herdr pane's agent, the `Lane:` trailer of the branch's last commit; with none of them it is not queued — a refusal
has to reach someone. A branch that adds a migration is queued only when its revision is free on main and in the queue
and its down_revision has no other child there (one head) — numbers are checked here, not handed out by hand.
A number can be held before the branch is written (#562): `reserve <rev> --name --task`, `next`, `reservations`,
`release <rev>`; a branch adding a number another lane holds is not queued. A reservation ends when its number is on
main (or by `release`).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BATCH = int(os.environ.get("KURA_MERGE_BATCH", "6"))
# the thermal guard's state (scripts/thermal_guard.py): while it says paused, no suite starts (the lead 12-06, #417:
# the 19:41 peak at 93°C was this runner's suite at 4.5 cores). A state older than THERMAL_FRESH_S is not believed.
THERMAL_STATE = Path(os.environ.get("KURA_MERGE_THERMAL_STATE")
                     or Path.home() / ".local/state/kura-tagger/thermal-guard.json")
THERMAL_FRESH_S, THERMAL_POLL_S = 300, 30
MERGE_LOCAL = HERE / "merge_local.sh"
CODE_DIRS = ("api/", "scripts/", "tests/", "ops/", "release/", "registry/", "schema/", "replication/", "systemd/",
             "tagger/", "web/", "frontend/")


def runtime_base() -> Path:
    rt = os.environ.get("XDG_RUNTIME_DIR") or (f"/run/user/{os.getuid()}" if Path(f"/run/user/{os.getuid()}").is_dir()
                                               else "/tmp")
    return Path(rt) / "kura-wt"


def paths() -> dict[str, Path]:
    wt = Path(os.environ.get("KURA_MERGE_WORKTREE") or runtime_base() / "merge")
    root = Path(os.environ.get("KURA_MERGE_QUEUE") or wt.parent / "merge-queue")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return {"wt": wt, "root": root, "pending": root / "pending", "done": root / "done", "lock": wt.parent / ".merge-local.lock",
            "tdir": wt.parent / "test-gate", "repo": Path(os.environ.get("KURA_MERGE_REPO") or Path.home() / "kura"),
            "status": state / "kura" / "status" / "kura-merge-queue.json",
            "reservations": state / "kura" / "migration-reservations.json"}


def sh(args: list[str], cwd: Path | None = None, env: dict | None = None, timeout: int = 3600) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def git(wt: Path, *args: str) -> subprocess.CompletedProcess:
    return sh(["git", "-C", str(wt), *args], timeout=600)


# --- submit --------------------------------------------------------------------------------------------------------

LANE_TRAILER = "Lane"


def requester(branch: str, explicit: str | None, repo: Path) -> tuple[str | None, str]:
    """Who asks for this merge, and how that was found (the lead 12-06: found here, not left to each lane's habit):
    --owner, KURA_AGENT_USER, REVIEW_LANE_ID, the herdr pane's agent, the `Lane:` trailer of the branch's last commit."""
    for how, who in (("--owner", explicit), ("KURA_AGENT_USER", os.environ.get("KURA_AGENT_USER")),
                     ("REVIEW_LANE_ID", os.environ.get("REVIEW_LANE_ID"))):
        if who and who.strip():
            return who.strip(), how
    try:
        from task_stop_hook import pane_agent
        who = pane_agent()
    except Exception:  # noqa: BLE001 - herdr missing, not answering, or another answer shape: the next way
        who = None
    if who:
        return who, "herdr pane"
    r = subprocess.run(["git", "-C", str(repo), "log", "-1", f"--format=%(trailers:key={LANE_TRAILER},valueonly)", branch],
                       capture_output=True, text=True)
    who = r.stdout.strip().splitlines()[-1].strip() if r.returncode == 0 and r.stdout.strip() else None
    return (who, f"{LANE_TRAILER}: trailer") if who else (None, "")


MIGRATIONS = "api/alembic/versions"
_REV = re.compile(r"""^(revision|down_revision)\s*(?::[^=]*)?=\s*['"]?([^'"\s#]+)""", re.M)


def _revs(text: str) -> dict:
    found = dict(_REV.findall(text))
    down = found.get("down_revision")
    return {"revision": found.get("revision"), "down_revision": None if down in (None, "None") else down}


def main_migrations(repo: Path, ref: str = "origin/main") -> list[dict]:
    r = subprocess.run(["git", "-C", str(repo), "grep", "-E", "^(revision|down_revision)", ref, "--", MIGRATIONS],
                       capture_output=True, text=True)
    by_file: dict[str, list[str]] = {}
    for line in r.stdout.splitlines():
        if not line.startswith(ref + ":"):
            continue
        _, path, rest = line.split(":", 2)
        by_file.setdefault(path, []).append(rest)
    return [dict(_revs("\n".join(v)), file=k) for k, v in by_file.items()]


def branch_migrations(repo: Path, branch: str, ref: str = "origin/main") -> list[dict]:
    """The migrations the branch adds (against its merge base with main)."""
    r = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=A", f"{ref}...{branch}", "--",
                        MIGRATIONS], capture_output=True, text=True)
    out = []
    for f in r.stdout.split():
        if f.endswith(".py"):
            body = subprocess.run(["git", "-C", str(repo), "show", f"{branch}:{f}"], capture_output=True, text=True).stdout
            out.append(dict(_revs(body), file=f))
    return out


def migration_clashes(mine: list[dict], main: list[dict], queued: list[tuple[dict, dict]],
                      reserved: list[dict] = (), owner: str | None = None) -> list[str]:
    """Why these new migrations cannot be queued (the lead 12-06: numbers are not handed out by hand): a revision main
    or a queued request already has, a parent that already has a child there (two heads), or a number another lane
    has reserved (#562)."""
    why = []
    held = {r["revision"]: r for r in reserved if r.get("lane") != owner}
    for m in mine:
        if m["revision"] in held:
            r = held[m["revision"]]
            why.append(f"{m['file']}: revision {m['revision']} is reserved by {r['lane']} (#{r.get('task')}, "
                       f"{r.get('name')}) — merge_queue.py next gives a free one")
    taken = {m["revision"]: f"main ({m['file']})" for m in main}
    parents = {m["down_revision"]: f"main ({m['file']})" for m in main if m["down_revision"]}
    for req, m in queued:
        who = f"{req.get('branch')}, queued by {req.get('owner') or '?'} ({m['file']})"
        taken.setdefault(m["revision"], who)
        if m.get("down_revision"):
            parents.setdefault(m["down_revision"], who)
    known = set(taken)
    for m in mine:
        if m["revision"] in taken:
            why.append(f"{m['file']}: revision {m['revision']} is already {taken[m['revision']]}")
        if m["down_revision"] in parents:
            why.append(f"{m['file']}: {m['down_revision']} already has a child in {parents[m['down_revision']]} — two heads")
        elif m["down_revision"] and m["down_revision"] not in known and not any(
                x["revision"] == m["down_revision"] for x in mine):
            why.append(f"{m['file']}: its parent {m['down_revision']} is neither on main nor queued")
    if why:
        heads = sorted(known - set(parents))
        why.append(f"take the next free number after {', '.join(heads) or '-'} and point down_revision at it"
                   + (f" (reserved: {', '.join(sorted(held))})" if held else ""))
    return why


# --- reservations (#562, the lead 12-07: two lanes wrote 0288) ------------------------------------------------------

def queued_migrations(p: dict, except_branch: str | None = None) -> list[tuple[dict, dict]]:
    out = []
    for f in sorted(p["pending"].glob("*.json")):
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if r.get("branch") != except_branch:
            out += [(r, m) for m in r.get("migrations", [])]
    return out


def reservations(p: dict, main: list[dict] | None = None) -> list[dict]:
    """The held numbers; one whose revision is on main has ended (dropped from the list here)."""
    try:
        rows = json.loads(p["reservations"].read_text()).get("reservations", [])
    except (OSError, ValueError):
        rows = []
    on_main = {m["revision"] for m in (main or [])}
    return [r for r in rows if r.get("revision") not in on_main]


def save_reservations(p: dict, rows: list[dict]) -> None:
    p["reservations"].parent.mkdir(parents=True, exist_ok=True)
    tmp = p["reservations"].with_suffix(".tmp")
    tmp.write_text(json.dumps({"reservations": sorted(rows, key=lambda r: r["revision"])}, ensure_ascii=False, indent=1))
    tmp.replace(p["reservations"])


def next_free(main: list[dict], queued: list[tuple[dict, dict]], held: list[dict]) -> str:
    revs = [m["revision"] for m in main] + [m["revision"] for _, m in queued] + [r["revision"] for r in held]
    nums = [int(r) for r in revs if r and r.isdigit()]
    return f"{(max(nums) if nums else 0) + 1:04d}"


def asker(explicit: str | None) -> str | None:
    """Who holds a reservation: as submit names a requester, without a branch to read a trailer from."""
    for who in (explicit, os.environ.get("KURA_AGENT_USER"), os.environ.get("REVIEW_LANE_ID")):
        if who and who.strip():
            return who.strip()
    try:
        from task_stop_hook import pane_agent
        return pane_agent()
    except Exception:  # noqa: BLE001
        return None


def _numbers(p: dict) -> tuple[list[dict], list[tuple[dict, dict]], list[dict]]:
    subprocess.run(["git", "-C", str(p["repo"]), "fetch", "-q", "origin"], capture_output=True, timeout=120)
    main = main_migrations(p["repo"])
    return main, queued_migrations(p), reservations(p, main)


def reserve(a) -> int:
    p = paths()
    lane = asker(a.owner)
    if not lane:
        print("merge-queue: reserve — nobody is named (KURA_AGENT_USER, REVIEW_LANE_ID, the herdr pane or --owner)",
              file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9]{4}", a.revision) or not re.fullmatch(r"[a-z0-9_]{1,60}", a.name):
        print("merge-queue: reserve <NNNN> --name <snake_case>", file=sys.stderr)
        return 2
    main, queued, held = _numbers(p)
    down = a.down or f"{int(a.revision) - 1:04d}"
    why = []
    if any(m["revision"] == a.revision for m in main):
        why.append(f"{a.revision} is on main")
    why += [f"{a.revision} is in {r.get('branch')}, queued by {r.get('owner')}" for r, m in queued
            if m["revision"] == a.revision]
    why += [f"{a.revision} is reserved by {r['lane']} (#{r.get('task')}, {r.get('name')})" for r in held
            if r["revision"] == a.revision and r["lane"] != lane]
    children = [f"main ({m['file']})" for m in main if m["down_revision"] == down]
    children += [f"{r.get('branch')} (queued)" for r, m in queued if m.get("down_revision") == down]
    children += [f"the reservation {r['revision']} ({r['lane']})" for r in held
                 if r.get("down") == down and r["revision"] != a.revision]
    why += [f"{down} already has a child: {c} — two heads" for c in children]
    if why:
        print(f"merge-queue: {a.revision} not reserved:\n  " + "\n  ".join(why)
              + f"\n  next free: {next_free(main, queued, held)}", file=sys.stderr)
        return 2
    rows = [r for r in held if r["revision"] != a.revision] + [
        {"revision": a.revision, "down": down, "name": a.name, "lane": lane, "task": a.task,
         "since": time.strftime("%Y-%m-%dT%H:%M:%S%z")}]
    save_reservations(p, rows)
    print(f"merge-queue: {a.revision} ({a.name}, down {down}) reserved for {lane} (#{a.task})")
    return 0


def release(a) -> int:
    p = paths()
    lane = asker(a.owner)
    main, _, held = _numbers(p)
    mine = [r for r in held if r["revision"] == a.revision]
    if not mine:
        print(f"merge-queue: {a.revision} is not reserved", file=sys.stderr)
        return 2
    if mine[0]["lane"] != lane and not a.owner_confirmed:
        print(f"merge-queue: {a.revision} is {mine[0]['lane']}'s — release it there, or the lead with "
              "--owner-confirmed", file=sys.stderr)
        return 2
    save_reservations(p, [r for r in held if r["revision"] != a.revision])
    print(f"merge-queue: {a.revision} released")
    return 0


def show_reservations(a) -> int:
    p = paths()
    main, queued, held = _numbers(p)
    save_reservations(p, held)                      # numbers now on main have ended
    for r in held:
        print(f"{r['revision']}  down {r.get('down')}  {r['name']}  {r['lane']}  #{r.get('task')}  since {r.get('since')}")
    print(f"next free: {next_free(main, queued, held)}")
    return 0


def show_next(a) -> int:
    p = paths()
    print(next_free(*_numbers(p)))
    return 0


def submit(a) -> int:
    p = paths()
    owner, how = requester(a.branch, a.owner, p["repo"])
    if not owner:
        print(f"merge-queue: {a.branch} not queued — nobody is named as asking for it. Set KURA_AGENT_USER (or REVIEW_LANE_ID), "
              f"run it from your herdr pane, pass --owner, or end the branch's last commit with a '{LANE_TRAILER}: <name>' "
              "trailer: a merge nobody owns is not queued (a refusal must reach someone).", file=sys.stderr)
        return 2
    p["pending"].mkdir(parents=True, exist_ok=True)
    p["done"].mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns()}-{re.sub(r'[^A-Za-z0-9._-]+', '_', a.branch)[:80]}.json"
    subprocess.run(["git", "-C", str(p["repo"]), "fetch", "-q", "origin"], capture_output=True, timeout=120)
    mine = branch_migrations(p["repo"], a.branch)
    if mine:
        main = main_migrations(p["repo"])
        why = migration_clashes(mine, main, queued_migrations(p, a.branch), reservations(p, main), owner)
        if why:
            print(f"merge-queue: {a.branch} not queued — its migration numbers clash:\n  " + "\n  ".join(why), file=sys.stderr)
            return 2
    req = {"branch": a.branch, "kind": a.kind, "description": a.description, "reload": a.reload,
           "owner": owner, "owner_from": how, "migrations": mine,
           "asked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "name": name}
    tmp = p["pending"] / f".{name}"
    tmp.write_text(json.dumps(req, ensure_ascii=False))
    tmp.rename(p["pending"] / name)
    ahead = len(list(p["pending"].glob("*.json"))) - 1
    print(f"merge-queue: {a.branch} queued ({ahead} ahead) — merge_queue.py status shows the queue", flush=True)
    if a.no_wait:
        return 0
    result = p["done"] / name
    while not result.exists():
        time.sleep(5)
    r = json.loads(result.read_text())
    sys.stdout.write(r.get("log", ""))
    print(f"merge-queue: {a.branch} {r['state']}" + (f" as {r['version']}" if r.get("version") else ""))
    return 0 if r["state"] == "merged" else 1


# --- urgent (#478, design kura-ops:docs/merge-urgent-478.md) --------------------------------------------------------

def lead_marked(task: dict, lead: str) -> bool:
    """Whether the task carries an event written by the lead: the API's authenticated actor, not requested_by."""
    return bool(lead) and any(e.get("actor") == lead for e in task.get("events") or [])


def make_urgent(p: dict, f: Path, mark: dict) -> str:
    """Record the mark in the request and move it to the head ("0" sorts before every time-stamped name)."""
    req = json.loads(f.read_text())
    req.setdefault("name", f.name)
    req["urgent"] = {**mark, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    new = f.name if f.name.startswith("0") else "0" + f.name
    tmp = p["pending"] / f".{new}"
    tmp.write_text(json.dumps(req, ensure_ascii=False))
    tmp.rename(p["pending"] / new)
    if new != f.name:
        f.unlink()
    return new


FIXER_TRIES = 8


def _gate_alone(p: dict):
    """main's judge (the gate copied before any merge): alone(tree, ids) → the ids still red."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("merge_gate_copy", p["tdir"] / "gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.alone


def _compose(p: dict) -> None:
    """Compose the staged pins when the tree knows how (#452's extension_sync --compose-only)."""
    sync = p["wt"] / "scripts/extension_sync.py"
    if sync.exists() and "--compose-only" in sync.read_text():
        sh([sys.executable, str(sync), "--compose-only"], cwd=p["wt"], timeout=900)


def fixer_first(p: dict, alone=None, prepare_=None, stage_=None, compose_=None) -> str | None:
    """The lead 12-06 (#478): when main's result lists failing tests, the waiting request that turns them all green
    leads the next batch, without waiting for the lead. Judged by running main's red tests on main + that one branch.
    Each branch is tried once per main commit (test-gate/fixer/<sha>.json), at most FIXER_TRIES a round, pins and
    branches touching the red tests' files first. Returns the branch moved, or None."""
    sha = git(p["repo"], "rev-parse", "origin/main").stdout.strip()
    main_json = p["tdir"] / "main" / f"{sha}.json"
    mark = p["tdir"] / "fixer" / f"{sha}.json"
    if not sha or not main_json.exists():
        return None
    try:
        before = json.loads(mark.read_text()) if mark.exists() else {}
    except (OSError, ValueError):
        before = {}
    if before.get("fixer"):
        return None                                           # found once for this main: it leads already
    try:
        red = [i for i in json.loads(main_json.read_text()).get("failed", []) if not i.startswith("<")]
    except (OSError, ValueError):
        return None
    if not red:
        return None
    files = {i.split("::", 1)[0] for i in red}
    done_before = set(before.get("tried", []))                 # each branch is tried once per main commit
    reqs = [(f, r) for f in sorted(p["pending"].glob("*.json"))
            if (r := read_request(f)) and not r.get("urgent") and r["branch"] not in done_before]
    if not reqs:
        return None

    def likely(r: dict) -> bool:
        names = set(git(p["repo"], "diff", "--name-only", f"origin/main...{r['branch']}").stdout.split())
        return "release/extension_sources.json" in names or bool(names & files)

    ordered = [x for x in reqs if likely(x[1])] + [x for x in reqs if not likely(x[1])]
    alone = alone or _gate_alone(p)
    prepare_, stage_, compose_ = prepare_ or prepare, stage_ or stage, compose_ or _compose
    tried, found = [], None
    try:
        for f, r in ordered[:FIXER_TRIES]:
            tried.append(r["branch"])
            prepare_(p)
            staged, _ = stage_(p, [(f.name, r)])
            if not staged:
                continue
            compose_(p)
            if not alone(p["wt"], red):
                found = (f, r)
                break
    finally:
        git(p["wt"], "merge", "--abort")
        git(p["wt"], "reset", "-q", "--hard", "origin/main")
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps({"main": sha, "red": red, "tried": sorted(done_before | set(tried)), "fixer": found[1]["branch"] if found else None,
                                "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, ensure_ascii=False))
    if not found:
        return None
    make_urgent(p, found[0], {"reason": f"turns main's red green: {', '.join(red)[:240]}", "task": None, "lead": None,
                              "by": "the queue"})
    return found[1]["branch"]


def urgent(a, fetch=None) -> int:
    """Move a waiting request to the head of the next batch, on the lead's task and with a reason; recorded."""
    p = paths()
    reason = (a.reason or "").strip()
    if not reason or len(reason) > 300:
        print("merge-queue: urgent needs --reason (why now, at most 300 characters)", file=sys.stderr)
        return 2
    lead = json.loads((HERE / "kura_task_rules.json").read_text())["watch"]["lead"]
    if fetch is None:
        sys.path.insert(0, str(HERE))
        import kura_task
        cred = kura_task.credentials(os.environ.get("KURA_AGENT_ENV"))
        fetch = lambda n: kura_task.call(cred, "GET", f"/api/tasks/{n}", allow=(404,))
    task = fetch(a.task)
    if task.get("_status") == 404 or not lead_marked(task, lead):
        print(f"merge-queue: #{a.task} carries no event by the lead — urgent is the lead's mark (the lead writes the task)",
              file=sys.stderr)
        return 2
    mine = [f for f in sorted(p["pending"].glob("*.json")) if json.loads(f.read_text()).get("branch") == a.branch]
    if not mine:
        print(f"merge-queue: {a.branch} is not waiting in the queue", file=sys.stderr)
        return 2
    make_urgent(p, mine[0], {"reason": reason, "task": a.task, "lead": lead,
                             "by": os.environ.get("KURA_AGENT_USER") or os.environ.get("USER") or "?"})
    print(f"merge-queue: {a.branch} is urgent (#{a.task}: {reason}) — it leads the next batch")
    return 0


# --- run -----------------------------------------------------------------------------------------------------------

def finish(p: dict, name: str, req: dict, state: str, log: str, **extra) -> None:
    out = {**req, "state": state, "log": log, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}
    asked = req.get("name") or name          # the submitter waits for done/<the name it was queued under> (#478)
    tmp = p["done"] / f".{asked}"
    tmp.write_text(json.dumps(out, ensure_ascii=False))
    tmp.rename(p["done"] / asked)
    (p["pending"] / name).unlink(missing_ok=True)
    if state != "merged":
        tell(req, state, log)
    write_status(p)


def tell(req: dict, state: str, log: str) -> None:
    """A refused branch becomes a task for whoever asked (the lead 12-06: its owner hears of it without asking)."""
    env_file = os.environ.get("KURA_MERGE_TASK_ENV")
    if not env_file:
        return
    owner = req.get("owner") or credential_user(env_file)   # nobody named: the runner's own user holds it
    if not owner:
        return
    reason = " / ".join(line.strip() for line in log.strip().splitlines()[-6:])[:900]
    for who in dict.fromkeys([owner, credential_user(env_file)]):   # an owner the table does not know: the runner's
        if not who:
            continue
        r = sh([sys.executable, str(HERE / "kura_task.py"), "--env", env_file, "add", "--area", "merge", "--kind", "fix",
                "--owner", who, "--requested-by", "merge-queue", "--title", f"merge の列から外された: {req['branch']}",
                "--note", f"{state} (queued by {owner}): {reason}"], timeout=60)
        if r is None or r.returncode == 0:
            return


def credential_user(env_file: str) -> str:
    try:
        for line in Path(env_file).read_text().splitlines():
            k, _, v = line.strip().removeprefix("export ").partition("=")
            if k.strip() == "KURA_AGENT_USER":
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def prepare(p: dict) -> None:
    wt = p["wt"]
    if not (wt / ".git").exists():
        git(p["repo"], "worktree", "prune")
        r = git(p["repo"], "worktree", "add", "-q", "--detach", str(wt), "origin/main")
        if r.returncode:
            raise RuntimeError(f"cannot make the merge worktree: {r.stderr.strip()[:200]}")
    for args in (("fetch", "-q", "origin"), ("checkout", "-q", "--detach", "origin/main"), ("reset", "-q", "--hard", "origin/main")):
        r = git(wt, *args)
        if r.returncode:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
    for tag in git(wt, "tag", "--no-merged", "origin/main").stdout.split():   # tags a refused batch left behind
        if not git(wt, "ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/{tag}").returncode == 0:
            git(wt, "tag", "-d", tag)
    if (wt / "scripts/extension_sync.py").exists():
        sh([sys.executable, "scripts/extension_sync.py"], cwd=wt, timeout=900)


def stage(p: dict, items: list[tuple[str, dict]]) -> tuple[list[tuple[str, dict, str]], list[tuple[str, dict, str]]]:
    """Merge each request on top of the ones before it (merge_local.sh in stage mode). Returns (staged, refused)."""
    staged, refused = [], []
    env = dict(os.environ, KURA_MERGE_STAGE="1", KURA_MERGE_WORKTREE=str(p["wt"]))
    for name, req in items:
        r = sh(["bash", str(MERGE_LOCAL), req["branch"], req["kind"], req["description"]], env=env, timeout=1800)
        log = r.stdout + r.stderr
        m = re.search(r"^merge-local: staged [0-9a-f]+ as (\S+)$", r.stdout, re.M)
        (staged.append((name, req, m.group(1))) if r.returncode == 0 and m else refused.append((name, req, log)))
    return staged, refused


def docs_only(p: dict) -> bool:
    files = git(p["wt"], "diff", "--name-only", "origin/main", "HEAD").stdout.split()
    return bool(files) and all(
        f in ("VERSION", "CHANGELOG.md") or (f.endswith(".md") and not f.startswith(CODE_DIRS)) or f.startswith("docs/")
        for f in files)


def main_result(p: dict) -> Path:
    """main's kept suite result (merge_local keeps one per main commit); run once when missing."""
    p["tdir"].joinpath("main").mkdir(parents=True, exist_ok=True)
    sha = git(p["wt"], "rev-parse", "origin/main").stdout.strip()
    out = p["tdir"] / "main" / f"{sha}.json"
    if not out.exists():
        gate = p["tdir"] / "gate.py"
        r = sh([sys.executable, str(gate), "run", str(p["wt"]), f"{out}.part"])
        if r.returncode:
            raise RuntimeError("the suite could not be run on main")
        Path(f"{out}.part").rename(out)
    return out


def compose_staged(wt: Path) -> str | None:
    """Compose the staged tree at its own pins before its suite (kura #452): a branch that moves a pin is tested with
    the extension it pins, not main's. prepare() composed main's pins; the units' links are not touched here.
    None when composed (or nothing to do); the reason otherwise."""
    sync = wt / "scripts/extension_sync.py"
    if not sync.exists() or "--compose-only" not in sync.read_text():
        return None
    r = sh([sys.executable, "scripts/extension_sync.py", "--compose-only"], cwd=wt, timeout=900)
    return None if r.returncode == 0 else (r.stdout + r.stderr)[-600:]


def suite(p: dict, main: Path) -> tuple[bool, str, Path | None]:
    """Run the suite on the worktree's HEAD and judge it against main. (green, log, result file)."""
    if docs_only(p):
        return True, "merge-queue: documentation only — no suite run\n", main   # docs change no test: main's result stands
    out = p["tdir"] / "merged.json"
    gate = p["tdir"] / "gate.py"
    pinned = compose_staged(p["wt"])
    if pinned is not None:
        return False, "merge-queue: the staged pins could not be composed — the suite would not test what they bring\n" + pinned, None
    r = sh([sys.executable, str(gate), "run", str(p["wt"]), str(out)])
    if r.returncode:
        return False, "merge-queue: the suite could not be run\n" + r.stdout + r.stderr, None
    c = sh([sys.executable, str(gate), "compare", str(main), str(out), str(p["wt"])])
    return c.returncode == 0, c.stdout + c.stderr, out


# kura #538 (the lead 12-07): files that change how the suite runs or judges. A batch is judged by the gate copied from
# main BEFORE it, so when the batch changes one of these, its result says nothing about the new main under its own gate.
# Three times on 12-06/07 such a stale result blamed main's own red on the next branches (the extension compose, the
# suite's tree path). Then the result is not kept, and the next batch measures main itself first (main_result).
TEST_ENV = ("scripts/merge_queue.py", "scripts/merge_test_gate.py", "scripts/merge_local.sh", "scripts/extension_sync.py",
            "scripts/compose_extensions.py", "tests/conftest.py", "tests/full_schema.py", "api/requirements.lock")


def touches_test_env(wt: Path, base: str, head: str = "HEAD") -> list[str]:
    """The TEST_ENV files the commits base..head change."""
    r = git(wt, "diff", "--name-only", f"{base}..{head}")
    return sorted(set(r.stdout.split()) & set(TEST_ENV)) if r.returncode == 0 else list(TEST_ENV)


def push(p: dict, staged: list[tuple[str, dict, str]], result: Path | None, log: str) -> None:
    wt = p["wt"]
    base = git(wt, "rev-parse", "origin/main").stdout.strip()
    tags = [f"refs/tags/v{v}" for _, _, v in staged]
    r = sh(["nice", "-n", "19", "git", "-C", str(wt), "push", "-q", "--atomic", "origin", "HEAD:refs/heads/main", *tags],
           timeout=600)
    if r.returncode:
        raise RuntimeError(f"push failed: {r.stderr.strip()[:300]}")
    git(wt, "fetch", "-q", "origin")
    head = git(wt, "rev-parse", "HEAD").stdout.strip()
    repo = p["repo"]
    if git(repo, "branch", "--show-current").stdout.strip() == "main":
        git(repo, "fetch", "-q", "origin")
        git(repo, "merge", "-q", "--ff-only", "origin/main")
        if (repo / "scripts/extension_sync.py").exists():
            sh([sys.executable, "scripts/extension_sync.py"], cwd=repo, timeout=900)
    changed = touches_test_env(wt, base, head) if base else list(TEST_ENV)
    if changed:          # kura #538: judged by the old gate — the next batch measures the new main itself
        log += f"merge-queue: this batch changes how the suite runs ({', '.join(changed)}); main is measured again " \
               "before the next batch\n"
        result = None
    if result is not None:   # the batch's result is the next main's (merge_local keeps the newest 30)
        keep = p["tdir"] / "main" / f"{head}.json"
        Path(f"{keep}.part").write_text(result.read_text())
        Path(f"{keep}.part").rename(keep)
    for name, req, version in staged:
        finish(p, name, req, "merged", log + f"merged and pushed as {version}\n", version=version, sha=head)
    if any(req.get("reload") for _, req, _ in staged) and (repo / "scripts/kura_api_reload.py").exists():
        sh([sys.executable, "scripts/kura_api_reload.py"], cwd=repo, timeout=1800)


def batch(p: dict, items: list[tuple[str, dict]]) -> None:
    prepare(p)
    (p["tdir"]).mkdir(parents=True, exist_ok=True)
    gate_src = p["wt"] / "scripts/merge_test_gate.py"
    if gate_src.exists():
        (p["tdir"] / "gate.py").write_text(gate_src.read_text())   # main's judge, copied before any merge
    main = main_result(p) if gate_src.exists() else None
    staged, refused = stage(p, items)
    for name, req, log in refused:
        finish(p, name, req, "refused", log)
    if not staged:
        return
    write_status(p, active=[req["branch"] for _, req, _ in staged])
    green, log, result = suite(p, main) if main else (True, "", None)
    if green:
        push(p, staged, result, log)
        return
    # red: the smallest prefix that adds it
    lo, hi, kept = 1, len(staged), {}
    while lo < hi:
        mid = (lo + hi) // 2
        prepare(p)
        sub, _ = stage(p, [(n, r) for n, r, _ in staged[:mid]])
        ok, sublog, res = suite(p, main)
        if ok:
            lo, kept[mid] = mid + 1, (sub, sublog, res)
        else:
            hi, log = mid, sublog
    culprit = staged[lo - 1]
    if lo > 1:
        prepare(p)
        sub, _ = stage(p, [(n, r) for n, r, _ in staged[:lo - 1]])
        good = kept.get(lo - 1)
        ok, sublog, res = (True, good[1], good[2]) if good else suite(p, main)
        if ok:
            push(p, sub, res, sublog)
    finish(p, culprit[0], culprit[1], "refused", log)
    # the requests after the culprit stay in pending/ for the next round


def read_request(f: Path) -> dict | None:
    """A queue file's JSON, or None when it cannot be read (gone, a dangling link, broken JSON): the lead 12-06, one
    broken file must not fail a round — it is skipped and named in the status."""
    try:
        r = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return r if isinstance(r, dict) and "branch" in r else None


def set_aside(p: dict, name: str) -> None:
    bad = p["pending"] / name
    if bad.exists() or bad.is_symlink():
        (p["root"] / "unreadable").mkdir(exist_ok=True)
        bad.rename(p["root"] / "unreadable" / name)


def write_status(p: dict, active: list[str] | None = None, note: str | None = None) -> None:
    now = time.time()
    pending, unreadable = [], []
    for f in sorted(p["pending"].glob("*.json")):
        r = read_request(f)
        if r is None:
            unreadable.append(f"pending/{f.name}")
            continue
        try:
            waited = int(now - int(f.name.split("-", 1)[0]) / 1e9)
        except ValueError:
            waited = 0
        pending.append({"branch": r["branch"], "owner": r.get("owner"), "asked_at": r.get("asked_at"),
                        "waiting_s": waited,
                        **({"urgent": r["urgent"]} if r.get("urgent") else {})})
    recent = []
    for f in sorted(p["done"].glob("*.json"))[-20:]:
        r = read_request(f)
        if r is None or "state" not in r:
            unreadable.append(f"done/{f.name}")
            continue
        recent.append({k: r.get(k) for k in ("branch", "owner", "state", "version", "finished_at", "urgent")}
                      | {"reason": " / ".join(r.get("log", "").strip().splitlines()[-3:])[:300] if r["state"] != "merged" else ""})
    p["status"].parent.mkdir(parents=True, exist_ok=True)
    tmp = p["status"].with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema": "kura-status/1", "app": "kura-merge-queue",
                               "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "active": active or [],
                               "pending": pending, "recent": recent, **({"note": note} if note else {}),
                               **({"unreadable": unreadable + [f"unreadable/{f.name}" for f in
                                                                sorted((p["root"] / "unreadable").glob("*"))]}
                                  if unreadable or (p["root"] / "unreadable").is_dir() else {})},
                              ensure_ascii=False, indent=1))
    tmp.replace(p["status"])


def thermal_paused(state: Path | None = None, now: float | None = None) -> bool:
    """True while the guard says paused and said so recently; no state, an old one or an unreadable one is not hot."""
    try:
        s = json.loads((state or THERMAL_STATE).read_text())
    except (OSError, ValueError):
        return False
    fresh = (now if now is not None else time.time()) - float(s.get("observed_at") or 0) <= THERMAL_FRESH_S
    return bool(s.get("paused")) and fresh


def wait_cool(p: dict, sleep=time.sleep) -> int:
    """Wait while the guard is paused; the status says so. Returns the seconds waited."""
    waited = 0
    while thermal_paused():
        if waited == 0:
            write_status(p, note="waiting: the thermal guard is paused (no suite starts while primary is hot)")
        sleep(THERMAL_POLL_S)
        waited += THERMAL_POLL_S
    return waited


def run(_a) -> int:
    p = paths()
    for d in ("pending", "done"):
        p[d].mkdir(parents=True, exist_ok=True)
    p["lock"].parent.mkdir(parents=True, exist_ok=True)
    with open(p["lock"], "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)          # the one holder; a direct merge_local (tests) waits here too
        while True:
            try:
                fixer_first(p)
            except Exception as exc:  # noqa: BLE001 - the search must never stop the queue
                write_status(p, note=f"the fixer search failed: {exc}")
            names = sorted(f.name for f in p["pending"].glob("*.json"))[:BATCH]
            write_status(p)
            if not names:
                return 0
            items = []
            for n in names:
                r = read_request(p["pending"] / n)
                if r is None:      # set aside (kept, named in the status), so it never holds a slot again
                    set_aside(p, n)
                else:
                    items.append((n, r))
            if not items:
                continue
            wait_cool(p)
            try:
                batch(p, items)
            except Exception as exc:  # noqa: BLE001 - one broken round must not strand the queue
                for name, req in items:
                    if (p["pending"] / name).exists():
                        finish(p, name, req, "failed", f"merge-queue: the round failed: {exc}\n")
            finally:
                git(p["wt"], "merge", "--abort")
                git(p["wt"], "reset", "-q", "--hard", "origin/main")


def status(_a) -> int:
    p = paths()
    try:
        s = json.loads(p["status"].read_text())
    except (OSError, ValueError):
        print("merge-queue: no status yet")
        return 0
    print("in progress: " + (", ".join(s["active"]) or "-") + (f" — {s['note']}" if s.get("note") else ""))
    for r in s["pending"]:
        u = r.get("urgent") or {}
        mark = f"  URGENT ({'#' + str(u['task']) if u.get('task') else u.get('by')}): {u.get('reason')}" if u else ""
        print(f"waiting  {r['branch']}  ({r['waiting_s'] // 60} min, {r.get('owner') or '?'}){mark}")
    for r in s["recent"][-8:]:
        print(f"{r['state']:<8} {r['branch']}  {r.get('version') or ''}  {r.get('reason') or ''}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("branch"); s.add_argument("kind", choices=("minor", "patch")); s.add_argument("description")
    s.add_argument("--reload", action="store_true"); s.add_argument("--no-wait", action="store_true")
    s.add_argument("--owner")
    u = sub.add_parser("urgent")
    u.add_argument("branch"); u.add_argument("--task", type=int, required=True); u.add_argument("--reason", required=True)
    sub.add_parser("run"); sub.add_parser("status")
    rv = sub.add_parser("reserve")
    rv.add_argument("revision"); rv.add_argument("--name", required=True); rv.add_argument("--task", type=int, required=True)
    rv.add_argument("--down"); rv.add_argument("--owner")
    rl = sub.add_parser("release")
    rl.add_argument("revision"); rl.add_argument("--owner"); rl.add_argument("--owner-confirmed", action="store_true")
    sub.add_parser("reservations"); sub.add_parser("next")
    a = ap.parse_args(argv)
    return {"submit": submit, "urgent": urgent, "run": run, "status": status, "reserve": reserve, "release": release,
            "reservations": show_reservations, "next": show_next}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
