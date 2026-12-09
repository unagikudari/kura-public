#!/usr/bin/env python3
"""Claude Code Stop hook: before an agent stops, its next task from the table (#208, owner 12-05:
『毎回 lead がマイクロマネジメントしなければならないの？ task 機能は役に立ってないの？』).

    python3 ~/kura/scripts/task_stop_hook.py           (Stop hook, timeout 10s; scripts/install_task_stop_hook.py puts it in)

Who: --env's KURA_AGENT_USER, else the herdr pane's agent name (HERDR_PANE_ID). It acts only for the rules'
stop_hook_agents — the hook sits in a machine's user settings, which every session there reads, so anyone else
(the lead, Review's agents, an unnamed session) passes through untouched. Reading the table needs no credentials; the
agent's ~/.config/kura/agent/<me>.env, when there is one, gives KURA_URL.

Each decision for a listed agent is one line in ~/.local/state/kura/task-stop-hook.jsonl ({at, agent, decision, task}),
so whether the hook ran for an agent is a record, not a guess (kept to the last 2000 lines).

- Something takeable (scripts/kura_task_rules.json): the agent does not stop — {"decision": "block"} with the task and
  `kura_task.py next`. Not twice in one stop (stop_hook_active): an agent is never held in a loop.
- Nothing takeable: the lead is told once that this agent is free (rules' idle_notify), not again until something
  takeable has been seen in between (~/.local/state/kura/task-idle-<me>.json).
- Anything wrong (no credentials, the API unreachable, a broken rules file): the agent stops as before. Always exit 0.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"


def decide(hook_input: dict, me: str | None, tasks: list[dict] | None, rules: dict, idle_seen: bool) -> tuple[dict | None, str]:
    """(output for Claude Code or None, what to remember: 'busy' | 'idle_notified' | 'idle' | 'skip')."""
    if hook_input.get("stop_hook_active") or not me or tasks is None:
        return None, "skip"
    import kura_task
    queue = kura_task.pick(tasks, me, rules)
    if queue:
        t = queue[0]
        verb = "続きの作業中" if t["state"] == "working" else "次の依頼"
        more = f" (ほかに取れる物 {len(queue) - 1})" if len(queue) > 1 else ""
        return ({"decision": "block",
                 "reason": (f"止まる前に: 表に{verb}があります — #{t['id']} {t['title']}{more}。"
                            "`python3 scripts/kura_task.py next` で取って進めてください。"
                            "人や他の担当を待っているなら、そのタスクを 待ち (待つ相手を note に) か owner待ち にしてから止まる。")},
                "busy")
    return None, ("idle" if idle_seen else "idle_notified")


def pane_agent() -> str | None:
    """The herdr pane's agent name, or None outside herdr."""
    pane = os.environ.get("HERDR_PANE_ID")
    if not pane:
        return None
    exe = os.environ.get("HERDR_BIN_PATH") or "herdr"
    r = subprocess.run([exe, "agent", "list"], capture_output=True, text=True, timeout=3)
    for a in json.loads(r.stdout)["result"]["agents"]:
        if a.get("pane_id") == pane:
            return a.get("name")
    return None


def reader(me: str, env_file: str | None) -> dict:
    """Credentials to read the table: the agent's own file if it has one (its KURA_URL), else the local API, no auth."""
    import kura_task
    path = env_file or (kura_task.AGENT_DIR / f"{me}.env")
    if Path(path).is_file():
        return kura_task.credentials(str(path))
    return {"url": (os.environ.get("KURA_URL") or "http://127.0.0.1:8001").rstrip("/"), "auth": None}


def record(me: str, remember: str, out: dict | None, tasks: list | None, rules: dict) -> None:
    import kura_task
    queue = kura_task.pick(tasks or [], me, rules) if out else []
    line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "agent": me, "decision": remember,
            "task": queue[0]["id"] if queue else None}
    log = STATE_DIR / "task-stop-hook.jsonl"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lines = (log.read_text(encoding="utf-8").splitlines() if log.is_file() else [])[-1999:]
    log.write_text("\n".join(lines + [json.dumps(line, ensure_ascii=False)]) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--env")
    a = p.parse_args(argv)
    try:
        hook_input = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        hook_input = {}
    try:
        import kura_task
        rules = kura_task.rules()
        me = kura_task.whoami(a.env) if a.env else pane_agent()
        if me not in rules.get("stop_hook_agents", []):
            return 0
        tasks = None
        if not hook_input.get("stop_hook_active"):
            tasks = kura_task.call(reader(me, a.env), "GET", "/api/tasks")["tasks"]
        mark = STATE_DIR / f"task-idle-{me}.json"
        idle_seen = mark.exists()
        out, remember = decide(hook_input, me, tasks, rules, idle_seen)
        record(me, remember, out, tasks, rules)
        if remember == "busy" and idle_seen:
            mark.unlink(missing_ok=True)
        elif remember == "idle_notified":
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            mark.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}) + "\n")
            cmd = [w.replace("{me}", me) for w in rules.get("idle_notify", [])]
            if cmd:
                env = dict(os.environ, PATH=f"{Path.home()}/.local/bin:{os.environ.get('PATH', '')}")
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                 start_new_session=True)
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except BaseException:  # noqa: BLE001 — a hook never keeps an agent from stopping
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
