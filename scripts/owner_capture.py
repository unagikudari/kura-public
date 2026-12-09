#!/usr/bin/env python3
# Description: put every request the owner types into Kura's task table, from Claude Code's UserPromptSubmit hook
# Kind: hook (UserPromptSubmit, kuralead's Claude Code on nodeb)
# Effects: appends to ~/.local/state/kura/owner-capture/spool.jsonl, then POSTs spooled requests to /api/tasks
# Runs-on: nodeb (any node with an agent credential)
"""The owner's requests must not live only in a conversation (owner 2026-12-05 「仕組みで解決しろ。エージェントの賢さを
頼みにするな」, kuralead): every prompt the owner types becomes a task — state 依頼, owner kuralead (not yet assigned),
requested_by owner, kind 未分類 (untriaged: kuralead sorts it before anyone works on it), title = the first 80
characters, note = the whole text.

Not the owner's words, so not captured:
* an agent's report pasted or relayed in — the prompt starts with an agent's name (kura-cc-…, primary-cc-2, kawalead より,
  kura-ops, kura-comfy-lab, kura-pr) or with a cross-session message / task notification tag;
* a prompt that is nothing but <pasted_content …>…</pasted_content> blocks;
* the watch's fixed text (starts with 「kuralead 見張り」);
* a short acknowledgement (はい / 了解 / OK / それでいい …): 6 characters or fewer.

Never in the owner's way: the hook prints nothing, always exits 0, and is done within 2 seconds. The prompt is first
written to the spool (local, durable), then the spool is sent; what does not reach Kura in time stays there for the next
prompt. Credential: ~/.config/kura/agent/kuralead.env (KURA_AGENT_USER / KURA_AGENT_TOKEN / KURA_URL), or the file
named by OWNER_CAPTURE_ENV.

    echo '{"prompt": "...", "session_id": "..."}' | scripts/owner_capture.py      (the hook)
    scripts/owner_capture.py --flush                                              send the spool now, say what happened
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:   # kura-bound requests carry this node's machine key (X-Api-Key) like every raw caller; the hook never fails on it
    from kura_http_key import install_api_key_opener  # noqa: E402
    install_api_key_opener()
except Exception:  # noqa: BLE001 — a prompt is never blocked: without the opener the request goes as before
    pass

BUDGET = 2.0                     # seconds the hook may take in all
TITLE_CHARS = 80
AGENT_PREFIXES = ("kura-cc-", "primary-cc-2", "kawalead より", "kura-ops", "kura-comfy-lab", "kura-pr")
TAG_PREFIXES = ("<cross-session-message", "<task-notification")
WATCH_PREFIX = "kuralead 見張り"
SHORT = 6
PASTED = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.S)


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "kura" / "owner-capture"


def is_owner_request(prompt: str) -> bool:
    text = (prompt or "").strip()
    if not text:
        return False
    if text.startswith(AGENT_PREFIXES) or text.startswith(TAG_PREFIXES) or text.startswith(WATCH_PREFIX):
        return False
    if not PASTED.sub("", text).strip():
        return False
    if len(re.sub(r"[\s。、．，,.!！?？…〜~ー\-]+", "", text)) <= SHORT:
        return False
    return True


def task_for(prompt: str, session_id: str | None, at: float) -> dict:
    text = prompt.strip()
    first = " ".join(text.split())
    title = first if len(first) <= TITLE_CHARS else first[:TITLE_CHARS - 1] + "…"
    key = hashlib.sha256(f"{session_id}\0{text}".encode()).hexdigest()[:12]
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
    note = f"{text}\n\n(owner_capture {stamp} session {session_id or '?'} key {key})"
    return {"area": "owner", "title": title, "owner": "kuralead", "state": "requested", "requested_by": "owner",
            "kind": "untriaged", "note": note, "_key": key}


def credentials() -> dict | None:
    path = Path(os.environ.get("OWNER_CAPTURE_ENV") or Path.home() / ".config/kura/agent/kuralead.env")
    try:
        env = {}
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
    except OSError:
        return None
    if not (env.get("KURA_AGENT_USER") and env.get("KURA_AGENT_TOKEN") and env.get("KURA_URL")):
        return None
    pair = f"{env['KURA_AGENT_USER']}:{env['KURA_AGENT_TOKEN']}".encode()
    return {"url": env["KURA_URL"].rstrip("/"), "auth": "Token " + base64.b64encode(pair).decode()}


def post(cred: dict, task: dict, timeout: float) -> bool:
    body = {k: v for k, v in task.items() if not k.startswith("_")}
    req = urllib.request.Request(cred["url"] + "/api/tasks", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "Authorization": cred["auth"]})
    try:
        with urllib.request.urlopen(req, timeout=max(timeout, 0.1)) as r:
            return 200 <= r.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def flush(deadline: float, send=post) -> tuple[int, int]:
    """Send the spool in order until the deadline; keep what was not sent. (sent, left)"""
    d = state_dir()
    spool = d / "spool.jsonl"
    if not spool.exists():
        return 0, 0
    with open(d / "spool.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0, -1                      # another prompt is sending; it will take these
        lines = [l for l in spool.read_text(encoding="utf-8").splitlines() if l.strip()]
        cred = credentials() if lines else None
        sent = 0
        if cred:
            for l in lines:
                left = deadline - time.monotonic()
                if left < 0.2:
                    break
                try:
                    task = json.loads(l)
                except ValueError:
                    sent += 1                 # a broken line can never be sent; do not keep it forever
                    continue
                if not send(cred, task, left - 0.1):
                    break
                sent += 1
        rest = lines[sent:]
        tmp = spool.with_suffix(".tmp")
        tmp.write_text("".join(l + "\n" for l in rest), encoding="utf-8")
        os.replace(tmp, spool)
        return sent, len(rest)


def capture(payload: dict, now: float | None = None) -> bool:
    """Spool the prompt if it is the owner's request. True when spooled."""
    prompt = payload.get("prompt") or ""
    if not is_owner_request(prompt):
        return False
    task = task_for(prompt, payload.get("session_id"), time.time() if now is None else now)
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "spool.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(task, ensure_ascii=False) + "\n")
    return True


def main(argv: list[str]) -> int:
    start = time.monotonic()
    if argv[1:2] == ["--flush"]:
        sent, left = flush(start + 30)
        print(f"owner-capture: sent {sent}, left {left}")
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        capture(payload if isinstance(payload, dict) else {})
    except Exception as exc:                  # never stop the owner's prompt
        print(f"owner-capture: {type(exc).__name__}: {exc}", file=sys.stderr)
    try:
        flush(start + BUDGET - 0.2)
    except Exception as exc:
        print(f"owner-capture: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
