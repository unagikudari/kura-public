"""#207: stalled work turns red — the three checks as facts (scripts/task_watch.py)."""
import json
from types import SimpleNamespace
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kura_task  # noqa: E402
import task_watch as w  # noqa: E402

TZ = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 5, 21, 0, tzinfo=TZ).timestamp()


def iso(hours_ago):
    return datetime.fromtimestamp(NOW - hours_ago * 3600, TZ).isoformat()


def task(i, state, owner="a", note="", hours_ago=0.1, waits=None):
    return {"id": i, "state": state, "owner": owner, "note": note, "requested_by": "kuralead",
            "created_at": iso(hours_ago), "updated_at": iso(hours_ago), "waits": waits or []}


RULES = kura_task.rules()


def checks(tasks, agents=None, idle_since=None):
    return {(r["check"], r.get("task"), r.get("agent")) for r in w.reds(tasks, agents or {}, idle_since or {}, RULES, NOW)}


def test_idle_with_a_takeable_task_is_red_only_after_the_hold():
    tasks = [task(1, "requested", owner="a")]
    assert ("idle_with_open", 1, "a") in checks(tasks, {"a": "idle"}, {"a": NOW - 16 * 60})
    assert not any(c[0] == "idle_with_open" for c in checks(tasks, {"a": "idle"}, {"a": NOW - 5 * 60}))
    assert not any(c[0] == "idle_with_open" for c in checks(tasks, {"a": "working"}))
    assert not any(c[0] == "idle_with_open" for c in checks([task(1, "waiting", owner="a")], {"a": "idle"}, {"a": 0}))


def test_waiting_needs_something_that_moves():
    assert ("wait_without_target", 2, "a") in checks([task(2, "waiting", note="あとで")])
    assert ("wait_without_target", 2, "a") in checks([task(2, "waiting", note="待つ相手 #3"), task(3, "done")])
    assert not any(c[0] == "wait_without_target" for c in checks([task(2, "waiting", note="#3"), task(3, "working")]))
    assert ("wait_without_target", 2, "a") in checks([task(2, "waiting", note="待つ相手 b")], {"b": "idle"})
    assert not any(c[0] == "wait_without_target" for c in checks([task(2, "waiting", note="待つ相手 b")], {"b": "working"}))
    assert not any(c[0] == "wait_without_target" for c in checks([task(2, "waiting", note="待つ相手 owner")]))
    # a time: fine until it passes
    assert not any(c[0] == "wait_without_target" for c in checks([task(2, "waiting", note="12-06 05:30 の 1 本")]))
    assert ("wait_without_target", 2, "a") in checks([task(2, "waiting", note="12-05 05:30 の 1 本")])


def test_unmoved():
    assert ("unmoved", 4, "a") in checks([task(4, "testing", hours_ago=3)])
    assert not any(c[0] == "unmoved" for c in checks([task(4, "testing", hours_ago=1)]))
    assert ("unmoved", 5, "a") in checks([task(5, "requested", hours_ago=25)])
    assert not any(c[0] == "unmoved" for c in checks([task(5, "working", hours_ago=99)]))


def test_status_and_notice_only_on_change(tmp_path):
    reds = w.reds([task(4, "testing", hours_ago=3)], {}, {}, RULES, NOW)
    w.write_status(tmp_path / "s.json", reds, NOW, "nodeb-cc-kuralead")
    doc = json.loads((tmp_path / "s.json").read_text())
    assert doc["schema"] == "kura-status/1" and doc["state"] == "error" and doc["owner_lane"] == "nodeb-cc-kuralead"
    seen = tmp_path / "seen.json"
    assert len(w.changed(reds, seen)[0]) == 1
    assert len(w.changed(reds, seen)[0]) == 1          # untold (notice failed): still new next time
    w.remember(reds, seen)
    assert w.changed(reds, seen) == ([], [])
    assert w.changed([], seen) == ([], ["unmoved:4"])


def test_an_unreachable_source_is_skipped_not_idle():
    class R:
        stdout = json.dumps({"result": {"agents": [{"name": "a", "agent_status": "idle"}]}})
    def run(argv, **kw):
        if argv[0] == "bad":
            raise OSError
        return R()
    assert w.agent_status([["bad"], ["ok"]], run=run) == {"a": "idle"}


def test_a_unit_without_local_bin_still_finds_herdr():
    import os
    assert str(Path.home() / ".local/bin") in os.environ["PATH"].split(os.pathsep)


# #227: a waiting task's blocker is its pending waits; reds go to the owner's Review lane

def _wait(kind, ref, **kw):
    return {"on_kind": kind, "on_ref": ref, "on_task": kw.get("on_task"), "on_at": kw.get("on_at"), "what": "",
            "standing": "pending"}


