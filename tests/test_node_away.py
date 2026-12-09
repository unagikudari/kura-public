"""A node that is carried or off is away, not failing (owner 12-06): watchers say so quietly and try again later; a
node that answers and fails is still an error."""
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / f"scripts/{name}.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


nr = _load("node_reach")


def _ran(rc, err):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, "", err)


@pytest.mark.parametrize("rc,err,want", [
    (255, "ssh: connect to host fd7a::1 port 2222: Connection timed out", True),
    (255, "ssh: connect to host desk port 22: No route to host", True),
    (255, "ssh: Could not resolve hostname desk: Name or service not known", True),
    (255, "Permission denied (publickey).", False),          # it answered: a real problem
    (0, "", False),
])
def test_away_is_only_a_failed_connection(rc, err, want):
    assert nr.away("n", run=_ran(rc, err)) is want


def test_a_hung_connection_is_away():
    def hang(*a, **k):
        raise subprocess.TimeoutExpired("ssh", 8)
    assert nr.away("n", run=hang) is True


def _push(tmp_path, monkeypatch, *, away_hosts, fail_target=True):
    cr = _load("comfy_regress")
    src = tmp_path / "kura-comfy"; src.mkdir()
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "x"], check=True)
    head = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    said = {}
    monkeypatch.setattr(cr, "HOME", tmp_path)
    monkeypatch.setattr(cr, "regress_nodes", lambda n: {"lap": {"home": "/h"}})
    monkeypatch.setattr(cr, "nodes", lambda: {})
    monkeypatch.setattr(cr, "pin_at", lambda: {"commit": head, "version": "0.1"})
    monkeypatch.setattr(cr, "load", lambda p: {}); monkeypatch.setattr(cr, "save", lambda p, d: None)
    monkeypatch.setattr(cr, "log", lambda s: None)
    monkeypatch.setattr(cr, "status", lambda state, detail, **k: said.update(state=state, detail=detail))

    def no_corpus(*a):
        raise RuntimeError("corpus: lap gave nothing (rc 255)")
    monkeypatch.setattr(cr, "fetch_corpus", no_corpus)
    monkeypatch.setattr(cr, "ssh", _ran(255 if fail_target else 0, "x"))
    monkeypatch.setitem(sys.modules, "node_reach", types.SimpleNamespace(away=lambda h: h in away_hosts))
    rc = cr.push(types.SimpleNamespace(corpus="lap:/c", loras="lap:/l", owner_lane=None))
    return rc, said


def test_a_carried_node_makes_the_push_quiet(tmp_path, monkeypatch):
    rc, said = _push(tmp_path, monkeypatch, away_hosts={"lap"})
    assert rc == 0 and said["state"] == "idle" and "away now" in said["detail"]


def test_a_node_that_answers_and_fails_is_still_an_error(tmp_path, monkeypatch):
    rc, said = _push(tmp_path, monkeypatch, away_hosts=set())
    assert rc == 1 and said["state"] == "error"


def test_an_away_node_is_not_a_lag_problem(tmp_path):
    import json
    from api.services.lifecycle_health import checkout_lag
    f = tmp_path / "lag.json"
    f.write_text(json.dumps({"schema": "kura-checkout-lag/1", "observed_at": 1000, "nodes": [
        {"host": "lap", "state": "away", "head": None}, {"host": "box", "state": "current", "head": "a" * 40}]}))
    assert checkout_lag(f, now=lambda: 1001)["state"] == "current"
    f.write_text(f.read_text().replace('"away"', '"unreachable"'))   # a node that answers nothing else stays a problem
    assert checkout_lag(f, now=lambda: 1001)["problems"] == ["lap"]


def test_the_intake_is_quiet_about_an_away_node(tmp_path, monkeypatch):
    ci = _load("comfy_output_intake")
    said = []
    monkeypatch.setattr(ci, "write_status", lambda host, state, detail: said.append((host, state)))
    for is_away, want in ((True, "ok"), (False, "warn")):
        said.clear()
        monkeypatch.setitem(sys.modules, "node_reach", types.SimpleNamespace(away=lambda h, a=is_away: a))
        monkeypatch.setattr(ci, "remote_ready", lambda host, inbox, now: None)
        monkeypatch.setattr(ci, "comfy_inboxes", lambda decl: {"lap": "/x"})
        monkeypatch.setattr(ci.socket, "gethostname", lambda: "box")
        monkeypatch.setattr(ci, "STATUS_DIR", tmp_path)
        monkeypatch.setattr(ci, "MIRROR", tmp_path)
        monkeypatch.setitem(sys.modules, "api.node_declaration", types.SimpleNamespace(
            load=lambda: {"canonical": {"origin": "http://127.0.0.1:9"}, "nodes": {}}))
        (tmp_path / "env").write_text("KURA_USER=u\nKURA_TOKEN=t\n")
        ci.pull(types.SimpleNamespace(dry_run=False, env=tmp_path / "env", state=tmp_path / "state.json"), {"files": {}})
        assert ("lap", want) in said
