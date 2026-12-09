"""kura #180: the lead's watch as data — registry/watch-checks.json declares each check; Review's watcher runs them.

Held here (Review's lead 12-06): a check names a probe of scripts/watch_probe.py with typed arguments — never a command
line; every row has an interval (above a floor) and a timeout; an ne_ref's ref is the same typed form; a value is a
number, flag or short token only. Plus the shape, the lanes, and the lead's six items.
"""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import watch_probe as wp  # noqa: E402

DOC = json.loads((ROOT / "registry" / "watch-checks.json").read_text())
CHECKS = DOC["checks"]
FIELDS = {"id", "item", "what", "machine", "source", "red_rule", "hold", "interval_seconds", "timeout_seconds",
          "notify", "judgment", "owner_lane"}
FREE = {"argv", "cmd", "command", "sh", "shell", "url", "path", "glob", "sql"}


def lanes() -> set[str]:
    import commands_registry
    reg = commands_registry.load(ROOT)  # core + composed fragments (registry split)
    return {reg["owner_lane"]} | {r["owner_lane"] for r in reg["entries"].values() if "owner_lane" in r}


def rules(rule: dict) -> set[str]:
    out = set()
    for k, v in rule.items():
        out.add(k)
        if k in ("any", "all"):
            for r in v:
                out |= rules(r)
    return out


def keys(o) -> set[str]:
    if isinstance(o, dict):
        return set(o) | set().union(*(keys(v) for v in o.values()))
    if isinstance(o, list):
        return set().union(*(keys(v) for v in o)) if o else set()
    return set()


def typed_source_ok(src: dict) -> None:
    """A probe reference with arguments of the probe's types, or a typed task query."""
    if "probe" in src:
        assert src["probe"] in wp.PROBES, src
        _, types, _ = wp.PROBES[src["probe"]]
        assert set(src["args"]) == set(types), src
        for k, v in src["args"].items():
            wp.typed(types[k], str(v))
    else:
        q = DOC["task_queries"][src["query"]]
        assert set(src["args"]) == set(q["args"]), src
        assert all(isinstance(v, int) for v in src["args"].values())


def test_every_row_is_complete_and_unique():
    ids = [c["id"] for c in CHECKS]
    assert len(ids) == len(set(ids))
    for c in CHECKS:
        assert set(c) == FIELDS, (c["id"], set(c) ^ FIELDS)
        assert re.fullmatch(r"[a-z][a-z0-9-]*", c["id"])
        assert re.fullmatch(r"[0-9]+m", c["hold"]), c["id"]
        assert isinstance(c["judgment"], bool)


def test_no_check_carries_a_command_line_or_a_free_place():   # Review's lead 12-06 ①
    for c in CHECKS:
        assert not keys(c["source"]) & FREE, f"{c['id']}: {keys(c['source']) & FREE}"


def test_every_source_and_ref_is_a_typed_reference():   # ① and ③
    for c in CHECKS:
        typed_source_ok(c["source"])
        if "ne_ref" in c["red_rule"]:
            ref = c["source"]["ref"]
            assert set(ref) == {"machine", "probe", "args"}, c["id"]
            typed_source_ok(ref)
            assert wp.PROBES[ref["probe"]][2] == wp.PROBES[c["source"]["probe"]][2], f"{c['id']}: compares unlike values"


def test_every_row_has_an_interval_above_the_floor_and_a_timeout_inside_it():   # ②
    for c in CHECKS:
        assert c["interval_seconds"] >= DOC["interval_floor_seconds"], c["id"]
        assert 0 < c["timeout_seconds"] < c["interval_seconds"], c["id"]


def test_rules_are_the_ones_the_file_defines():
    for c in CHECKS:
        assert rules(c["red_rule"]) <= set(DOC["red_rules"]), c["id"]


def test_notices_go_to_known_lanes():
    known = lanes()
    for c in CHECKS:
        assert c["owner_lane"] in known, c["id"]
        assert c["notify"] in known or c["notify"] == "$row.owner", c["id"]


def test_the_lead_s_six_items_are_all_there():   # the lead 12-06: today's six items are the first checks
    assert {1, 2, 3, 4, 5, 6} <= {c["item"] for c in CHECKS}


# the probes: read-only, typed, short values (④)

def test_a_probe_refuses_a_place_or_a_value_outside_its_types():
    assert wp.main(["pending_count", "--which", "/etc/passwd"]) == 2
    assert wp.main(["api_commit", "--port", "22"]) == 2
    assert wp.main(["git_ref", "--ref", "HEAD; rm -rf /"]) == 2
    assert wp.main(["herdr_agent_present", "--session", "review", "--agent", "$(id)"]) == 2
    assert wp.main(["no_such_probe"]) == 2


@pytest.mark.parametrize("kind,value,ok", [("count", 3, True), ("count", True, False), ("count", "3", False),
                                           ("flag", False, True), ("token", "bf009522", True),
                                           ("token", "password=hunter2", False), ("token", "/home/x/.env", False)])
def test_a_value_is_only_a_number_a_flag_or_a_short_token(kind, value, ok):
    assert wp.output_ok(kind, value) is ok


def _queue(tmp_path, marks):
    run = tmp_path / "run"
    run.mkdir(parents=True)
    for name in marks:
        (run / name).touch()
    return tmp_path


def test_the_queue_probes_count_training_and_unbacked_marks(tmp_path):
    q = _queue(tmp_path, ["1-a.running", "1-a.trained", "2-b.running", "3-c.running", "3-c.waiting", "4-d.running"])
    assert wp.lora_training(q) == 2                                       # 2-b and 4-d
    assert wp.lora_unbacked(q, procs=lambda: {"1-a", "2-b", "3-c", "4-d"}, active=lambda n: False) == 0
    assert wp.lora_unbacked(q, procs=lambda: {"1-a", "2-b"}, active=lambda n: n == "3-c") == 1   # 4-d: nothing runs it
    assert wp.lora_unbacked(q, procs=lambda: {"1-a", "2-b", "3-c", "4-d", "9-z"}, active=lambda n: False) == 1  # 9-z


def test_pending_counts_lines_without_showing_them(tmp_path, monkeypatch):
    f = tmp_path / "p"
    f.write_text("12-06 18:55\tsecret-looking text\n\n12-06 19:15\tanother\n")
    monkeypatch.setitem(wp.PENDING, "lead-send", f)
    assert wp.pending_count("lead-send") == 2
    monkeypatch.setitem(wp.PENDING, "lead-send", tmp_path / "absent")
    assert wp.pending_count("lead-send") == 0


def test_a_backup_s_age_is_days_since_its_last_success_or_never(tmp_path, monkeypatch):   # kura #460
    from datetime import datetime, timezone
    monkeypatch.setattr(wp, "STATE", tmp_path)
    assert wp.backup_age_days("claim-storage") == wp.NEVER
    d = tmp_path / "kura" / "backup-last-success"
    d.mkdir(parents=True)
    (d / "claim-storage.json").write_text('{"at": "2026-11-01T00:00:00+09:00"}')
    now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc).timestamp()
    assert wp.backup_age_days("claim-storage", now=now) == 35
    assert wp.main(["backup_age_days", "--which", "../../etc/passwd"]) == 2
