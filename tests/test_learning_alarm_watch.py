"""#180 (the lead 12-07): the learning measurement's stall is a watch row. The watch reads counts without a token,
so the loopback route carries no tag names; the row is red when any job is in either alarm."""
import asyncio
import contextlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import watch_probe as wp  # noqa: E402


def test_the_route_gives_counts_not_names(monkeypatch):
    import api.services.lifecycle_health as lh
    from api.routers import info

    async def alarms(db):
        return {"state": "red", "refused": [{"tag": "secret_tag", "kind": "x", "n": 5}],
                "measuring_too_long": [{"tag": "a", "hours": 15.3}, {"tag": "b", "hours": 6.8}]}
    monkeypatch.setattr(lh, "learning_alarms", alarms, raising=False)

    class DB:
        def begin_nested(self):
            return contextlib.AsyncExitStack()
    out = asyncio.run(info.learning_alarm_counts(DB()))
    assert out == {"state": "red", "refused": 1, "measuring_too_long": 2}
    assert "secret_tag" not in json.dumps(out)


def test_the_probe_counts_jobs_in_either_alarm(monkeypatch):
    body = json.dumps({"state": "red", "refused": 1, "measuring_too_long": 7}).encode()
    monkeypatch.setattr(wp.urllib.request, "urlopen", lambda url, timeout: contextlib.nullcontext(io.BytesIO(body)))
    assert wp.learning_alarm_jobs(8001) == 8
    assert wp.main(["learning_alarm_jobs", "--port", "22"]) == 2


def test_the_row_tells_the_lead_when_any_job_stalls():
    doc = json.loads((ROOT / "registry" / "watch-checks.json").read_text())
    row = next(c for c in doc["checks"] if c["id"] == "learning-measurement-stalled")
    assert row["source"] == {"probe": "learning_alarm_jobs", "args": {"port": 8001}}
    assert row["red_rule"] == {"gt": 0} and row["notify"] == "nodeb-cc-kuralead"
