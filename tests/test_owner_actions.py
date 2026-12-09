"""kura-ops #490 (the lead 12-07; 0288, api/owner_actions.py, scripts/kura_owner.py): the owner's steps are rows on the
owner wait they end. Listed in order with why one is not ready (an earlier step, an SQL file not deployed); a run is
recorded (exit code and time, never the output); the last step satisfies the wait and frees the task."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_kura_task_table import _psql, client, db_url  # noqa: E402,F401  (the private cluster and the API)

from api import owner_actions  # noqa: E402

ME = {"x-test-user": "kura-ops"}
SQL = "scripts/sql/tag_group_publish.sql"          # in the tree: ready
NOT_YET = "scripts/sql/not_merged_yet.sql"         # not in the tree: not ready


def _owner_task(client):
    r = client("POST", "/api/tasks", {"area": "ops", "title": "SQL を当てる", "owner": "kura-ops", "requested_by": "kuralead",
                                      "kind": "ops", "state": "owner待ち",
                                      "blocked_by": [{"on": "owner", "ref": "owner", "what": "SQL"}]}, ME)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_steps_need_an_owner_wait_and_a_well_formed_line(client):
    r = client("POST", "/api/tasks", {"area": "ops", "title": "x", "owner": "kura-ops", "requested_by": "kuralead",
                                      "kind": "ops"}, ME)
    plain = r.json()["id"]
    step = {"kind": "command", "command": "true", "node": "primary", "check": "nothing"}
    assert client("POST", f"/api/tasks/{plain}/owner-actions", {"steps": [step]}, ME).status_code == 409
    tid = _owner_task(client)
    assert client("POST", f"/api/tasks/{tid}/owner-actions",
                  {"steps": [{**step, "command": None}]}, ME).status_code == 422          # a command needs its line
    assert client("POST", f"/api/tasks/{tid}/owner-actions",
                  {"steps": [{"kind": "physical", "command": "x", "node": "primary", "check": "c"}]}, ME).status_code == 422
    assert client("POST", f"/api/tasks/{tid}/owner-actions",
                  {"steps": [{**step, "requires": "../etc/passwd"}]}, ME).status_code == 422


def test_pending_lists_in_order_and_says_why_one_is_not_ready(client):
    tid = _owner_task(client)
    steps = [{"kind": "command", "command": f"sudo -u postgres psql -X -d kura -v ON_ERROR_STOP=1 < {SQL}", "node": "primary",
              "cwd": "~/kura", "check": "before/after grants printed", "requires": SQL},
             {"kind": "physical", "node": "desk", "check": "tailscale shows desk online"}]
    r = client("POST", f"/api/tasks/{tid}/owner-actions", {"steps": steps}, ME)
    assert r.status_code == 201, r.text
    first, second = r.json()["steps"]
    assert (first["ord"], second["ord"]) == (1, 2)
    other = _owner_task(client)
    client("POST", f"/api/tasks/{other}/owner-actions",
           {"steps": [{"kind": "command", "command": f"psql < {NOT_YET}", "node": "primary", "check": "c", "requires": NOT_YET}]}, ME)
    got = {s["id"]: s for s in client("GET", "/api/tasks/owner-actions/pending").json()["steps"]}
    assert got[first["id"]]["ready"]
    assert not got[second["id"]]["ready"] and "earlier step" in got[second["id"]]["not_ready"]
    late = next(s for s in got.values() if s["task_id"] == other)
    assert not late["ready"] and "not merged" in late["not_ready"]


def test_the_last_step_satisfies_the_wait_and_frees_the_task(client):
    tid = _owner_task(client)
    a, b = client("POST", f"/api/tasks/{tid}/owner-actions", {"steps": [
        {"kind": "command", "command": "true", "node": "primary", "check": "c"},
        {"kind": "physical", "node": "desk", "check": "c"}]}, ME).json()["steps"]
    r = client("POST", f"/api/tasks/owner-actions/{a['id']}/result", {"state": "ran", "exit_code": 0, "duration_s": 3},
               {"x-api-key": "the-key"})
    assert r.status_code == 422                                              # the machine key must say who
    r = client("POST", f"/api/tasks/owner-actions/{a['id']}/result",
               {"state": "ran", "exit_code": 0, "duration_s": 3, "by": "owner"}, {"x-api-key": "the-key"})
    assert r.status_code == 200 and "returned" not in r.json()
    assert client("POST", f"/api/tasks/owner-actions/{a['id']}/result", {"state": "ran", "by": "owner"},
                  {"x-api-key": "the-key"}).status_code == 409               # recorded once
    r = client("POST", f"/api/tasks/owner-actions/{b['id']}/result", {"state": "ran", "by": "owner"},
               {"x-api-key": "the-key"})
    assert r.json()["returned"] == [tid]
    t = client("GET", f"/api/tasks/{tid}").json()
    assert t["state"] == "requested"
    assert any((e.get("change") or {}).get("owner_action") == a["id"] for e in t["events"])


def test_the_owner_command_refuses_another_machine_and_records_a_run(monkeypatch, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import kura_owner as ko
    step = {"id": 7, "task_id": 1, "title": "t", "kind": "command", "command": "exit 3", "node": "primary", "cwd": None,
            "check_text": "look", "ready": True}
    calls = []
    monkeypatch.setattr(ko.kura_task, "credentials", lambda env: {"url": "u", "auth": None})
    monkeypatch.setattr(ko.kura_task, "call", lambda c, m, p, body=None, **k: (
        calls.append((m, p, body)) or ({"steps": [step]} if m == "GET" else {})))
    monkeypatch.setenv("KURA_NODE", "nodeb")
    assert ko.main(["run", "7"], ask=lambda q: "y") == 2                     # another machine
    monkeypatch.setenv("KURA_NODE", "primary")
    assert ko.main(["run", "7"], ask=lambda q: "n") == 1                     # not confirmed: nothing recorded
    assert not [c for c in calls if c[0] == "POST"]
    assert ko.main(["run", "7"], ask=lambda q: "y") == 1
    post = [c for c in calls if c[0] == "POST"][-1]
    assert post[1] == "/api/tasks/owner-actions/7/result"
    assert post[2]["state"] == "failed" and post[2]["exit_code"] == 3 and post[2]["by"] == "owner"
    assert "output" not in post[2]


def test_readiness_follows_the_deployed_tree(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "x.sql").write_text("SELECT 1;")
    s = {"requires_path": "scripts/x.sql"}
    assert owner_actions.ready(s, False, tmp_path) is None
    assert "not merged" in owner_actions.ready({"requires_path": "scripts/y.sql"}, False, tmp_path)
