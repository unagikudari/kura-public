#!/usr/bin/env python3
"""Kura's task table from the command line (owner 2026-12-05: tasks live in Kura, not in heads or conversations).

    scripts/kura_task.py list [--owner NAME] [--all]           open tasks (--all: with done ones)
    scripts/kura_task.py show ID                               one task and its history
    scripts/kura_task.py add --area A --title T --kind K --owner NAME --requested-by WHO [--design DOC] [--state S] [--note N]
    scripts/kura_task.py set ID [--state S] [--note N] [--owner NAME] [--area A] [--title T] [--kind K] [--design DOC]
    scripts/kura_task.py done ID [--note N]
    scripts/kura_task.py set ID --state 待ち --on '#43' --on 'kura-cc-comfy: restart desk' --on '12-06 05:30'
                                --on 'event:deploy:1.506.1' --on 'owner: the archive choice'
                                                               what it waits on (0246, #227): a task, an agent, a time,
                                                               an event, the owner; 待ち/owner待ち need at least one
    scripts/kura_task.py waits [--owner NAME]                  every pending wait
    scripts/kura_task.py settle ID WAIT [--standing satisfied|failed|retired] [--note N]
                                                               settle a wait by hand (the agent answered); the task returns
                                                               to 依頼 when none is left
    scripts/kura_task.py event KEY                             fire an event: its waits are satisfied
    scripts/kura_task.py sweep                                 satisfy passed times and done tasks (task_watch runs it)
    scripts/kura_task.py next [--owner NAME] [--peek]          your next task by the rules (scripts/kura_task_rules.json):
                                                               a requested one becomes working; --peek changes nothing;
                                                               exit 3 when there is nothing to take (#208)
    scripts/kura_task.py import FILE.tsv                       header: area title owner state requested_by note
    scripts/kura_task.py causes                                the cause types, how often each appeared, fixing tasks
    scripts/kura_task.py add-cause KEY LABEL                   a new cause type (key: a-z0-9_)
    scripts/kura_task.py owner list|set PREFIX LANE [--note]|clear PREFIX
                                                              which Review lane owns a kind of dashboard alarm (0244)
    scripts/kura_task.py export [--dir DIR]                    every task with its whole history and the cause types,
                                                               as DIR/kura-tasks-<YYYYmmdd-HHMM>.json (default
                                                               ~/kura-task-export; for the move to Review, kuralead 12-05)

add / set also take --cause C (the type of what went wrong that this task fixes) and --fixes-cause C (this task is
the fix of the mechanism behind that type) — a key or its label; "" clears. A type that appears twice wants a task
with --fixes-cause (kuralead 12-05).

States: requested 依頼 / working 作業中 / testing 試験中 / waiting 待ち / owner_waiting owner待ち / done 済
(either word works).

Who you are: your own agent credentials — ~/.config/kura/agent/<name>.env (KURA_AGENT_USER / KURA_AGENT_TOKEN /
KURA_URL), picked by --env, or $KURA_AGENT_ENV, or the only file in that directory. The token is sent, never printed.
Without one, the machine key (KURA_API_KEY in the environment) works too, and then --by NAME says who is writing.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import time
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kura_http_key import install_api_key_opener  # noqa: E402

AGENT_DIR = Path.home() / ".config/kura/agent"
LABEL = {"requested": "依頼", "working": "作業中", "testing": "試験中", "waiting": "待ち", "owner_waiting": "owner待ち",
         "done": "済", "withdrawn": "取り下げ"}
KIND_LABEL = {"feature": "機能", "screen": "画面", "table": "表", "fix": "直し", "ops": "運用", "research": "調査",
              "untriaged": "未分類"}


def _read_env(path: Path) -> dict:
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
    return out


def credentials(env_file: str | None) -> dict:
    """{'url', 'auth' (Authorization header or None)} — the agent's token if there is one, else the machine key."""
    path = Path(env_file) if env_file else Path(os.environ["KURA_AGENT_ENV"]) if os.environ.get("KURA_AGENT_ENV") else None
    if path is None and AGENT_DIR.is_dir():
        files = sorted(AGENT_DIR.glob("*.env"))
        if len(files) == 1:
            path = files[0]
        elif len(files) > 1:
            raise SystemExit(f"several agent files in {AGENT_DIR}: name yours with --env or KURA_AGENT_ENV")
    env = _read_env(path) if path else {}
    url = (env.get("KURA_URL") or os.environ.get("KURA_URL") or "http://127.0.0.1:8001").rstrip("/")
    if env.get("KURA_AGENT_USER") and env.get("KURA_AGENT_TOKEN"):
        pair = f"{env['KURA_AGENT_USER']}:{env['KURA_AGENT_TOKEN']}".encode()
        return {"url": url, "auth": "Token " + base64.b64encode(pair).decode()}
    os.environ.setdefault("KURA_URL", url)
    install_api_key_opener()           # the machine key, to Kura's host only
    return {"url": url, "auth": None}


