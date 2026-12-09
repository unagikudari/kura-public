"""#208: an agent takes its next task from the table, and does not stop while it has one (owner 12-05:
『毎回 lead がマイクロマネジメントしなければならないの？ task 機能は役に立ってないの？』)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import kura_task  # noqa: E402
import task_stop_hook  # noqa: E402

RULES = kura_task.rules()


def task(i, owner="me", state="requested", by="kura-cc-web", at="2026-12-05T01:00", **kw):
    return {"id": i, "owner": owner, "state": state, "requested_by": by, "created_at": at, "title": f"t{i}",
            "area": "ops", "note": "", **kw}


def test_the_rules_are_data_with_their_shape():
    assert RULES["schema"] == "kura-task-rules/1"
    assert set(RULES["takeable"]) == {"working", "requested"}
    assert [r["by"] for r in RULES["order"]] == ["state", "requested_by", "priority", "created_at"]


def test_pick_finishes_what_was_started_then_the_owners_then_the_leads_then_the_oldest():
    tasks = [task(1, by="kura-cc-web", at="2026-12-01"), task(2, by="kuralead", at="2026-12-04"),
             task(3, by="owner", at="2026-12-05"), task(4, state="working", by="kura-cc-web", at="2026-12-05"),
             task(5, by="owner", at="2026-12-02")]
    assert [t["id"] for t in kura_task.pick(tasks, "me", RULES)] == [4, 5, 3, 2, 1]


def test_pick_puts_a_higher_priority_first_among_the_same_requesters(): # #208 step 2: smaller is sooner
    tasks = [task(1, at="2026-12-01", priority=50), task(2, at="2026-12-04", priority=10), task(3, at="2026-12-02"),
             task(4, by="owner", at="2026-12-05", priority=90), task(5, state="working", priority=100)]
    assert [t["id"] for t in kura_task.pick(tasks, "me", RULES)] == [5, 4, 2, 1, 3]   # 3 has none: after the numbered


def test_pick_leaves_others_tasks_and_what_waits_on_someone():
    tasks = [task(1, owner="other"), task(2, state="waiting"), task(3, state="owner_waiting"),
             task(4, state="testing"), task(5, state="done")]
    assert kura_task.pick(tasks, "me", RULES) == []


@pytest.fixture
def api(monkeypatch):
    sent, state = [], {"tasks": [], "patch": None}
    monkeypatch.setattr(kura_task, "credentials", lambda env: {"url": "http://x", "auth": None})
    monkeypatch.setattr(kura_task, "whoami", lambda env: "me")

    def call(cred, method, path, body=None, allow=()):
        sent.append((method, path, body))
        if method == "GET":
            return {"tasks": state["tasks"]}
        if state["patch"] in allow:
            return {"_status": state["patch"], "detail": "design_required"}
        return {**next(t for t in state["tasks"] if path.endswith(f"/{t['id']}")), **body}
    monkeypatch.setattr(kura_task, "call", call)
    return sent, state


def test_next_takes_a_requested_task_and_makes_it_working(api, capsys):
    sent, state = api
    state["tasks"] = [task(7, by="owner")]
    assert kura_task.main(["next"]) == 0
    assert sent[-1] == ("PATCH", "/api/tasks/7", {"state": "working"})
    assert "#7" in capsys.readouterr().out


def test_next_peek_changes_nothing(api):
    sent, state = api
    state["tasks"] = [task(7)]
    assert kura_task.main(["next", "--peek"]) == 0
    assert [m for m, _, _ in sent] == ["GET"]


def test_next_says_design_first_when_the_gate_refuses(api, capsys):
    sent, state = api
    state["tasks"], state["patch"] = [task(8, kind="feature")], 409
    assert kura_task.main(["next"]) == 0
    assert "先に設計" in capsys.readouterr().out


def test_next_with_nothing_takeable_exits_3(api, capsys):
    _, state = api
    state["tasks"] = [task(1, state="waiting")]
    assert kura_task.main(["next"]) == 3


def test_the_hook_blocks_a_stop_while_something_is_takeable():
    out, remember = task_stop_hook.decide({}, "me", [task(9, by="owner")], RULES, idle_seen=False)
    assert out["decision"] == "block" and "#9" in out["reason"] and "kura_task.py next" in out["reason"]
    assert remember == "busy"


def test_the_hook_never_blocks_twice_in_one_stop():
    assert task_stop_hook.decide({"stop_hook_active": True}, "me", [task(9)], RULES, idle_seen=False) == (None, "skip")


def test_the_hook_tells_the_lead_once_when_free():
    assert task_stop_hook.decide({}, "me", [], RULES, idle_seen=False) == (None, "idle_notified")
    assert task_stop_hook.decide({}, "me", [], RULES, idle_seen=True) == (None, "idle")


def test_the_hook_lets_the_agent_stop_when_anything_is_wrong(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(task_stop_hook, "STATE_DIR", tmp_path)
    monkeypatch.setattr(kura_task, "rules", lambda: {**RULES, "stop_hook_agents": ["me"]})
    monkeypatch.setattr(task_stop_hook, "pane_agent", lambda: "me")
    monkeypatch.setattr(task_stop_hook, "reader", lambda me, env: (_ for _ in ()).throw(SystemExit("no api")))
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("{}"))
    assert task_stop_hook.main([]) == 0
    assert capsys.readouterr().out == ""


def test_the_hook_end_to_end_blocks_and_notifies_once(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(task_stop_hook, "STATE_DIR", tmp_path)
    monkeypatch.setattr(kura_task, "rules", lambda: {**RULES, "stop_hook_agents": ["me"]})
    monkeypatch.setattr(task_stop_hook, "pane_agent", lambda: "me")
    monkeypatch.setattr(task_stop_hook, "reader", lambda me, env: {"url": "http://x", "auth": None})
    tasks = {"tasks": [task(5)]}
    monkeypatch.setattr(kura_task, "call", lambda *a, **k: tasks)
    launched = []
    monkeypatch.setattr(task_stop_hook.subprocess, "Popen", lambda cmd, **k: launched.append(cmd))
    io = __import__("io")
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    task_stop_hook.main([])
    assert json.loads(capsys.readouterr().out)["decision"] == "block"
    tasks["tasks"] = []
    for _ in range(2):
        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        task_stop_hook.main([])
    assert len(launched) == 1 and "me" in launched[0][-1]
    log = [json.loads(x) for x in (tmp_path / "task-stop-hook.jsonl").read_text().splitlines()]
    assert [(x["agent"], x["decision"], x["task"]) for x in log] == [("me", "busy", 5), ("me", "idle_notified", None), ("me", "idle", None)]


def test_the_hook_acts_only_for_the_listed_agents_and_never_for_the_lead(monkeypatch, capsys, tmp_path):
    assert "kuralead" not in RULES["stop_hook_agents"]
    assert {"kura-cc-tagger", "primary-cc-2", "kura-cc-web", "kura-cc-comfy", "kura-comfy-lab", "kura-pr"} <= set(RULES["stop_hook_agents"])
    monkeypatch.setattr(task_stop_hook, "STATE_DIR", tmp_path)
    called = []
    monkeypatch.setattr(kura_task, "call", lambda *a, **k: called.append(a) or {"tasks": [task(5, owner="kuralead")]})
    for who in ("kuralead", "kawalead", None):
        monkeypatch.setattr(task_stop_hook, "pane_agent", lambda who=who: who)
        monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("{}"))
        assert task_stop_hook.main([]) == 0
    assert capsys.readouterr().out == "" and called == [] and not list(tmp_path.iterdir())


def test_the_installer_adds_one_line_keeps_the_rest_and_takes_it_out(tmp_path):
    import install_task_stop_hook as inst
    cfg = tmp_path / ".claude" / "settings.json"
    cfg.parent.mkdir()
    other = {"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "review"}]}],
                                     "Stop": [{"hooks": [{"type": "command", "command": "other-stop"}]}]}}
    cfg.write_text(json.dumps(other))
    assert inst.main([], home=tmp_path) == 0
    got = json.loads(cfg.read_text())
    assert got["model"] == "x" and got["hooks"]["SessionStart"] == other["hooks"]["SessionStart"]
    assert len(got["hooks"]["Stop"]) == 2 and str(tmp_path) + "/kura/scripts/task_stop_hook.py" in json.dumps(got)
    assert len(list(cfg.parent.glob("settings.json.before-task-stop-hook-*"))) == 1
    assert inst.main([], home=tmp_path) == 0 and json.loads(cfg.read_text()) == got        # once
    assert inst.main(["--check"], home=tmp_path) == 0
    assert inst.main(["--remove"], home=tmp_path) == 0
    assert json.loads(cfg.read_text()) == other


def test_a_wait_time_reads_in_japan_time():
    """the API returns UTC (12-05 15:30+00:00 is 12-06 00:30 in Japan); kura-ops 12-05 read 15:30 and thought it wrong"""
    w = {"on_kind": "at", "on_ref": "2026-12-06T00:30:00+09:00", "on_at": "2026-12-05T15:30:00+00:00", "what": ""}
    assert kura_task.wait_text(w) == "12-06 00:30"


def test_an_empty_next_says_what_it_left_out_and_why():   # #208 (the lead 12-06: the watch and next disagreed)
    tasks = [task(1, state="waiting"), task(2, state="testing"), task(3, state="waiting"), task(4, state="done"),
             task(5, owner="someone-else")]
    why = kura_task.not_taken(tasks, "me", RULES)
    assert "待ち 2 (#1, #3)" in why and "試験中 1 (#2)" in why and "#4" not in why and "#5" not in why
    assert "no open task is owned by 'nobody'" in kura_task.not_taken(tasks, "nobody", RULES)
    assert kura_task.pick(tasks, "me", RULES) == []          # the watch's rule says the same: nothing to take
