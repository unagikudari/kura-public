"""scripts/task_decision.py, scripts/lead_send.sh, the installer (#401, docs/notes/task-from-decision.md): a decision
from the lead becomes the receiving agent's tasks — split on (1) (2), an item naming an open #N recorded on it — once,
never blocking the prompt. Prompts are the shapes received on 12-06."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import install_task_stop_hook as inst  # noqa: E402
import task_decision as td  # noqa: E402

RULES = {"watch": {"lead": "the-lead"}, "stop_hook_agents": ["lane-a"],
         "decision": {"words": ["進めて", "OK", "実装へ", "積んで"], "reopen": ["再開"], "area": "ops", "kind": "fix"}}
TASKS = [{"id": 376, "state": "waiting", "note": "old"}, {"id": 392, "state": "waiting", "note": ""},
         {"id": 300, "state": "done", "note": ""}]
FOUR = ("the-lead (nodeb) 決めてある仕事を表に積んで (自分を owner に) 順に: (1) #376 段 1 の初回一覧、残りだけ私に "
        "(2) #366 の調べ: 原本が他の post の名前に載る経路 2 つを塞ぐ (3) #392 の path unit が回っているかの確かめ "
        "(4) 決めを受けた時に表へ積む hook の設計 1 枚。")


def test_what_is_a_decision():
    assert td.plan("the-lead (nodeb) #392 OK — 実装へ。", RULES, TASKS) == [
        {"op": "note", "task": 392, "item": "#392 OK — 実装へ。", "reopen": False}]
    assert td.plan("the-lead (nodeb) topic の行はあなたの migration で足してよいか?", RULES, TASKS) == []   # a question
    assert td.plan("lane-b: 0278 当てた、OK", RULES, TASKS) == []                                       # not the lead
    assert td.plan("the-lead 進めて [積んだ #401]", RULES, TASKS) == []                                 # the sender made it


def test_items_are_split_and_named_tasks_get_the_decision():
    steps = td.plan(FOUR, RULES, TASKS)
    assert [s["op"] for s in steps] == ["note", "add", "note", "add"]
    assert steps[0]["task"] == 376 and steps[2]["task"] == 392
    assert steps[3]["item"].startswith("決めを受けた時に表へ積む hook")
    # a finished task named without a reopen word is a new task; with one, it is reopened
    assert td.plan("the-lead #300 の続きを進めて", RULES, TASKS)[0]["op"] == "add"
    assert td.plan("the-lead #300 を再開して進めて", RULES, TASKS)[0] == {
        "op": "note", "task": 300, "item": "#300 を再開して進めて", "reopen": True}


@pytest.fixture
def api(monkeypatch, tmp_path):
    import kura_task
    calls, state = [], {"next": 900}
    monkeypatch.setattr(td, "STATE_DIR", tmp_path)
    monkeypatch.setattr(td, "LOG", tmp_path / "task-decision.jsonl")

    def call(cred, method, path, body=None, allow=()):
        calls.append((method, path, body))
        if method == "GET" and path == "/api/tasks":
            return {"tasks": TASKS}
        if method == "GET":
            return next(t for t in TASKS if f"/{t['id']}" in path)
        if method == "POST":
            state["next"] += 1
            return {"id": state["next"], **body}
        return {}
    monkeypatch.setattr(kura_task, "call", call)
    return calls


def test_run_makes_tasks_once_and_says_what_it_made(api):
    out = td.run(FOUR, "lane-a", {}, RULES)
    assert out["made"] == [901, 902] and out["noted"] == [376, 392]
    assert out["trailer"] == "[積んだ #901, #902 / 決めを記録 #376, #392]"
    adds = [b for m, p, b in api if m == "POST"]
    assert {(b["owner"], b["requested_by"], b["state"]) for b in adds} == {("lane-a", "the-lead", "requested")}
    notes = [b["note"] for m, p, b in api if m == "PATCH"]
    assert notes[0].startswith("決め ") and notes[0].endswith("| old")       # the decision first, the note kept
    api.clear()
    again = td.run(FOUR, "lane-a", {}, RULES)                                   # a resend
    assert again["again"] and not [c for c in api if c[0] != "GET"]


def _hook(monkeypatch, text, me="lane-a", call=None):
    import kura_task
    import task_stop_hook
    monkeypatch.setattr(kura_task, "rules", lambda: RULES)
    monkeypatch.setattr(kura_task, "whoami", lambda env: me)
    monkeypatch.setattr(task_stop_hook, "pane_agent", lambda: me)
    monkeypatch.setattr(kura_task, "credentials", lambda p: {})
    if call:
        monkeypatch.setattr(kura_task, "call", call)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": text})))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    return out


def test_the_hook_tells_the_agent_and_never_blocks(api, monkeypatch, tmp_path):
    env = tmp_path / "a.env"
    env.write_text("KURA_AGENT_USER=lane-a\n")
    out = _hook(monkeypatch, "the-lead (nodeb) (1) #392 OK 実装へ (2) lead_send.sh も repo に", call=None)
    assert td.main(["hook", "--env", str(env)]) == 0
    ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
    assert "[積んだ #901 / 決めを記録 #392]" in ctx

    def down(*a, **k):
        raise SystemExit("API unreachable")
    out = _hook(monkeypatch, "the-lead 別の件を進めて", call=down)
    assert td.main(["hook", "--env", str(env)]) == 0 and out.getvalue() == ""
    assert "API unreachable" in (tmp_path / "task-decision.jsonl").read_text()
    out = _hook(monkeypatch, "the-lead 進めて", me="someone-else")              # not one of the rules' agents
    assert td.main(["hook"]) == 0 and out.getvalue() == ""


def test_the_installer_adds_both_hooks_beside_the_others(tmp_path):
    other = {"hooks": [{"type": "command", "command": "python3 /x/prompt_receive.py"}]}
    s = {"hooks": {"UserPromptSubmit": [other]}, "model": "x"}
    new = inst.apply(s, tmp_path, remove=False)
    ups = new["hooks"]["UserPromptSubmit"]
    assert ups[0] == other and ups[1]["hooks"][0]["command"] == f"python3 {tmp_path}/kura/scripts/task_decision.py hook"
    assert "task_stop_hook.py" in new["hooks"]["Stop"][0]["hooks"][0]["command"] and inst.has(new)
    assert inst.apply(new, tmp_path, remove=False) == new                       # once
    gone = inst.apply(new, tmp_path, remove=True)
    assert gone["hooks"] == {"UserPromptSubmit": [other]} and not inst.has(gone)


def test_lead_send_sends_even_when_the_task_step_fails(tmp_path):
    sent = tmp_path / "sent.txt"
    conf = tmp_path / "lead-send.json"
    conf.write_text(json.dumps({"lane-a": ["sh", "-c", f'printf "%s" "$0" > {sent}', "{msg}"]}))
    env = dict(os.environ, KURA_LEAD_SEND=str(conf), KURA_LEAD_ENV=str(tmp_path / "missing.env"),
               KURA_URL="http://127.0.0.1:9", XDG_STATE_HOME=str(tmp_path / "state"))
    r = subprocess.run(["bash", str(ROOT / "scripts/lead_send.sh"), "lane-a", "lead 進めて"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert sent.read_text() == "lead 進めて" and "sending without it" in r.stderr
    r = subprocess.run(["bash", str(ROOT / "scripts/lead_send.sh"), "nobody", "x"], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode != 0 and "no send command for nobody" in r.stderr


R12 = {"watch": {"lead": "the-lead"}, "decision": {"words": ["進めて", "決め", "直して", "積んで"], "reopen": ["再開"]}}
T12 = [{"id": 415, "state": "done"}, {"id": 306, "state": "waiting"}, {"id": 401, "state": "done"}]


def test_each_task_named_at_a_sentence_start_is_its_own_item():   # 12-06: the whole text went to #306
    steps = td.plan("the-lead (nodeb) #415 進めて: runner に Nice、paused の間は始めない。足りなければ次に。#306 了解。"
                    "#401 了解、lead-send.json は置いた — これがその送りの最初。", R12, T12)
    assert steps == [{"op": "add", "follows": 415,
                      "item": "#415 進めて: runner に Nice、paused の間は始めない。足りなければ次に。"}]   # 了解 makes nothing


def test_a_decision_on_a_closed_task_is_a_new_task_that_refers_to_it():
    steps = td.plan("the-lead #401 の実地の 2 点: (a) 閉じた #415 は付かず #306 にだけ付いた (b) 数えない。直して。", R12, T12)
    assert [(s["op"], s.get("follows")) for s in steps] == [("add", 401)]


def test_words_in_quotes_and_brackets_do_not_make_a_decision():
    assert td.plan("the-lead (nodeb) 知らせ (決めではない): 『#415 進めて … #306 了解』が #306 にだけ付いた — 確かめて。",
                   R12, T12) == []
    assert td.plan("the-lead 「進めて」と書いた件", R12, T12) == []


def test_a_follow_up_task_names_the_closed_one(api):
    out = td.run("the-lead #300 の続きを進めて", "lane-a", {}, RULES)
    post = next(b for m, p, b in api if m == "POST")
    assert out["made"] and post["title"].startswith("#300 の続き: ") and post["note"].startswith("#300 の続き: ")


def test_the_lead_s_reply_settles_the_wait_it_answers():
    """the lead 12-07: a reply naming #N settles that task's pending wait on the lead — only a task the receiver owns."""
    import task_decision as td
    w = lambda i, ref, st="pending": {"id": i, "on_kind": "agent", "on_ref": ref, "standing": st}
    tasks = [{"id": 342, "owner": "lane-a", "waits": [w(1, "the-lead"), w(2, "the-lead", "retired"), w(3, "other")]},
             {"id": 601, "owner": "lane-b", "waits": [w(4, "the-lead")]},
             {"id": 7, "owner": "lane-a", "waits": [w(5, "the-lead")]}]
    text = "#342 その形でよい。#601 は別の担当の話。https://x/#7 は URL"
    assert td.answered(text, "lane-a", "the-lead", tasks) == [(342, 1)]
    assert td.answered("返事なし", "lane-a", "the-lead", tasks) == []
