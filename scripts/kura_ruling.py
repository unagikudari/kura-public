#!/usr/bin/env python3
# Description: the owner's rulings (ruling table, #324): add one (a lead transcription or a lane's own), add a JSONL file, list
# Kind: manual
# Effects: add / add-file write rows through POST /api/rulings (append-only; the owner revokes on the screen); list reads
# Runs-on: any node with an agent env file (KURA_URL, KURA_AGENT_USER, KURA_AGENT_TOKEN) — a user token, never the machine key
"""The owner's rulings, from a terminal (docs/notes/ruling.md; owner 12-06: the lead may transcribe the owner's rulings).

    kura_ruling.py --env FILE add --topic teacher_charter --text '学校は使用していい' --via lead_transcribed \\
        --source 'owner 12-03 via the lead' [--subject-kind lora --subject-ref SHA] [--rule '{"key": "school"}']
        [--decided-by owner] [--valid-until 2026-12-31T00:00:00+09:00] [--supersedes ID]
    kura_ruling.py --env FILE add-file rulings.jsonl [--via lead_transcribed] [--dry-run]
        one JSON object per line with the fields above (topic, subject_kind, subject_ref, rule, text, decided_by, source_ref,
        valid_until, supersedes); --via is the default for lines without one (lead_transcribed only for lines decided by
        the owner — a line decided by the lead or a lane is written via agent); it stops at the first refusal and says
        which line, so nothing after it is half-written
    kura_ruling.py --env FILE list [--topic T] [--subject-kind K] [--subject-ref R] [--all]

The writer is recorded from the token (recorded_by_user_id). A transcription (via lead_transcribed) is always the owner's
ruling and needs --source. Owner-only topics (GET /api/rulings/topics) refuse anything but the owner's ruling.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kura_http_key import install_api_key_opener  # noqa: E402

FIELDS = ("topic", "subject_kind", "subject_ref", "rule", "text", "decided_by", "via", "source_ref", "valid_until", "supersedes")


def _read_env(path: Path) -> dict:
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip().removeprefix("export ").strip()] = v.strip().strip('"').strip("'")
    return out


def credentials(env_file: str | None) -> dict:
    path = Path(env_file) if env_file else Path(os.environ["KURA_AGENT_ENV"]) if os.environ.get("KURA_AGENT_ENV") else None
    env = _read_env(path) if path else {}
    url = (env.get("KURA_URL") or os.environ.get("KURA_URL") or "http://127.0.0.1:8001").rstrip("/")
    user, token = env.get("KURA_AGENT_USER"), env.get("KURA_AGENT_TOKEN")
    if not (user and token):
        raise SystemExit("a ruling is written with a user token: give --env FILE (or KURA_AGENT_ENV) with KURA_AGENT_USER and "
                         "KURA_AGENT_TOKEN — the machine key names no one")
    os.environ.setdefault("KURA_URL", url)
    install_api_key_opener()           # the machine key too, to Kura's host only (the API's gate)
    return {"url": url, "auth": "Token " + base64.b64encode(f"{user}:{token}".encode()).decode()}


def call(cred: dict, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(cred["url"] + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "Authorization": cred["auth"]})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"detail": raw[:400]}


def body_of(d: dict, default_via: str | None) -> dict:
    unknown = set(d) - set(FIELDS)
    if unknown:
        raise ValueError(f"unknown fields {sorted(unknown)} (known: {', '.join(FIELDS)})")
    out = {k: d[k] for k in FIELDS if d.get(k) is not None}
    if default_via and "via" not in out:
        # a transcription is always the owner's ruling: a line decided by someone else (the lead, a lane) is their own (agent)
        out["via"] = default_via if default_via != "lead_transcribed" or out.get("decided_by", "owner") == "owner" else "agent"
    out.setdefault("subject_kind", "global")
    return out


def refusal(status: int, out: dict) -> str:
    detail = out.get("detail", out)
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            pass
    if isinstance(detail, dict) and isinstance(detail.get("detail"), dict):
        detail = detail["detail"]
    return f"HTTP {status} {json.dumps(detail, ensure_ascii=False)[:400]}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--topic", required=True)
    a.add_argument("--text", required=True)
    a.add_argument("--subject-kind", default="global")
    a.add_argument("--subject-ref")
    a.add_argument("--rule", default="{}", help="a JSON object")
    a.add_argument("--decided-by", default="owner")
    a.add_argument("--via", choices=("lead_transcribed", "agent"))
    a.add_argument("--source", dest="source_ref")
    a.add_argument("--valid-until")
    a.add_argument("--supersedes", type=int)
    f = sub.add_parser("add-file")
    f.add_argument("path")
    f.add_argument("--via", choices=("lead_transcribed", "agent"))
    f.add_argument("--dry-run", action="store_true", help="check every line's shape, write nothing")
    ls = sub.add_parser("list")
    ls.add_argument("--topic")
    ls.add_argument("--subject-kind")
    ls.add_argument("--subject-ref")
    ls.add_argument("--all", action="store_true")
    args = p.parse_args(argv)

    if args.cmd == "add-file" and args.dry_run:
        n = 0
        for i, line in enumerate(Path(args.path).read_text().splitlines(), 1):
            if line.strip():
                body_of(json.loads(line), args.via)
                n += 1
        print(f"{n} rulings, every line well-formed (nothing written)")
        return 0
    cred = credentials(args.env)
    if args.cmd == "list":
        q = {k: v for k, v in (("topic", args.topic), ("subject_kind", args.subject_kind), ("subject_ref", args.subject_ref)) if v}
        if args.all:
            q["all"] = "1"
        status, out = call(cred, "GET", "/api/rulings" + ("?" + urllib.parse.urlencode(q) if q else ""))
        if status != 200:
            raise SystemExit(refusal(status, out))
        for r in out["rulings"]:
            gone = " (revoked)" if r.get("revoked_at") else ""
            subj = r["subject_kind"] + (":" + r["subject_ref"] if r.get("subject_ref") else "")
            print(f"#{r['id']}  {r['topic']}  {subj}  {r['decided_by']}/{r['via']}{gone}  {r['text'][:80]}")
        print(f"{out['count']} ({out['source']})")
        return 0
    if args.cmd == "add":
        d = {"topic": args.topic, "text": args.text, "subject_kind": args.subject_kind, "subject_ref": args.subject_ref,
             "rule": json.loads(args.rule), "decided_by": args.decided_by, "via": args.via, "source_ref": args.source_ref,
             "valid_until": args.valid_until, "supersedes": args.supersedes}
        status, out = call(cred, "POST", "/api/rulings", body_of(d, None))
        if status != 200:
            raise SystemExit(refusal(status, out))
        r = out["ruling"]
        print(f"#{r['id']} {r['topic']} {r['decided_by']}/{r['via']}")
        return 0
    written = 0
    for i, line in enumerate(Path(args.path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        status, out = call(cred, "POST", "/api/rulings", body_of(json.loads(line), args.via))
        if status != 200:
            print(f"{written} written; line {i} refused: {refusal(status, out)}", file=sys.stderr)
            return 1
        written += 1
    print(f"{written} written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
