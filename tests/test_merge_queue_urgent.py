"""#478 (design kura-ops:docs/merge-urgent-478.md): an urgent request by the lead's mark — checked, recorded, and the
submitter still finds its result under the name it was queued under."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import merge_queue as mq  # noqa: E402

LEAD = json.loads((Path(mq.HERE) / "kura_task_rules.json").read_text())["watch"]["lead"]


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setenv("KURA_MERGE_QUEUE", str(tmp_path / "q"))
    monkeypatch.setenv("KURA_MERGE_WORKTREE", str(tmp_path / "wt"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    p = mq.paths()
    p["pending"].mkdir(parents=True)
    p["done"].mkdir(parents=True)
    for i, b in enumerate(("feat/a", "feat/b", "chore/pin-x")):
        name = f"17965600000000000{i:02d}-{b.replace('/', '_')}.json"
        (p["pending"] / name).write_text(json.dumps({"branch": b, "owner": "someone", "name": name}))
    return p


def urgent(branch, task=478, reason="seven runs stopped", events=({"actor": LEAD},)):
    return mq.urgent(SimpleNamespace(branch=branch, task=task, reason=reason),
                     fetch=lambda n: {"id": n, "requested_by": LEAD, "events": list(events)})


def test_the_lead_s_task_moves_the_request_to_the_head_and_keeps_the_mark(queue):
    assert urgent("chore/pin-x") == 0
    names = sorted(f.name for f in queue["pending"].glob("*.json"))
    assert names[0].startswith("0") and names[0].endswith("chore_pin-x.json")
    r = json.loads((queue["pending"] / names[0]).read_text())
    assert r["urgent"]["task"] == 478 and r["urgent"]["reason"] == "seven runs stopped" and r["urgent"]["lead"] == LEAD
    assert r["name"] == names[0][1:]                       # the name its submitter waits on


def test_a_task_the_lead_never_wrote_is_refused_even_if_it_says_requested_by_the_lead(queue):
    assert urgent("chore/pin-x", events=({"actor": "someone-else"},)) == 2
    assert not [f for f in queue["pending"].glob("0*.json")]


def test_a_reason_is_required(queue):
    assert urgent("chore/pin-x", reason="  ") == 2
    assert urgent("chore/pin-x", reason="x" * 301) == 2


def test_a_branch_not_waiting_is_refused(queue):
    assert urgent("feat/none") == 2


def test_the_result_lands_under_the_name_the_submitter_waits_on(queue, monkeypatch):
    monkeypatch.setattr(mq, "tell", lambda *a, **k: None)
    assert urgent("chore/pin-x") == 0
    f = next(queue["pending"].glob("0*.json"))
    req = json.loads(f.read_text())
    mq.finish(queue, f.name, req, "merged", "ok\n", version="1.0.0")
    done = queue["done"] / req["name"]
    assert done.exists() and json.loads(done.read_text())["urgent"]["task"] == 478
    assert not f.exists()


def test_status_shows_the_mark(queue, capsys):
    assert urgent("chore/pin-x") == 0
    mq.write_status(queue)
    s = json.loads(queue["status"].read_text())
    assert s["pending"][0]["branch"] == "chore/pin-x" and s["pending"][0]["urgent"]["task"] == 478


# the lead 12-06: one broken file must not fail a round

def test_status_skips_and_names_an_unreadable_file(queue):
    (queue["done"] / "1796-gone.json").symlink_to("1796-not-there.json")     # the 12-06 dangling link
    (queue["pending"] / "1797-broken.json").write_text("{not json")
    mq.write_status(queue)
    s = json.loads(queue["status"].read_text())
    assert "done/1796-gone.json" in s["unreadable"] and "pending/1797-broken.json" in s["unreadable"]
    assert len(s["pending"]) == 3


def test_an_unreadable_request_is_set_aside_not_left_to_hold_a_slot(queue):
    (queue["pending"] / "0000-broken.json").write_text("{not json")
    mq.set_aside(queue, "0000-broken.json")
    assert not (queue["pending"] / "0000-broken.json").exists()
    assert (queue["root"] / "unreadable" / "0000-broken.json").exists()


# the lead 12-06: a red main's fixer goes first, judged by running main's red tests

def _red_main(queue, monkeypatch, red=("tests/test_command_registry.py::test_every_entry_point",)):
    (queue["tdir"] / "main").mkdir(parents=True)
    (queue["tdir"] / "main" / "abc123.json").write_text(json.dumps({"failed": list(red), "passed": 10}))
    diffs = {"chore/pin-x": "release/extension_sources.json\n", "feat/a": "api/x.py\n", "feat/b": "api/y.py\n"}

    def git(_wt, *args):
        if args[:2] == ("rev-parse", "origin/main"):
            return SimpleNamespace(stdout="abc123\n")
        if args[0] == "diff":
            return SimpleNamespace(stdout=diffs.get(args[-1].split("...", 1)[1], ""))
        return SimpleNamespace(stdout="")
    monkeypatch.setattr(mq, "git", git)


def _search(queue, green_with):
    staged = []
    return mq.fixer_first(queue, alone=lambda wt, ids: [] if staged[-1] == green_with else list(ids),
                          prepare_=lambda p: None, compose_=lambda p: None,
                          stage_=lambda p, items: (staged.append(items[0][1]["branch"]) or ([(*items[0], "1")], []))), staged


def test_the_branch_that_greens_main_s_red_leads_and_says_why(queue, monkeypatch):
    _red_main(queue, monkeypatch)
    moved, tried = _search(queue, "chore/pin-x")
    assert moved == "chore/pin-x" and tried == ["chore/pin-x"]          # the pin is tried first
    head = sorted(queue["pending"].glob("*.json"))[0]
    u = json.loads(head.read_text())["urgent"]
    assert head.name.startswith("0") and u["by"] == "the queue" and "test_every_entry_point" in u["reason"]


def test_each_branch_is_tried_once_per_main_commit_and_a_late_fixer_still_counts(queue, monkeypatch):
    _red_main(queue, monkeypatch)
    moved, tried = _search(queue, "nobody")
    assert moved is None and len(tried) == 3
    assert json.loads((queue["tdir"] / "fixer" / "abc123.json").read_text())["fixer"] is None
    assert _search(queue, "chore/pin-x") == (None, [])                   # the same three are not tried again
    (queue["pending"] / "1796570000000000000-pin_late.json").write_text(json.dumps({"branch": "pin/late"}))
    moved, tried = _search(queue, "pin/late")
    assert moved == "pin/late" and tried == ["pin/late"]


def test_a_green_main_searches_nothing(queue, monkeypatch):
    _red_main(queue, monkeypatch, red=())
    assert _search(queue, "chore/pin-x") == (None, [])
