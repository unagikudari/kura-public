#!/usr/bin/env python3
"""Put the task Stop hook into this machine's Claude Code user settings (#208, kuralead 12-05: every Kura agent but
the lead). The hook decides per session whom it acts for (scripts/kura_task_rules.json stop_hook_agents), so one
line per machine serves every agent there — Kura's agents do not all work in a Kura checkout.

    python3 ~/kura/scripts/install_task_stop_hook.py            add the line (once; a copy of the settings first)
    python3 ~/kura/scripts/install_task_stop_hook.py --remove   take it out again
    python3 ~/kura/scripts/install_task_stop_hook.py --check    exit 0 when it is in

Other hooks and settings are kept as they are.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

MARK = "scripts/task_stop_hook.py"
# (event, script, its arguments): the stop hook (#208) and, before the agent reads a prompt, the lead's decisions
# becoming tasks (#401, scripts/task_decision.py). Each is added after the hooks already there (Review's stay).
HOOKS = (("Stop", MARK, ""), ("UserPromptSubmit", "scripts/task_decision.py", " hook"))


def entry(home: Path, script: str = MARK, args: str = "") -> dict:
    return {"hooks": [{"type": "command", "timeout": 10,
                       "command": f"python3 {home}/kura/{script}{args}"}]}


def _ours(e: dict, script: str) -> bool:
    return any(script in h.get("command", "") for h in e.get("hooks", []))


def has(settings: dict) -> bool:
    hooks = settings.get("hooks", {})
    return all(any(_ours(e, script) for e in hooks.get(event, [])) for event, script, _ in HOOKS)


def apply(settings: dict, home: Path, remove: bool) -> dict:
    out = json.loads(json.dumps(settings))
    for event, script, args in HOOKS:
        rows = out.setdefault("hooks", {}).setdefault(event, [])
        rows[:] = [e for e in rows if not _ours(e, script)]
        if not remove:
            rows.append(entry(home, script, args))
        if not rows:
            del out["hooks"][event]
    return out


def main(argv=None, home: Path | None = None) -> int:
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group()
    g.add_argument("--remove", action="store_true")
    g.add_argument("--check", action="store_true")
    a = p.parse_args(argv)
    home = home or Path.home()
    path = home / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if a.check:
        print("in" if has(settings) else "not in")
        return 0 if has(settings) else 1
    new = apply(settings, home, a.remove)
    if new == settings:
        print("unchanged")
        return 0
    if path.is_file():
        keep = path.with_name(f"settings.json.before-task-stop-hook-{time.strftime('%Y%m%d%H%M%S')}")
        shutil.copy2(path, keep)
        print(f"copy: {keep}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    print("removed" if a.remove else "added")
    return 0


if __name__ == "__main__":
    sys.exit(main())
