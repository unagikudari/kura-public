#!/usr/bin/env python3
"""The owner's pending steps, in one place (kura-ops #490, the lead 12-07; design kura-ops:docs/owner-actions.md).

    kura_owner.py pending           the steps ready now, in order (number, task, machine, folder, the line, what to
                                    check); below them the ones not ready yet, with why
    kura_owner.py run <id>          show the step, refuse on another machine, ask y/N, run the line in its folder in
                                    this terminal (sudo asks as usual), record the exit code and the time — never the
                                    output — and print what to check
    kura_owner.py done <id>         record a physical step (power, network) as done after doing it
    kura_owner.py skip <id>         record a step as not needed

Agents write the steps with kura_task.py owner-action. Credentials as kura_task.py (an agent file, else the machine
key, writing as "owner").
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kura_task  # noqa: E402

PENDING = "/api/tasks/owner-actions/pending"


def where(s: dict) -> str:
    return f"{s['node']}" + (f":{s['cwd']}" if s.get("cwd") else "")


def show(s: dict) -> str:
    line = s["command"] if s["kind"] == "command" else "(by hand)"
    return (f"  [{s['id']}] #{s['task_id']} {s['title'][:60]}\n"
            f"       where:  {where(s)}\n"
            f"       {'type' if s['kind'] == 'command' else 'do'}:   {line}\n"
            f"       check:  {s['check_text']}")


def this_node() -> str:
    return os.environ.get("KURA_NODE") or socket.gethostname().split(".", 1)[0].lower()


def find(cred: dict, action_id: int) -> dict | None:
    return next((s for s in kura_task.call(cred, "GET", PENDING)["steps"] if s["id"] == action_id), None)


def record(cred: dict, action_id: int, state: str, by: dict, **extra) -> dict:
    return kura_task.call(cred, "POST", f"/api/tasks/owner-actions/{action_id}/result", {"state": state, **extra, **by})


def main(argv: list[str] | None = None, ask=input, run=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", help="an agent credential file (default: as kura_task.py)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending")
    for c in ("run", "done", "skip"):
        sub.add_parser(c).add_argument("id", type=int)
    a = ap.parse_args(argv)
    cred = kura_task.credentials(a.env)
    by = {} if cred["auth"] else {"by": "owner"}
    if a.cmd == "pending":
        steps = kura_task.call(cred, "GET", PENDING)["steps"]
        ready = [s for s in steps if s["ready"]]
        print(f"ready ({len(ready)}):" if ready else "nothing ready for you.")
        for s in ready:
            print(show(s))
        later = [s for s in steps if not s["ready"]]
        if later:
            print(f"\nnot ready yet ({len(later)}):")
            for s in later:
                print(f"  [{s['id']}] #{s['task_id']} {where(s)} — {s['not_ready']}")
        return 0
    s = find(cred, a.id)
    if s is None:
        print(f"step {a.id} is not pending (kura_owner.py pending lists them)", file=sys.stderr)
        return 2
    if not s["ready"]:
        print(f"step {a.id} is not ready: {s['not_ready']}", file=sys.stderr)
        return 2
    if a.cmd == "skip":
        record(cred, a.id, "skipped", by)
        print(f"step {a.id} recorded as not needed")
        return 0
    if a.cmd == "done":
        if s["kind"] != "physical":
            print(f"step {a.id} is a line to type: kura_owner.py run {a.id}", file=sys.stderr)
            return 2
        out = record(cred, a.id, "ran", by)
        print(f"step {a.id} recorded as done" + ("; the task is back in 依頼" if out.get("returned") else ""))
        return 0
    if s["kind"] != "command":
        print(f"step {a.id} is done by hand: do it, then kura_owner.py done {a.id}", file=sys.stderr)
        return 2
    if s["node"] != this_node():
        print(f"step {a.id} runs on {s['node']}, this is {this_node()}: run it there", file=sys.stderr)
        return 2
    print(show(s))
    if ask("run it now? [y/N] ").strip().lower() != "y":
        print("not run")
        return 1
    cwd = Path(os.path.expanduser(s["cwd"])) if s.get("cwd") else None
    t0 = time.monotonic()
    rc = run(["bash", "-c", s["command"]], cwd=cwd).returncode
    took = int(time.monotonic() - t0)
    out = record(cred, a.id, "ran" if rc == 0 else "failed", by, exit_code=rc, duration_s=took)
    print(f"\nexit {rc}, {took} s — recorded." + (" The task is back in 依頼." if out.get("returned") else ""))
    print(f"check: {s['check_text']}")
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
