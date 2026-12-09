"""kura #447: the lead's sends that the receiver refused (agent_blocked) are kept and sent again, per agent in order."""
from types import SimpleNamespace

import pytest

from scripts import lead_send_queue as m

CONF = {"kura-x": ["ssh", "node", "herdr agent prompt x {msg}"], "kura-y": ["ssh", "node", "herdr agent prompt y {msg}"]}


@pytest.fixture
def herdr(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "STATE", tmp_path); monkeypatch.setattr(m, "PENDING", tmp_path / "pending.jsonl")
    monkeypatch.setattr(m, "LOG", tmp_path / "sent.log")
    w = SimpleNamespace(blocked={"kura-x"}, got=[])
    def run(cmd, **k):
        agent = "kura-x" if " x " in cmd[-1] else "kura-y"
        if agent in w.blocked:
            return SimpleNamespace(returncode=1, stdout='{"error":{"code":"agent_blocked"}}', stderr="")
        w.got.append((agent, cmd[-1]))
        return SimpleNamespace(returncode=0, stdout='{"result":{"type":"agent_prompted"}}', stderr="")
    w.run = run
    return w


def test_a_refused_send_waits_and_goes_first_when_the_pane_is_free(herdr):
    assert m.send(CONF, "kura-x", "first", herdr.run) == (False, "agent_blocked")
    assert m.send(CONF, "kura-x", "second 'quoted' $HOME", herdr.run) == (False, "waiting behind earlier sends")
    assert m.send(CONF, "kura-y", "other agent", herdr.run) == (True, "")     # another agent is not held up
    herdr.blocked.clear()
    assert m.send(CONF, "kura-x", "third", herdr.run) == (True, "")
    texts = [c for a, c in herdr.got if a == "kura-x"]
    assert "再送" in texts[0] and "first" in texts[0] and "second" in texts[1] and texts[2].endswith("third")
    assert "$HOME" in texts[1] and "quoted" in texts[1]      # quoted for ssh, not expanded
    assert m._read() == []


def test_the_flush_stops_at_an_agents_first_refusal(herdr):
    m.send(CONF, "kura-x", "a", herdr.run); m.send(CONF, "kura-x", "b", herdr.run)
    assert m.flush(CONF, run=herdr.run) == {"kura-x": (0, 2)}
    assert [r["text"] for r in m._read()] == ["a", "b"] and m._read()[0]["tries"] == 3   # sending b retried a once
    herdr.blocked.clear()
    assert m.flush(CONF, run=herdr.run) == {"kura-x": (2, 0)}


def test_an_unknown_agent_is_refused_before_anything_waits(herdr):
    with pytest.raises(SystemExit):
        m.send(CONF, "nobody", "x", herdr.run)
    assert m._read() == []
