"""kura #21 (the lead 12-07; Review's lead: Review runs it at 07:00 like the watch): the owner's morning report is a
declaration next to the watch — typed probe references only, short or declared values, known lanes."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import watch_probe as wp  # noqa: E402

DOC = json.loads((ROOT / "registry" / "owner-report.json").read_text())
FREE = {"argv", "cmd", "command", "sh", "shell", "url", "path", "glob", "sql"}


def keys(o):
    if isinstance(o, dict):
        return set(o) | set().union(*(keys(v) for v in o.values()))
    return set().union(*(keys(v) for v in o)) if isinstance(o, list) and o else set()


def test_the_report_is_declared_like_the_watch():
    assert DOC["schema"] == "kura-owner-report/1" and re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", DOC["at"])
    ids = [i["id"] for i in DOC["items"]]
    assert len(ids) == len(set(ids))
    import commands_registry
    reg = commands_registry.load(ROOT)  # core + composed fragments (registry split)
    lanes = {reg["owner_lane"]} | {r["owner_lane"] for r in reg["entries"].values() if "owner_lane" in r}
    for item in DOC["items"]:
        assert set(item) == {"id", "what", "machine", "source", "timeout_seconds", "owner_lane"}, item["id"]
        assert not keys(item["source"]) & FREE
        fn, types, _ = wp.PROBES[item["source"]["probe"]]
        assert set(item["source"]["args"]) == set(types)
        for k, v in item["source"]["args"].items():
            wp.typed(types[k], str(v))
        assert item["owner_lane"] in lanes and 0 < item["timeout_seconds"] <= 600


def test_minutes_by_reason_carries_declared_reasons_and_whole_minutes_only():
    assert wp.output_ok("minutes_by_reason", {"学習": 482, "失敗の後": 753})
    assert not wp.output_ok("minutes_by_reason", {"学習": 482, "password": 1})       # an undeclared key
    assert not wp.output_ok("minutes_by_reason", {"学習": "482"})
    assert not wp.output_ok("minutes_by_reason", {"学習": 2000})                      # more than a day
    assert not wp.output_ok("minutes_by_reason", [482])


def test_the_idle_probe_reads_the_report_s_minutes(monkeypatch):
    class R:
        stdout = json.dumps({"day": "2026-12-06", "minutes": {"学習": 482, "列が空": 2}})
    assert wp.lora_idle_minutes("yesterday", run=lambda *a, **k: R()) == {"学習": 482, "列が空": 2}
    assert wp.main(["lora_idle_minutes", "--day", "2026-12-01"]) == 2        # only the declared day