def test_waits_decide_whether_a_wait_moves():
    done = task(1, "done")
    moving = task(2, "waiting", waits=[_wait("task", "1", on_task=1), _wait("agent", "kura-cc-comfy")])
    stuck = task(3, "waiting", waits=[_wait("task", "1", on_task=1)])
    owner = task(4, "owner_waiting", waits=[_wait("owner", "owner")])
    found = {r["task"] for r in w.reds([done, moving, stuck, owner], {"kura-cc-comfy": "working"}, {}, RULES, NOW)
             if r["check"] == "wait_without_target"}
    assert found == {3}


def test_lanes_come_from_kawas_roster():
    doc = {"lane_bindings": {"trainer": {"trainer-cc-kura-comfy": "kura-cc-comfy"},
                             "primary": {"primary-cc-kura-ops": "kura-ops"}, "nodeb": {"nodeb-cc-kuralead": "kuralead"}}}

    class R:
        def __init__(self, rc, out): self.returncode, self.stdout = rc, out
    calls = []

    def run(argv, **kw):
        calls.append(argv[-1])
        return R(128, "") if argv[-1].startswith("refs/remotes") else R(0, json.dumps(doc))
    assert w.roster_lanes(Path("/k"), run=run) == {"kura-cc-comfy": "trainer-cc-kura-comfy", "kura-ops": "primary-cc-kura-ops",
                                                   "kuralead": "nodeb-cc-kuralead"}
    assert calls == ["refs/remotes/origin/main:registry/agents.json", "refs/heads/main:registry/agents.json"]


def test_reds_go_to_their_owner_and_only_the_rest_to_the_lead():
    lanes = {"kura-ops": "primary-cc-kura-ops", "kuralead": "nodeb-cc-kuralead"}
    found = [{"key": "a", "agent": "kura-ops"}, {"key": "b", "agent": "kuralead"}, {"key": "c", "agent": "stranger"},
             {"key": "d"}]
    got = w.route(found, lanes, "kuralead")
    assert [r["key"] for r in got["kura-ops"]] == ["a"]
    assert [r["key"] for r in got["kuralead"]] == ["b", "c", "d"]


def test_a_failed_run_turns_the_leads_status_red(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "STATE_DIR", tmp_path)
    w.failed("GET /api/tasks: HTTP 502", now=NOW)
    doc = json.loads((tmp_path / "status/kura-task-watch.json").read_text())
    assert doc["state"] == "error" and "HTTP 502" in doc["detail"]


def test_mains_red_test_is_red_on_its_owner_whatever_the_state():
    red = task(7, "waiting", owner="b", note="12-31 23:00")
    red.update(title="main で赤: tests/test_x.py", requested_by="merge-local")
    other = task(8, "requested", owner="b")
    other.update(title="main で赤: tests/test_y.py", requested_by="someone")      # only the merge tool's own tasks
    closed = task(9, "done", owner="b")
    closed.update(title="main で赤: tests/test_z.py", requested_by="merge-local")
    found = checks([red, other, closed])
    assert ("main_red", 7, "b") in found
    assert not any(c == "main_red" and t in (8, 9) for c, t, _ in found)


def test_an_agent_that_took_a_turn_between_two_looks_is_not_idle_since_the_first(tmp_path):   # kura #208
    """The watch looks every 15 min; an agent between turns at each look was reported "idle 180 min" while it worked.
    herdr's state_change_seq moves with each turn: when it moved, the idle starts at this look."""
    p = tmp_path / "idle.json"
    assert w.track_idle({"a": "idle", "b": "idle"}, p, 1000.0, {"a": 5, "b": 9}) == {"a": 1000.0, "b": 1000.0}
    got = w.track_idle({"a": "idle", "b": "idle"}, p, 1900.0, {"a": 5, "b": 12})
    assert got == {"a": 1000.0, "b": 1900.0}                     # a: still the same idle; b: took a turn in between
    assert w.track_idle({"a": "working"}, p, 2800.0, {"a": 6}) == {}
    p.write_text('{"c": 500.0}')                                 # the file written before seqs were kept
    assert w.track_idle({"c": "idle"}, p, 900.0, {"c": 3}) == {"c": 500.0}


def test_agent_status_keeps_herdr_s_turn_counter():
    def run(argv, **k):
        return SimpleNamespace(stdout=json.dumps({"result": {"agents": [{"name": "a", "agent_status": "idle",
                                                                          "state_change_seq": 41}]}}))
    seqs = {}
    assert w.agent_status([["x"]], run=run, seqs=seqs) == {"a": "idle"} and seqs == {"a": 41}
