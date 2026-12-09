"""Who restarted kura-api, and the errors users saw (owner / kuralead 2026-11-29)."""
import json
import os
import time

from scripts import api_start_notice as n
from scripts import http_errors as h


def test_the_waiting_systemctl_caller_is_found_with_its_directory(tmp_path):
    proc = tmp_path / "proc"
    for pid, ppid, cmd, cwd in [(50, 40, "systemctl\0--user\0restart\0kura-api", "/home/u/wt-comfy"),
                                (40, 1, "bash\0-c\0x", "/home/u/wt-comfy"),
                                (60, 1, "systemctl\0--user\0status\0kura-api", "/")]:
        d = proc / str(pid); d.mkdir(parents=True)
        (d / "cmdline").write_bytes(cmd.encode()); (d / "stat").write_text(f"{pid} (x) S {ppid} 0")
        os.symlink(cwd, d / "cwd")
    found = n.callers(proc=proc)
    assert len(found) == 1 and found[0][0]["pid"] == 50 and found[0][1]["pid"] == 40
    assert "systemctl --user restart kura-api" in n.who(found) and "/home/u/wt-comfy" in n.who(found)


def test_the_start_reason():
    now = 1000.0
    assert n.reason(None, {"at": 990, "why": "migration 0221->0222"}, now) == ("planned", "migration 0221->0222")
    assert n.reason({"at": 995, "callers": [[{"pid": 5, "cmd": "systemctl --user restart kura-api", "cwd": "/w"}]]},
                    None, now)[0] == "manual"
    assert n.reason({"at": 995, "service_result": "exit-code", "exit_code": "exited", "exit_status": "1",
                     "callers": []}, None, now)[0] == "crash"
    assert n.reason(None, None, now)[0] == "boot"


def test_a_manual_start_is_notified_with_the_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(n, "STATE", tmp_path); monkeypatch.setattr(n, "LAST_STOP", tmp_path / "s.json")
    monkeypatch.setattr(n, "PLANNED", tmp_path / "p.json")
    hook = tmp_path / "notify"; hook.write_text("#!/bin/sh\n"); hook.chmod(0o755); monkeypatch.setattr(n, "NOTIFY", hook)
    (tmp_path / "s.json").write_text(json.dumps({"at": time.time(), "callers": [[{"pid": 5, "cmd": "systemctl --user restart kura-api", "cwd": "/w"}]]}))
    sent = []
    line = n.start(run=lambda args, **k: sent.append(args[1]))
    assert sent == [line] and "manual" in line and "kura_api_reload.py" in line


def test_errors_users_saw_are_counted_once_per_request():
    api = [(100, 'INFO:     127.0.0.1:1 - "POST /api/tasks/claim HTTP/1.1" 500 Internal Server Error'),
           (101, 'INFO:     127.0.0.1:1 - "GET /api/posts?x=1 HTTP/1.1" 200 OK')]
    web = [(100, "[m-proxy] GET /api/posts/1_a.jpg upstream fetch failed: TypeError: fetch failed | cause: ECONNREFUSED"),
           (100, "[m-proxy] GET /api/posts/1_a.jpg upstream fetch failed (retry): TypeError: fetch failed | cause: ECONNREFUSED")]
    doc = h.measure(api, web, 200)
    assert doc["api_5xx"] == 1 and doc["proxy_upstream_failures"] == 1
    assert doc["api_paths"] == [("500 POST /api/tasks", 1)] and doc["proxy_paths"] == [("GET /api/posts", 1)]


def test_any_error_in_the_hour_is_an_incident(tmp_path):
    from api.services import lifecycle_health as lh
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"schema": "kura-http-errors/1", "at": 1000, "api_5xx": 0, "proxy_upstream_failures": 0}))
    assert lh.http_errors(p, now=lambda: 1010)["state"] == "clean"
    p.write_text(json.dumps({"schema": "kura-http-errors/1", "at": 1000, "api_5xx": 1, "proxy_upstream_failures": 0}))
    assert lh.http_errors(p, now=lambda: 1010)["state"] == "incident"
    assert lh.http_errors(p, now=lambda: 9999)["state"] == "stale"
    assert lh.http_errors(tmp_path / "none.json")["state"] == "unmeasured"


def test_the_machine_workers_not_listening_is_counted_and_turns_the_hour_red(tmp_path):
    # #579: the web says when the API serves what the machine workers should; the split silently gone is an incident
    web = [(100, "[m-proxy] machine workers down: POST /api/internal/tagging/complete served by the API"),
           (101, "[m-proxy] machine workers down: GET /api/tagger/head-policies served by the API")]
    doc = h.measure([], web, 200)
    assert doc["machine_workers_down"] == 2 and doc["proxy_upstream_failures"] == 0 and doc["api_5xx"] == 0
    from api.services import lifecycle_health as lh
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"schema": "kura-http-errors/1", "at": 1000, "api_5xx": 0, "proxy_upstream_failures": 0,
                             "machine_workers_down": 2}))
    got = lh.http_errors(p, now=lambda: 1010)
    assert got["state"] == "incident" and got["total"] == 2 and got["machine_workers_down"] == 2
