"""scripts/owner_capture.py: every request the owner types becomes a task, nothing else does, and the hook never gets in
the owner's way (owner 2026-12-05 「仕組みで解決しろ。エージェントの賢さを頼みにするな」, kuralead)."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts/owner_capture.py"
spec = importlib.util.spec_from_file_location("owner_capture", SCRIPT)
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    env = tmp_path / "kuralead.env"
    env.write_text("KURA_AGENT_USER=kuralead\nKURA_AGENT_TOKEN=t\nKURA_URL=http://127.0.0.1:9\n")
    monkeypatch.setenv("OWNER_CAPTURE_ENV", str(env))
    return tmp_path


def spool(home) -> list[dict]:
    p = home / "state/kura/owner-capture/spool.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


@pytest.mark.parametrize("prompt", [
    "kura-cc-comfy: 済 — b45 を live に",
    "kura-cc-tagger → kura-ops 引き継ぎ",
    "primary-cc-2: 直し kura-lora v0.44.1",
    "kawalead より: 資源の件",
    "kura-ops: (3) 済",
    "kura-comfy-lab: 試験の結果",
    "kura-pr: レビュー",
    "kuralead 見張り 17:30 — 変化なし",
    "<pasted_content id=\"1\">\nkura の報告\n</pasted_content id=\"1\">",
    "<pasted_content id=\"1\">a</pasted_content id=\"1\">\n<pasted_content id=\"2\">b</pasted_content id=\"2\">",
    "<cross-session-message from=\"x\">hi</cross-session-message>",
    "はい", "了解", "OK", "それでいい", "了解です。", "  ok！ ", "",
])
def test_what_is_not_the_owner_asking_is_not_captured(prompt):
    assert not oc.is_owner_request(prompt)


@pytest.mark.parametrize("prompt", [
    "洋画風に引っ張る LoRA は根本的に削除して",
    "<pasted_content id=\"1\">\nlog\n</pasted_content id=\"1\">\nこれを直して、明日までに",
    "それでいいけど、desk は queue が空の時だけにして",
])
def test_the_owner_asking_is_captured(prompt):
    assert oc.is_owner_request(prompt)


def test_the_task_has_the_agreed_shape():
    text = "あ" * 100 + "\n二行目"
    t = oc.task_for(text, "s1", 0)
    assert (t["state"], t["owner"], t["requested_by"]) == ("requested", "kuralead", "owner")
    assert len(t["title"]) == oc.TITLE_CHARS and t["title"].endswith("…")
    assert t["note"].startswith(text) and "session s1" in t["note"]
    assert oc.task_for("短い依頼をここに書く", "s1", 0)["title"] == "短い依頼をここに書く"


def test_unreachable_kura_keeps_the_request_for_the_next_prompt(home):
    assert oc.capture({"prompt": "trainer の学習を止めて", "session_id": "s"})
    sent, left = oc.flush(time.monotonic() + 1, send=lambda c, t, to: False)
    assert (sent, left) == (0, 1)
    got = []
    assert oc.capture({"prompt": "desk の再起動は夜に", "session_id": "s"})
    sent, left = oc.flush(time.monotonic() + 1, send=lambda c, t, to: got.append(t["title"]) or True)
    assert (sent, left) == (2, 0)
    assert got == ["trainer の学習を止めて", "desk の再起動は夜に"]       # the order the owner said them
    assert spool(home) == []


def test_a_send_that_stops_halfway_keeps_the_rest_in_order(home):
    for p in ("一つ目の依頼です", "二つ目の依頼です", "三つ目の依頼です"):
        oc.capture({"prompt": p})
    calls = iter([True, False])
    sent, left = oc.flush(time.monotonic() + 1, send=lambda c, t, to: next(calls))
    assert (sent, left) == (1, 2)
    assert [t["title"] for t in spool(home)] == ["二つ目の依頼です", "三つ目の依頼です"]


def test_no_credential_keeps_the_spool(home, monkeypatch):
    monkeypatch.setenv("OWNER_CAPTURE_ENV", str(home / "missing.env"))
    oc.capture({"prompt": "資格が無くても失わない"})
    assert oc.flush(time.monotonic() + 1, send=lambda *a: True) == (0, 1)


def test_the_hook_is_silent_quick_and_never_fails(home):
    """kura is unreachable (port 9), stdin is garbage or a real prompt: exit 0, no stdout, within the budget"""
    env = {"XDG_STATE_HOME": str(home / "state"), "OWNER_CAPTURE_ENV": str(home / "kuralead.env"), "PATH": "/usr/bin:/bin"}
    for stdin in ("not json", json.dumps({"prompt": "primary の GPU を空けて", "session_id": "s"})):
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, str(SCRIPT)], input=stdin, capture_output=True, text=True, env=env, timeout=10)
        assert r.returncode == 0 and r.stdout == ""
        assert time.monotonic() - t0 < oc.BUDGET + 0.5
    assert [t["title"] for t in spool(home)] == ["primary の GPU を空けて"]


def test_the_hook_sends_to_the_task_api(home, monkeypatch):
    seen = {}

    class Resp(io.BytesIO):
        status = 201
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout):
        seen.update(url=req.full_url, auth=req.get_header("Authorization"), body=json.loads(req.data))
        return Resp(b"{}")
    monkeypatch.setattr(oc.urllib.request, "urlopen", fake_urlopen)
    oc.capture({"prompt": "タスク表に入れて", "session_id": "s"})
    assert oc.flush(time.monotonic() + 1) == (1, 0)
    assert seen["url"] == "http://127.0.0.1:9/api/tasks" and seen["auth"].startswith("Token ")
    assert seen["body"]["requested_by"] == "owner" and "_key" not in seen["body"]