def call(cred: dict, method: str, path: str, body: dict | None = None, allow: tuple[int, ...] = ()) -> dict:
    """The API's JSON. An HTTP error stops the command, except a code in allow: then {"_status": code, "detail": ...}."""
    req = urllib.request.Request(cred["url"] + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    if cred["auth"]:
        req.add_header("Authorization", cred["auth"])
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        if e.code in allow:
            return {"_status": e.code, "detail": text[:400]}
        raise SystemExit(f"{method} {path}: HTTP {e.code} {text[:400]}")


_AT = re.compile(r"^(?:(\d{4})-)?(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})$")


def parse_on(s: str, now: float | None = None) -> dict:
    """--on text → a wait: '#43' task · 'event:KEY' event · 'owner: what' owner · '[YYYY-]MM-DD HH:MM' at (this year,
    or next when that is long past) · 'agent: what' (or a bare agent name) agent."""
    s = s.strip()
    if re.fullmatch(r"#\d+", s):
        return {"on": "task", "ref": s[1:]}
    if s.startswith("event:"):
        return {"on": "event", "ref": s[len("event:"):].strip()}
    m = _AT.match(s)
    if m:
        y, mo, d, h, mi = m.groups()
        t0 = now if now is not None else time.time()
        year = int(y) if y else time.localtime(t0).tm_year
        at = f"{year:04d}-{int(mo):02d}-{int(d):02d}T{int(h):02d}:{mi}:00+09:00"
        if not y and time.mktime(time.strptime(at[:16], "%Y-%m-%dT%H:%M")) < t0 - 180 * 86400:
            at = f"{year + 1:04d}" + at[4:]
        return {"on": "at", "ref": at}
    who, _, what = s.partition(":")
    who = who.strip()
    if who == "owner":
        return {"on": "owner", "ref": "owner", "what": what.strip()}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", who):
        raise SystemExit(f"--on {s!r}: '#43', 'event:KEY', 'owner: what', 'MM-DD HH:MM' or '<agent>: what'")
    return {"on": "agent", "ref": who, "what": what.strip()}


def _jst(iso: str) -> str:
    """An ISO time as Japan time 'MM-DD HH:MM' (the API returns the database's UTC; the table's people read JST)."""
    from datetime import datetime, timedelta, timezone
    try:
        return datetime.fromisoformat(iso).astimezone(timezone(timedelta(hours=9))).strftime("%m-%d %H:%M")
    except ValueError:
        return iso[:16]


def wait_text(w: dict) -> str:
    ref = {"task": f"#{w['on_ref']}", "at": _jst(w.get("on_at") or w["on_ref"]),
           "event": f"event:{w['on_ref']}", "owner": "owner"}.get(w["on_kind"], w["on_ref"])
    return ref + (f" ({w['what']})" if w.get("what") else "")


def line(t: dict) -> str:
    return (f"#{t['id']:<4} {LABEL.get(t['state'], t['state']):<7} {t['area']:<10} {t['owner']:<16} {t['title']}"
            + (f"  [原因 {t['cause']}]" if t.get("cause") else "")
            + (f"  [直す型 {t['fixes_cause']}]" if t.get("fixes_cause") else "")
            + (f"  [{KIND_LABEL.get(t['kind'], t['kind'])}]" if t.get("kind") else "  [種類なし]")
            + (f"  [設計 {t['design_doc']}]" if t.get("design_doc") else "")
            + (f"  [優先 {t['priority']}]" if t.get("priority") not in (None, 50) else "")
            + (f"  [待つ: {', '.join(wait_text(w) for w in t['waits'])}]" if t.get("waits") else "")
            + (f"  — {t['note']}" if t.get("note") else ""))


RULES = Path(__file__).resolve().parent / "kura_task_rules.json"


def rules(path: Path = RULES) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def whoami(env_file: str | None) -> str | None:
    """The agent the credentials belong to (KURA_AGENT_USER), or None for the machine key."""
    path = Path(env_file) if env_file else Path(os.environ["KURA_AGENT_ENV"]) if os.environ.get("KURA_AGENT_ENV") else None
    if path is None and AGENT_DIR.is_dir():
        files = sorted(AGENT_DIR.glob("*.env"))
        path = files[0] if len(files) == 1 else None
    return (_read_env(path).get("KURA_AGENT_USER") or None) if path else None


def pick(tasks: list[dict], owner: str, r: dict) -> list[dict]:
    """The owner's takeable tasks in the rules' order (first = next)."""
    mine = [t for t in tasks if t["owner"] == owner and t["state"] in r["takeable"]]

    def key(t):
        k = []
        for rule in r["order"]:
            if "rank" in rule:
                rank = rule["rank"]
                v = t.get(rule["by"])
                k.append(rank.index(v) if v in rank else len(rank))
            else:
                v = t.get(rule["by"])
                k.append((0, v) if v is not None and v != "" else (1, ""))   # a number or a time; missing sorts last
        return k + [t["id"]]
    return sorted(mine, key=key)


def not_taken(tasks: list[dict], owner: str, r: dict) -> str:
    """What `next` leaves out for this owner and why — the same rule the watch uses (pick), said aloud (kura #208: the
    lead saw the watch report an agent idle with something takeable while the agent's next said nothing)."""
    open_ = [t for t in tasks if t["owner"] == owner and t["state"] not in ("done", "withdrawn")]
    if not open_:
        return f"no open task is owned by {owner!r} (the table matches the owner name exactly)"
    by: dict[str, list[int]] = {}
    for t in open_:
        if t["state"] not in r["takeable"]:
            by.setdefault(t["state"], []).append(t["id"])
    parts = [f"{LABEL.get(s, s)} {len(ids)} ({', '.join(f'#{i}' for i in sorted(ids)[:5])}{' …' if len(ids) > 5 else ''})"
             for s, ids in sorted(by.items())]
    takeable = "/".join(LABEL.get(s, s) for s in r["takeable"])
    return f"open but not takeable (only {takeable} is): " + ", ".join(parts)


EXPORT_SCHEMA = "kura-task-export/1"
EXPORT_KEEP = 30


def export(cred: dict, out_dir: Path, now: float | None = None) -> Path:
    """Every task (done ones too) with all its events, and the cause types, in one JSON file.

    Written to a temporary name and renamed, so a reader never sees half a file; the file is the whole table as the
    API answered it at that moment (`exported_at` is the server's clock)."""
    listing = call(cred, "GET", "/api/tasks")
    tasks = []
    for t in listing["tasks"]:
        one = call(cred, "GET", f"/api/tasks/{t['id']}")
        tasks.append(one)
    doc = {"schema": EXPORT_SCHEMA, "exported_at": listing["server_now"], "source": cred["url"],
           "states": listing["states"], "causes": listing.get("causes", []), "tasks": tasks,
           "counts": {"tasks": len(tasks), "events": sum(len(t["events"]) for t in tasks)}}
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(now))
    path = out_dir / f"kura-tasks-{stamp}.json"
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    # the newest EXPORT_KEEP are enough for the move to Review; older ones go as the new one lands (owner 12-05)
    for old in sorted(out_dir.glob("kura-tasks-*.json"))[:-EXPORT_KEEP]:
        old.unlink(missing_ok=True)
    return path


