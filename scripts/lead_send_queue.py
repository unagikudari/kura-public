#!/usr/bin/env python3
"""The lead's sends that the receiver refused are kept and sent again (kura #447).

    lead_send_queue.py send AGENT TEXT    send now — what already waits for AGENT goes first; refused, it waits
    lead_send_queue.py flush              send what waits, per agent oldest first (kura-lead-send-flush.timer, 5 min)
    lead_send_queue.py list               what waits

herdr refuses a prompt with agent_blocked while the receiving pane waits on a dialog (a question to the owner, a
permission); the send was lost. A refused or failed send is kept in STATE/lead-send/pending.jsonl with the reason; per
agent the order holds (a newer send waits behind an older one, a flush stops at an agent's first refusal). A resent text
starts 『（再送 — MM-DD HH:MM の送り）』. How each agent is reached is the lead's own file (lead_send.sh's
~/.config/kura/lead-send.json), never this repository.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

CONF = Path(os.environ.get("KURA_LEAD_SEND") or Path.home() / ".config/kura/lead-send.json")
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "lead-send"
PENDING = STATE / "pending.jsonl"
LOG = STATE / "sent.log"


def command(conf: dict, agent: str, text: str) -> list[str]:
    cmd = conf[agent]
    if cmd and cmd[0] == "ssh":       # the remote command is one shell line: the text goes quoted
        return cmd[:-1] + [cmd[-1].replace("{msg}", shlex.quote(text))]
    return [c.replace("{msg}", text) for c in cmd]


def attempt(conf: dict, agent: str, text: str, run=subprocess.run) -> tuple[bool, str]:
    """(delivered, why). herdr says agent_prompted when the prompt went in; agent_blocked when the pane was busy."""
    try:
        r = run(command(conf, agent, text), capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return False, "timed out"
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0 and "agent_blocked" not in out and '"error"' not in out:
        return True, ""
    for why in ("agent_blocked", "agent_not_found", "Connection refused", "Connection timed out", "Could not resolve"):
        if why in out:
            return False, why
    return False, (out.strip().splitlines() or [f"exit {r.returncode}"])[-1][:160]


def _read() -> list[dict]:
    try:
        return [json.loads(l) for l in PENDING.read_text().splitlines() if l.strip()]
    except OSError:
        return []


def _write(rows: list[dict]) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = PENDING.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(PENDING)


def _log(line: str) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(time.strftime("%F %T ") + line + "\n")


def _locked(fn):
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return fn()


def flush(conf: dict, only: str | None = None, run=subprocess.run) -> dict:
    """Send what waits, per agent oldest first, stopping at an agent's first refusal. {agent: (sent, waiting)}."""
    def go():
        rows, keep, out, stopped = _read(), [], {}, set()
        for r in rows:
            a = r["agent"]
            if (only and a != only) or a in stopped:
                keep.append(r); continue
            ok, why = attempt(conf, a, f"（再送 — {r['at']} の送り）{r['text']}", run)
            sent, waiting = out.get(a, (0, 0))
            if ok:
                out[a] = (sent + 1, waiting); _log(f"RESENT {a} (from {r['at']}): {r['text'][:200]}")
            else:
                stopped.add(a); r["why"] = why; r["tries"] = r.get("tries", 0) + 1; keep.append(r)
        for r in keep:
            out[r["agent"]] = (out.get(r["agent"], (0, 0))[0], out.get(r["agent"], (0, 0))[1] + 1)
        _write(keep)
        return out
    return _locked(go)


def send(conf: dict, agent: str, text: str, run=subprocess.run) -> tuple[bool, str]:
    """(delivered now, why). Older sends to the agent go first; refused, the text waits behind them."""
    if agent not in conf:
        raise SystemExit(f"lead-send: no send command for {agent} in {CONF}")
    flush(conf, only=agent, run=run)
    def go():
        rows = _read()
        if any(r["agent"] == agent for r in rows):
            ok, why = False, "waiting behind earlier sends"
        else:
            ok, why = attempt(conf, agent, text, run)
        if not ok:
            rows.append({"agent": agent, "at": time.strftime("%m-%d %H:%M"), "text": text, "why": why, "tries": 1})
            _write(rows)
            _log(f"NOT DELIVERED {agent} ({why}) — kept for resend: {text[:200]}")
        return ok, why
    return _locked(go)


def main(argv: list[str] | None = None) -> int:
    a = argv if argv is not None else sys.argv[1:]
    if not a or a[0] not in ("send", "flush", "list"):
        print(__doc__, file=sys.stderr); return 2
    if a[0] == "list":
        for r in _read():
            print(f"{r['agent']}\t{r['at']}\t{r.get('why', '')}\t{r['text'][:120]}")
        return 0
    try:
        conf = json.loads(CONF.read_text())
    except (OSError, ValueError) as exc:
        print(f"lead-send: cannot read {CONF}: {exc}", file=sys.stderr); return 1
    if a[0] == "flush":
        out = flush(conf)
        if out:
            print(json.dumps(out, ensure_ascii=False))
        return 0
    ok, why = send(conf, a[1], a[2])
    if not ok:
        print(f"lead-send: {a[1]} did not take it ({why}) — kept, sent again within 5 minutes "
              f"(lead_send_queue.py list)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
