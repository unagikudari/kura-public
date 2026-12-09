#!/usr/bin/env python3
# Description: a decision from the lead becomes a task by itself (#401): the UserPromptSubmit hook and the sender's side
# Kind: operations
# Effects: adds tasks and records decisions on tasks through /api/tasks; appends to ~/.local/state/kura/task-decision.jsonl
"""A decision from the lead becomes a task by itself (#401, docs/notes/task-from-decision.md).

    task_decision.py hook [--env FILE]
        Claude Code UserPromptSubmit hook (scripts/install_task_stop_hook.py puts it in): for the rules'
        stop_hook_agents only, a prompt from the lead that carries a decision is split into items; an item naming an
        open task (#N) records the decision on it, any other item is a new task owned by this agent. The agent is told
        in the same turn. Never blocks the prompt; always exit 0.
    task_decision.py send --agent NAME --text TEXT [--env FILE] [--dry-run]
        the sender's side (scripts/lead_send.sh): the same, for the agent the text is sent to, written with the
        sender's credentials; prints {"made": [...], "noted": [...], "trailer": "..."} — the trailer goes at the end of
        the sent text, and a prompt carrying it makes nothing again on the receiving side.

A prompt is a decision when its first word is the lead's name (rules watch.lead, optionally followed by "(host)") and it
contains one of rules decision.words. The same text twice (a resend) makes nothing new: each text's sha256 is a line in
~/.local/state/kura/task-decision.jsonl with what it made (the last 2000 lines kept).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"
LOG = STATE_DIR / "task-decision.jsonl"
TRAILER = "[積んだ"          # what the sender's side appends; the receiving side then does nothing
DEFAULTS = {"words": ["進めて", "OK", "実装へ", "積んで", "決め", "お願い"], "reopen": ["再開", "やり直し"],
            "area": "ops", "kind": "fix"}
ITEM = re.compile(r"(?:^|\s)\(?([0-9]{1,2})\)\s*")
TASK = re.compile(r"#([0-9]{1,6})\b")
# a task named where a sentence starts begins its own item when there are no (1) (2) markers (12-06: "#415 進めて …
# 次に。#306 了解。#401 了解" is three items, not one recorded on #306)
CLAUSE_TASK = re.compile(r"(?:(?<=^)|(?<=[。.!?！？\n]))\s*(?=#[0-9]{1,6}\b)")
# what is quoted or in brackets is not the sender's word (12-06: a notice quoting 『… 進めて …』 was taken as a decision)
QUOTED = re.compile(r"『[^』]*』|「[^」]*」|“[^”]*”|\"[^\"]*\"|\([^()]*\)|（[^（）]*）|\[[^\]]*\]")


def unquoted(text: str) -> str:
    return QUOTED.sub(" ", text)


def has_word(text: str, words: list[str]) -> bool:
    bare = unquoted(text)
    return any(w in bare for w in words)


def settings(rules: dict) -> dict:
    return {**DEFAULTS, **rules.get("decision", {})}


def is_decision(text: str, lead: str, words: list[str]) -> bool:
    head = text.lstrip()
    if not re.match(rf"{re.escape(lead)}(\s*\([^)]*\))?[\s:：]", head + " "):
        return False
    if TRAILER in text:
        return False
    return has_word(head, words)


def items(text: str, lead: str) -> list[str]:
    """The text after the sender prefix, split on (1) (2) … markers; no markers, one item."""
    body = re.sub(rf"^\s*{re.escape(lead)}(\s*\([^)]*\))?[\s:：]*", "", text, count=1).strip()
    marks = list(ITEM.finditer(body))
    nums = [int(m.group(1)) for m in marks]
    if len(marks) < 2 or nums != list(range(nums[0], nums[0] + len(nums))):
        cuts = [m.end() for m in CLAUSE_TASK.finditer(body) if m.end() > 0]
        if not cuts:
            return [body] if body else []
        bounds = [0] + cuts + [len(body)]   # the text before the first task joins the first item
        parts = [body[a:b].strip() for a, b in zip(bounds, bounds[1:]) if body[a:b].strip()]
        if len(parts) > 1 and not TASK.search(parts[0]):
            parts = [parts[0] + " " + parts[1]] + parts[2:]
        return [ITEMS_SPLIT_ON_TASKS] + parts
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        part = body[m.end():end].strip()
        if part:
            out.append(part)
    return out


ITEMS_SPLIT_ON_TASKS = "\0tasks"   # marks a split on #N: each such item needs its own decision word


def title_of(item: str) -> str:
    first = re.split(r"(?<=[。.!?！？])\s|\n", item.strip(), maxsplit=1)[0]
    return first[:120]


def plan(text: str, rules: dict, tasks: list[dict]) -> list[dict]:
    """[{op: note|add, task?, item}] for a decision; [] for anything else."""
    s, lead = settings(rules), rules.get("watch", {}).get("lead", "")
    if not lead or not is_decision(text, lead, s["words"]):
        return []
    by_id = {t["id"]: t for t in tasks}
    out = []
    parts = items(text, lead)
    own_word = bool(parts) and parts[0] == ITEMS_SPLIT_ON_TASKS
    for item in parts[1:] if own_word else parts:
        if own_word and not has_word(item, s["words"] + s["reopen"]):
            continue                                   # "#306 了解": an acknowledgement, not a decision
        named = [int(n) for n in TASK.findall(unquoted(item)) if int(n) in by_id]
        if not named:
            out.append({"op": "add", "item": item})
            continue
        task = named[0]                                # the item is about the task it names first
        if by_id[task]["state"] not in ("done", "withdrawn"):
            out.append({"op": "note", "task": task, "item": item, "reopen": False})
        elif has_word(item, s["reopen"]):
            out.append({"op": "note", "task": task, "item": item, "reopen": True})
        else:                                          # a decision on a closed task is new work that refers to it
            out.append({"op": "add", "item": item, "follows": task})
    return out


def seen(digest: str) -> dict | None:
    if not LOG.is_file():
        return None
    for line in reversed(LOG.read_text(encoding="utf-8").splitlines()):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("sha256") == digest and r.get("ok"):
            return r
    return None


def remember(entry: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lines = (LOG.read_text(encoding="utf-8").splitlines() if LOG.is_file() else [])[-1999:]
    LOG.write_text("\n".join(lines + [json.dumps(entry, ensure_ascii=False)]) + "\n", encoding="utf-8")


def apply(steps: list[dict], agent: str, lead: str, cred: dict, rules: dict) -> tuple[list[int], list[int]]:
    import kura_task
    s = settings(rules)
    made, noted = [], []
    stamp = time.strftime("%m-%d %H:%M")
    for st in steps:
        if st["op"] == "note":
            t = kura_task.call(cred, "GET", f"/api/tasks/{st['task']}")
            t = t.get("task", t)
            note = f"決め {stamp} ({lead}): {st['item']}" + (f" | {t.get('note')}" if t.get("note") else "")
            change = {"note": note[:4000]}
            if st.get("reopen"):
                change["state"] = "requested"
            kura_task.call(cred, "PATCH", f"/api/tasks/{st['task']}", change)
            noted.append(st["task"])
        else:
            follows = f"#{st['follows']} の続き: " if st.get("follows") else ""
            out = kura_task.call(cred, "POST", "/api/tasks", {
                "area": s["area"], "kind": s["kind"], "title": (follows + title_of(st["item"]))[:120], "owner": agent,
                "requested_by": lead, "state": "requested", "note": (follows + st["item"])[:4000]})
            made.append(out.get("task", out)["id"])
    return made, noted


def trailer(made: list[int], noted: list[int]) -> str:
    parts = [", ".join(f"#{i}" for i in made)] if made else []
    if noted:
        parts.append("決めを記録 " + ", ".join(f"#{i}" for i in noted))
    return f"{TRAILER} {' / '.join(parts)}]" if parts else ""


TASK_REF = re.compile(r"(?<![\w/&])#(\d{1,6})\b")


def answered(text: str, agent: str, lead: str, tasks: list[dict]) -> list[tuple[int, int]]:
    """(task, wait) pairs the lead's text answers (#…, the lead 12-07): a task it names (#N) that the receiving agent
    owns, with a pending wait on the lead (agent:<lead>) — the reply is the answer that wait was for."""
    named = {int(n) for n in TASK_REF.findall(text or "")}
    out = []
    for t in tasks:
        if t["id"] in named and t.get("owner") == agent:
            for w in t.get("waits") or []:
                if w.get("standing") == "pending" and w.get("on_kind") == "agent" and w.get("on_ref") == lead:
                    out.append((t["id"], w["id"]))
    return out


def settle_answered(pairs: list[tuple[int, int]], cred: dict) -> list[int]:
    import kura_task
    done = []
    for task_id, wait_id in pairs:
        try:
            kura_task.call(cred, "POST", f"/api/tasks/{task_id}/waits/{wait_id}",
                           {"standing": "satisfied", "note": "the lead answered (lead_send names it)"})
            done.append(task_id)
        except SystemExit as exc:              # never stops the send
            print(f"task-decision: could not settle #{task_id} wait {wait_id}: {exc}", file=sys.stderr)
    return done


def run(text: str, agent: str, cred: dict, rules: dict, dry: bool = False) -> dict:
    import kura_task
    digest = hashlib.sha256(f"{agent}\n{text}".encode()).hexdigest()
    before = seen(digest)
    if before:
        return {"made": [], "noted": [], "trailer": before.get("trailer", ""), "again": True}
    tasks = kura_task.call(cred, "GET", "/api/tasks")["tasks"]
    lead = rules["watch"]["lead"]
    pairs = answered(text, agent, lead, tasks)
    steps = plan(text, rules, tasks)
    if dry:
        return {"plan": steps, "answers": pairs}
    settled = settle_answered(pairs, cred)
    if not steps:
        return {"made": [], "noted": [], "trailer": "", "settled": settled}
    made, noted = apply(steps, agent, lead, cred, rules)
    out = {"made": made, "noted": noted, "trailer": trailer(made, noted), "settled": settled}
    remember({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "agent": agent, "sha256": digest, "ok": True, **out})
    return out


def hook(env_file: str | None) -> int:
    try:
        hook_input = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    text = hook_input.get("prompt") or ""
    try:
        import kura_task
        from task_stop_hook import pane_agent
        rules = kura_task.rules()
        me = kura_task.whoami(env_file) if env_file else pane_agent()
        if me not in rules.get("stop_hook_agents", []) or not text:
            return 0
        if not is_decision(text, rules.get("watch", {}).get("lead", ""), settings(rules)["words"]):
            return 0
        path = env_file or (kura_task.AGENT_DIR / f"{me}.env")
        if not Path(path).is_file():
            remember({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "agent": me, "ok": False, "why": "no credentials"})
            return 0
        out = run(text, me, kura_task.credentials(str(path)), rules)
    except BaseException as exc:  # noqa: BLE001 - the prompt is never stopped
        remember({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ok": False, "why": f"{type(exc).__name__}: {exc}"[:300]})
        return 0
    if out.get("made") or out.get("noted"):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext":
                          f"task-decision: この決めを表に積んだ — {out['trailer']} (分け方・題が違えば kura_task.py set で直す)"}},
                         ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hook"); h.add_argument("--env")
    s = sub.add_parser("send"); s.add_argument("--agent", required=True); s.add_argument("--text", required=True)
    s.add_argument("--env"); s.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    if a.cmd == "hook":
        return hook(a.env)
    import kura_task
    rules = kura_task.rules()
    print(json.dumps(run(a.text, a.agent, kura_task.credentials(a.env), rules, a.dry_run), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
