#!/usr/bin/env python3
"""kura-api's Python runtime follows api/requirements.lock by itself (kura #441, the lead 12-06: trainer's venv was three
packages behind its requirements and warned 1,878 times in three days; fixing it by hand once is not a fix).

    api_runtime.py ensure     the lock's runtime exists and the path kura-api runs points at it (prints one JSON line)
    api_runtime.py rollback   the path points back at the runtime it pointed at before the last ensure
    api_runtime.py deps       count the [deps] warnings of the last 24 h; over KURA_DEPS_WARN_MAX (12) is red

The mark is the first 12 hex of sha256(api/requirements.lock). A runtime is ~/.local/share/kura-api/runtimes/lock-<mark>,
built beside the running one with uv (--require-hashes) and marked only after KURA_STRICT_DEPS=1 api.deps_check and an
`import api.main` pass in it. kura-api runs a fixed path that is a symlink (`<runtime path>/bin/python -m uvicorn`):
uvicorn's reload starts each new worker with the master's own interpreter path, so flipping the symlink (atomically)
and then kura_api_reload.py moves the workers to the new runtime without restarting the master. Only when the uvicorn
version differs does the master have to change: on the canonical node that is red — the deploy notice and one line for
the owner's restart window — and the link is left alone; on a replica kura-api is restarted.
runtimes/current always points at the newest good runtime (what a unit naming runtimes/current takes at its next start).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNTIMES = Path.home() / ".local/share/kura-api/runtimes"
MARK_FILE = ".kura-lock-sha"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "api-runtime.json"
NOTIFY = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kura" / "deploy-notify"
UNIT = "kura-api.service"
DEPS_WARN_MAX = int(os.environ.get("KURA_DEPS_WARN_MAX", "12"))


def lock_mark(repo: Path = REPO) -> str:
    return hashlib.sha256((repo / "api" / "requirements.lock").read_bytes()).hexdigest()[:12]


def mark_of(runtime: Path) -> str | None:
    try:
        return (runtime / MARK_FILE).read_text().strip() or None
    except OSError:
        return None


def unit_runtime(run=subprocess.run) -> Path | None:
    """The runtime directory the unit's ExecStart runs (…/<runtime>/bin/python or …/bin/uvicorn), unresolved."""
    out = run(["systemctl", "--user", "show", UNIT, "-p", "ExecStart", "--value"], capture_output=True, text=True).stdout
    m = re.search(r"path=(\S+)/bin/(?:python[0-9.]*|uvicorn)\b", out) or re.search(r"(/\S+)/bin/(?:python[0-9.]*|uvicorn)\b", out)
    return Path(m.group(1)) if m else None


def version_of(python: Path, module: str, run=subprocess.run) -> str | None:
    r = run([str(python), "-c", f"import {module};print({module}.__version__)"], capture_output=True, text=True, timeout=60)
    return r.stdout.strip() if r.returncode == 0 else None


def build(mark: str, repo: Path = REPO, run=subprocess.run, runtimes: Path = RUNTIMES) -> Path:
    """runtimes/lock-<mark>, built in place (console scripts keep their real path) and marked only when it passes."""
    target = runtimes / f"lock-{mark}"
    if mark_of(target) == mark:
        return target
    if target.exists():                                   # an unmarked one is a build that did not finish
        run(["rm", "-rf", "--", str(target)], check=True)
    runtimes.mkdir(parents=True, exist_ok=True)
    uv = os.environ.get("KURA_UV") or str(Path.home() / ".local/bin/uv")
    run([uv, "venv", "--quiet", "--python", sys.executable, str(target)], check=True)
    run([uv, "pip", "install", "--quiet", "--python", str(target / "bin/python"), "--require-hashes",
         "-r", str(repo / "api/requirements.lock")], check=True)
    env = {**os.environ, "KURA_STRICT_DEPS": "1"}
    r = run([str(target / "bin/python"), "-m", "api.deps_check"], cwd=str(repo), env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"lock-{mark} does not match api/requirements.txt: {(r.stdout + r.stderr)[-400:]}")
    sys.path.insert(0, str(repo))
    from scripts.kura_api_reload import import_gate
    import_gate(repo, str(target / "bin/python"), run=run)
    (target / MARK_FILE).write_text(mark + "\n")
    return target


