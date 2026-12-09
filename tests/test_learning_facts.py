"""#295 2f (a): a learning job directory's facts become steps of its execution, each once."""
from __future__ import annotations

import asyncio
import json

from tagger import learning_facts as F


def _job(tmp_path):
    (tmp_path / "dispatch-intent.json").write_text(json.dumps({"schema": "tagger-dispatch-intent/1",
                                                               "job_sha256": "a" * 64, "unit": "kura-learn-x"}))
    (tmp_path / "launch-attempt-1.json").write_text(json.dumps({"job_sha256": "a" * 64, "unit": "kura-learn-x"}))
    (tmp_path / "launch-attempt-2.json").write_text(json.dumps({"job_sha256": "a" * 64, "unit": "kura-learn-x"}))
    (tmp_path / "oom-1.json").write_text(json.dumps({"schema": "tagger-oom-stop/1", "at": 5, "phase": "measure"}))
    (tmp_path / "oom-exhausted.json").write_text(json.dumps({"hosts": ["node-b"]}))
    (tmp_path / "launch-attempt-x.json").write_text("{}")          # not a numbered attempt: ignored
    return tmp_path


def test_the_job_directory_s_facts(tmp_path):
    facts = F.job_facts(_job(tmp_path), "anal", 9750, {"tag": "anal", "event": 9750, "state": "measuring"})
    actions = [a for a, _ in facts]
    assert actions == ["dispatched", "launch", "launch", "oom", "oom", "progress"]
    assert facts[1][1]["attempt"] == 1 and facts[4][1] == {"file": "oom-exhausted.json", "exhausted": True,
                                                           "hosts": ["node-b"]}
    other = F.job_facts(tmp_path, "anal", 9750, {"tag": "anal", "event": 1, "state": "measuring"})
    assert "progress" not in [a for a, _ in other]                  # another job's progress is not this one's


def test_each_fact_is_written_once(tmp_path, monkeypatch):
    root = _job(tmp_path)
    from api.tagger_core import learning_artifacts, learning_status
    monkeypatch.setattr(learning_artifacts, "job_root", lambda tag, event: root)
    monkeypatch.setattr(learning_status, "read", lambda: None)
    written = []

    class DB:
        async def execute(self, *a, **k):
            class R:
                def all(self_inner):
                    return [(action, detail) for action, detail in written]
            return R()

        async def rollback(self):
            pass

    async def advance(action, detail):
        written.append((action, detail))

    assert asyncio.run(F.record_job_facts(DB(), "anal", 9750, advance)) == 5
    assert asyncio.run(F.record_job_facts(DB(), "anal", 9750, advance)) == 0     # already recorded
    (root / "launch-attempt-3.json").write_text(json.dumps({"job_sha256": "a" * 64}))
    assert asyncio.run(F.record_job_facts(DB(), "anal", 9750, advance)) == 1