def seconds_until(hhmm: str, now: float | None = None) -> float:
    """Seconds from now to the next local HH:MM (tomorrow's when today's has passed)."""
    h, m = (int(x) for x in hhmm.split(":"))
    now = time.time() if now is None else now
    t = time.localtime(now)
    target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, h, m, 0, 0, 0, -1))
    return target - now if target > now else time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, h, m, 0, 0, 0, -1)) - now


def export_daily(cred: dict, out_dir: Path, hhmm: str) -> int:
    """One export a day; a failed one is said on stderr (the journal) and the next day tries again."""
    seconds_until(hhmm)                       # a bad HH:MM fails at start, not a day later
    while True:
        time.sleep(seconds_until(hhmm))
        try:
            print(export(cred, out_dir), flush=True)
        except (SystemExit, OSError, ValueError, KeyError) as exc:
            print(f"kura_task export failed: {exc}", file=sys.stderr, flush=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", help="your ~/.config/kura/agent/<name>.env")
    p.add_argument("--by", help="who is writing (only with the machine key; a token names its user)")
    p.add_argument("--json", action="store_true", help="print the API's JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list"); ls.add_argument("--owner"); ls.add_argument("--all", action="store_true")
    sh = sub.add_parser("show"); sh.add_argument("id", type=int)
    ad = sub.add_parser("add")
    for f in ("area", "title", "owner", "requested-by"):
        ad.add_argument(f"--{f}", required=True)
    ad.add_argument("--state", default="requested"); ad.add_argument("--note", default="")
    ad.add_argument("--cause"); ad.add_argument("--fixes-cause")
    ad.add_argument("--kind", required=True, help="機能 feature / 画面 screen / 表 table (start only with --design), "
                                                   "直し fix / 運用 ops / 調査 research / 未分類 untriaged")
    ad.add_argument("--design", help="the data-structure design: docs/notes/<x>.md, <repo>:<path>, or an https URL")
    ad.add_argument("--on", action="append", default=[], help="what it waits on (with --state 待ち); repeatable")
    ad.add_argument("--priority", type=int, help="0–100, smaller is sooner among takeable tasks (default 50; #208)")
    st = sub.add_parser("set"); st.add_argument("id", type=int)
    for f in ("state", "note", "owner", "area", "title", "requested-by", "cause", "fixes-cause", "kind", "design"):
        st.add_argument(f"--{f}")
    st.add_argument("--priority", type=int, help="0–100, smaller is sooner among takeable tasks (#208)")
    st.add_argument("--on", action="append", default=[], help="what it waits on: '#43', 'agent: what', 'owner: what', "
                                                              "'MM-DD HH:MM', 'event:KEY'; repeatable")
    wl = sub.add_parser("waits"); wl.add_argument("--owner")
    se = sub.add_parser("settle"); se.add_argument("id", type=int); se.add_argument("wait", type=int)
    se.add_argument("--standing", default="satisfied", choices=("satisfied", "failed", "retired"))
    se.add_argument("--note", default="")
    oa = sub.add_parser("owner-action", help="write a step that ends the task's owner wait (#490): the exact line, "
                        "the node, the folder, what to check; --physical for a thing done by hand")
    oa.add_argument("id", type=int); oa.add_argument("--node", required=True); oa.add_argument("--check", required=True)
    oa.add_argument("--command"); oa.add_argument("--cwd"); oa.add_argument("--requires")
    oa.add_argument("--physical", action="store_true"); oa.add_argument("--wait", type=int)
    ev = sub.add_parser("event"); ev.add_argument("key")
    sub.add_parser("sweep")
    dn = sub.add_parser("done"); dn.add_argument("id", type=int); dn.add_argument("--note")
    wd = sub.add_parser("withdraw", help="end a task without doing it (#225): a reason, a sentence, and who decided")
    wd.add_argument("id", type=int); wd.add_argument("--reason", required=True, choices=("superseded", "cancelled", "obsolete"))
    wd.add_argument("--by-task", type=int, help="the task that replaces it (with --reason superseded)")
    wd.add_argument("--why", required=True); wd.add_argument("--decided-by", required=True); wd.add_argument("--note")
    nx = sub.add_parser("next"); nx.add_argument("--owner"); nx.add_argument("--peek", action="store_true")
    im = sub.add_parser("import"); im.add_argument("file")
    sub.add_parser("causes")
    ac = sub.add_parser("add-cause"); ac.add_argument("key"); ac.add_argument("label")
    ow = sub.add_parser("owner", help="which Review lane owns a kind of dashboard alarm (the longest prefix wins; '' = the rest)")
    ow.add_argument("action", choices=("list", "set", "clear")); ow.add_argument("prefix", nargs="?")
    ow.add_argument("lane", nargs="?"); ow.add_argument("--note", default="")
    ex = sub.add_parser("export"); ex.add_argument("--dir", default=str(Path.home() / "kura-task-export"))
    ex.add_argument("--daily", metavar="HH:MM", help="stay running and export once a day at this local time "
                                                       "(the kura-task-export unit, tagger/deploy/nodes.json)")
    a = p.parse_args(argv)
    cred = credentials(a.env)
    by = {"by": a.by} if a.by else {}
    out = None

    if a.cmd == "list":
        tasks = call(cred, "GET", "/api/tasks")["tasks"]
        tasks = [t for t in tasks if (a.all or t["state"] not in ("done", "withdrawn"))
                 and (not a.owner or t["owner"] == a.owner)]
        if a.json:
            out = tasks
        else:
            print("\n".join(line(t) for t in tasks) or "(none)")
    elif a.cmd == "next":
        me = a.owner or whoami(a.env)
        if not me:
            raise SystemExit("next: whose? (--owner NAME, or your agent credentials)")
        everything, r = call(cred, "GET", "/api/tasks")["tasks"], rules()
        queue = pick(everything, me, r)
        if not queue:
            print(f"(nothing takeable for {me} — {not_taken(everything, me, r)})")
            return 3
        t = queue[0]
        action = "continue" if t["state"] == "working" else "take"
        if action == "take" and not a.peek:
            got = call(cred, "PATCH", f"/api/tasks/{t['id']}", {"state": "working", **by}, allow=(409,))
            if got.get("_status") == 409:
                action = "design_first"       # the design gate: writing the design is the next work
            else:
                t = got
        if a.json:
            out = {"action": action, "task": t, "queue": len(queue)}
        else:
            say = {"continue": "続ける", "take": "取った (作業中に)" if not a.peek else "次に取る",
                   "design_first": "先に設計 — 設計の文書を書いて kura_task.py set %d --design <doc> の後で作業中に" % t["id"]}[action]
            print(f"{say}: {line(t)}" + (f"\n  (ほかに取れる物 {len(queue) - 1})" if len(queue) > 1 else ""))
    elif a.cmd == "show":
        out = call(cred, "GET", f"/api/tasks/{a.id}")
        if not a.json:
            print(line(out))
            for w in out.get("waits", []):
                print(f"  待つ #{w['id']:<5} {w['standing']:<9} {wait_text(w)}"
                      + (f"  ← {w['settled_by']} ({w['settled_via']}) {w['settled_at'][:16]}" if w.get("settled_at") else ""))
            for e in out["events"]:
                print(f"  {e['at'][:16]} {e['actor']} ({e['via']}) {e['kind']} {json.dumps(e['change'], ensure_ascii=False)}")
            out = None
    elif a.cmd == "add":
        extra = {k: v for k, v in (("cause", a.cause), ("fixes_cause", a.fixes_cause), ("kind", a.kind),
                                   ("design_doc", a.design), ("priority", a.priority)) if v is not None}
        out = call(cred, "POST", "/api/tasks", {"area": a.area, "title": a.title, "owner": a.owner,
                                                "requested_by": a.requested_by, "state": a.state, "note": a.note,
                                                **extra, **({"blocked_by": [parse_on(x) for x in a.on]} if a.on else {}),
                                                **by})
    elif a.cmd == "withdraw":
        out = call(cred, "PATCH", f"/api/tasks/{a.id}", {
            "state": "withdrawn", **({"note": a.note} if a.note is not None else {}),
            "withdraw": {"reason": a.reason, "superseded_by": a.by_task, "why": a.why, "decided_by": a.decided_by},
            **by})
    elif a.cmd in ("set", "done"):
        change = {"state": "done"} if a.cmd == "done" else {}
        for f in ("state", "note", "owner", "area", "title", "requested_by", "cause", "fixes_cause", "kind", "design",
                  "priority"):
            v = getattr(a, f, None)
            if v is not None:
                change["design_doc" if f == "design" else f] = v
        if getattr(a, "on", None):
            change["blocked_by"] = [parse_on(x) for x in a.on]
        if not change:
            raise SystemExit("nothing to set")
        out = call(cred, "PATCH", f"/api/tasks/{a.id}", {**change, **by})
    elif a.cmd == "waits":
        tasks = [t for t in call(cred, "GET", "/api/tasks")["tasks"] if t.get("waits")
                 and (not a.owner or t["owner"] == a.owner)]
        if a.json:
            out = [{"task": t["id"], "owner": t["owner"], "waits": t["waits"]} for t in tasks]
        else:
            for t in tasks:
                for w in t["waits"]:
                    print(f"#{t['id']:<4} wait {w['id']:<5} {t['owner']:<16} {wait_text(w)}")
            if not tasks:
                print("(none)")
    elif a.cmd == "settle":
        out = call(cred, "POST", f"/api/tasks/{a.id}/waits/{a.wait}", {"standing": a.standing, "note": a.note, **by})
        if not a.json:
            print(f"#{a.id} wait {a.wait} → {out['standing']}" + ("; 依頼 に戻った" if out["returned"] else "")); out = None
    elif a.cmd == "owner-action":
        if a.physical == bool(a.command):
            raise SystemExit("owner-action: give --command (a line to type) or --physical (a thing done by hand), one")
        step = {"kind": "physical" if a.physical else "command", "node": a.node, "check": a.check,
                **({"command": a.command} if a.command else {}), **({"cwd": a.cwd} if a.cwd else {}),
                **({"requires": a.requires} if a.requires else {})}
        out = call(cred, "POST", f"/api/tasks/{a.id}/owner-actions",
                   {"steps": [step], **({"wait_id": a.wait} if a.wait else {}), **by})
        if not a.json:
            st = out["steps"][0]
            print(f"#{a.id} owner step {st['id']} ({st['kind']}, {st['node']}) added to wait {out['wait']}"); out = None
    elif a.cmd in ("event", "sweep"):
        from urllib.parse import quote
        q = f"?by={quote(a.by)}" if a.by else ""
        path = f"/api/tasks/events/{quote(a.key, safe=':.-_')}{q}" if a.cmd == "event" else f"/api/tasks/sweep{q}"
        out = call(cred, "POST", path)
        if not a.json:
            print(f"{a.cmd}: waits settled for {out['settled_for'] or '—'}; back to 依頼: {out['returned'] or '—'}"); out = None
    elif a.cmd == "import":
        with open(a.file, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
        need = {"area", "title", "owner", "state", "requested_by", "kind"}
        if not rows or not need <= set(rows[0]):
            raise SystemExit(f"{a.file}: needs a header with {sorted(need)} (+ note, design_doc)")
        for r in rows:
            body = {k: (r.get(k) or "").strip() for k in (*need, "note")}
            body |= {k: r[k].strip() for k in ("cause", "fixes_cause", "design_doc") if (r.get(k) or "").strip()}
            t = call(cred, "POST", "/api/tasks", body | by)
            print(line(t))
        print(f"imported {len(rows)}", file=sys.stderr)
    elif a.cmd == "causes":
        causes = call(cred, "GET", "/api/tasks")["causes"]
        if a.json:
            out = causes
        else:
            for c in causes:
                fixes = ", ".join(f"#{f['id']} {LABEL.get(f['state'], f['state'])}" for f in c["fixes"])
                flag = "  ← 2 回目以上、直しのタスクが無い" if c["count"] >= 2 and not c["fixes"] else ""
                print(f"{c['key']:<18} {c['label']:<10} {c['count']:>3} 件  直し: {fixes or '—'}{flag}")
    elif a.cmd == "export":
        if a.daily:
            return export_daily(cred, Path(a.dir), a.daily)
        path = export(cred, Path(a.dir))
        print(path)
    elif a.cmd == "owner":
        if a.action == "list":
            owners = call(cred, "GET", "/api/tasks/signal-owners")["owners"]
            if a.json:
                out = owners
            else:
                print("\n".join(f"{o['prefix'] or '(その他すべて)':<34} {o['owner_lane']:<24} {o['declared_by']} "
                                f"{o['declared_at'][:10]} {o['note']}" for o in owners) or "(none)")
        elif a.action == "set":
            if a.prefix is None or not a.lane:
                p.error("owner set PREFIX LANE ('' as PREFIX for everything nobody declared)")
            out = call(cred, "PUT", "/api/tasks/signal-owners", {"prefix": a.prefix, "owner_lane": a.lane,
                                                                  "note": a.note, **by})
        else:
            if a.prefix is None:
                p.error("owner clear PREFIX")
            from urllib.parse import quote
            out = call(cred, "DELETE", f"/api/tasks/signal-owners?prefix={quote(a.prefix)}"
                       + (f"&by={quote(a.by)}" if a.by else ""))
        if out is not None and not a.json:
            print(f"{out.get('prefix', out.get('cleared'))!r} → {out.get('owner_lane', '(外した)')}"); out = None
    elif a.cmd == "add-cause":
        out = call(cred, "POST", "/api/tasks/causes", {"key": a.key, "label": a.label, **by})
        if not a.json:
            print(f"{out['key']} ({out['label']}) を追加"); out = None
    if out is not None:
        print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else line(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