def point(link: Path, target: Path) -> None:
    """link -> target, atomically (a new name, then rename over the old link)."""
    rel = os.path.relpath(target, link.parent)
    tmp = link.with_name(link.name + ".kura-new")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(rel)
    os.replace(tmp, link)


def notify(text: str, run=subprocess.run) -> None:
    print(text, file=sys.stderr)
    if os.access(NOTIFY, os.X_OK):
        run([str(NOTIFY), text], check=False, timeout=60)


def canonical(repo: Path = REPO) -> bool:
    sys.path.insert(0, str(repo))
    from scripts.kura_api_reload import db_role
    return db_role(repo) == "canonical"


def ensure(repo: Path = REPO, run=subprocess.run, runtimes: Path = RUNTIMES, is_canonical=None) -> dict:
    mark = lock_mark(repo)
    link = unit_runtime(run)
    out = {"mark": mark, "link": str(link) if link else None}
    if link is not None and not link.is_symlink() and not link.exists():
        # the unit names a link that is not there yet (the repository's unit, runtimes/current, placed on a node for the
        # first time): make it, so the next start of kura-api has its runtime
        target = build(mark, repo, run, runtimes)
        point(link, target)
        if link != runtimes / "current":
            point(runtimes / "current", target)
        out.update(state="linked", target=target.name)
        return out
    if link is None or not link.is_symlink():
        out["state"] = "not_linked"     # the unit runs a plain directory: the first step (a rename and a link) is the operator's
        return out
    before = link.resolve()
    out["before"] = before.name
    if mark_of(before) == mark:
        if (runtimes / "current").resolve() != before:
            point(runtimes / "current", before)
        out["state"] = "ok"
        return out
    target = build(mark, repo, run, runtimes)
    old_uv, new_uv = version_of(before / "bin/python", "uvicorn", run), version_of(target / "bin/python", "uvicorn", run)
    point(runtimes / "current", target)
    out["target"] = target.name
    if old_uv != new_uv:
        if canonical(repo) if is_canonical is None else is_canonical:
            notify(f"kura-api: requirements.lock {mark} changes uvicorn {old_uv} -> {new_uv}; the running master cannot take "
                   f"it by a reload. {target.name} is built and checked — owner: restart kura-api in your window "
                   f"(it starts on runtimes/current).", run)
            out["state"] = "uvicorn_changed_needs_restart"
            return out
        point(link, target)
        run(["systemctl", "--user", "restart", UNIT], check=True)
        out["state"] = "restarted_replica"
    else:
        point(link, target)
        out["state"] = "switched"       # kura_api_reload.py now rolls the workers onto it
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"link": str(link), "previous": str(before), "now": str(target)}))
    return out


def rollback() -> dict:
    s = json.loads(STATE.read_text())
    point(Path(s["link"]), Path(s["previous"]))
    return {"state": "rolled_back", "now": s["previous"]}


def deps_warnings(run=subprocess.run) -> int:
    r = run(["journalctl", "--user", "-u", UNIT, "--since", "-24h", "--no-pager", "-o", "cat"],
            capture_output=True, text=True)
    return sum(1 for line in r.stdout.splitlines() if line.startswith("[deps] venv"))


def main(argv: list[str] | None = None) -> int:
    cmd = (argv or sys.argv[1:] or ["ensure"])[0]
    if cmd == "rollback":
        print(json.dumps(rollback()))
        return 0
    if cmd == "deps":
        n = deps_warnings()
        print(json.dumps({"deps_warnings_24h": n, "max": DEPS_WARN_MAX}))
        if n > DEPS_WARN_MAX:
            last = STATE.with_name("api-runtime-deps-notified")
            import time
            if not last.exists() or time.time() - last.stat().st_mtime > 24 * 3600:   # red every tick, told once a day
                last.parent.mkdir(parents=True, exist_ok=True)
                last.touch()
                notify(f"kura-api: {n} [deps] warnings in 24 h (over {DEPS_WARN_MAX}) — the runtime does not match "
                       f"api/requirements.txt; scripts/api_runtime.py ensure did not bring it in line")
            return 1
        return 0
    try:
        out = ensure()
    except Exception as exc:  # noqa: BLE001 - one line, red
        notify(f"kura-api: building the runtime for requirements.lock {lock_mark()} failed: {type(exc).__name__}: {exc}"[:600])
        return 1
    print(json.dumps(out))
    return 1 if out["state"] == "uvicorn_changed_needs_restart" else 0


if __name__ == "__main__":
    sys.exit(main())
