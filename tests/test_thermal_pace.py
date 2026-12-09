"""owner 2026-12-04: keep working below the limit — slower when hot, paused only at 90 C."""
import json

from tagger import thermal_pace as tp


def test_the_pace_follows_the_temperature():
    s = tp.next_state({}, 70, 0)
    assert s["interval_s"] == 0 and not s["paused"]
    s = tp.next_state(s, 82, 10)
    assert s["interval_s"] == 1.0                                # above target: at least 1 s
    s = tp.next_state(s, 82, 20)
    assert s["interval_s"] == 1.5                                # keeps growing ×1.5
    s = tp.next_state(s, 79, 30)
    assert s["interval_s"] == 1.5                                # 78..80: hold
    for t in range(40, 200, 10):
        s = tp.next_state(s, 77, t)
    assert s["interval_s"] == 0                                  # below 78: back to nothing (nodeb sat at 75.0)
    s = tp.next_state(s, 86, 300)
    assert s["interval_s"] < tp.MAX_INTERVAL_S                   # 85 not yet sustained
    s = tp.next_state(s, 86, 370)
    assert s["interval_s"] == tp.MAX_INTERVAL_S and not s["paused"]   # 85 for a minute: slowest pace
    s = tp.next_state(s, 91, 380)
    assert s["paused"]
    s = tp.next_state(s, 84, 390)
    assert not s["paused"]
    assert tp.next_state(s, None, 400)["interval_s"] == s["interval_s"]   # no sensor: keep the pace


def test_parallelism_shrinks_with_the_pace():
    assert tp.parallel(4, {"interval_s": 0}) == 4
    assert tp.parallel(4, {"interval_s": 15}) == 2
    assert tp.parallel(4, {"interval_s": 30}) == 1 and tp.parallel(4, {"paused": True}) == 1


def test_step_is_shared_and_throttled(tmp_path, monkeypatch):
    monkeypatch.setenv("KURA_THERMAL_PACE_STATE", str(tmp_path / "pace.json"))
    reads = []

    def read():
        reads.append(1)
        return 83.0, {"k10temp:Tctl": 83.0}
    assert tp.step(now=100, read=read)["interval_s"] == 1.0
    assert tp.step(now=105, read=read)["interval_s"] == 1.0 and len(reads) == 1   # within ADJUST_EVERY_S
    assert tp.step(now=111, read=read)["interval_s"] == 1.5
    assert json.loads((tmp_path / "pace.json").read_text())["sensors"] == {"k10temp:Tctl": 83.0}


def test_pace_waits_while_paused_then_the_interval(tmp_path, monkeypatch):
    monkeypatch.setenv("KURA_THERMAL_PACE_STATE", str(tmp_path / "pace.json"))
    temps = iter([92.0, 84.0])
    clock = [0.0]

    def read():
        return next(temps), {}
    monkeypatch.setattr(tp, "temperature", read)
    slept, seen = [], []

    def sleep(s):
        slept.append(s)
        clock[0] += 20
    tp.pace(sleep=sleep, on_wait=seen.append, now=lambda: clock[0])
    assert slept[0] == 15 and seen[0]["paused"] and len(slept) == 2


def test_the_temperature_is_the_hottest_sensor():
    t, sensors = tp.temperature(read_hwmon=lambda: {"k10temp:Tctl": 70.0, "amdgpu:edge": 81.5},
                                read_nvidia=lambda: {})
    assert t == 81.5 and len(sensors) == 2
    assert tp.temperature(read_hwmon=lambda: {}, read_nvidia=lambda: {})[0] is None


def test_each_node_has_its_own_lines(tmp_path):
    """kuralead/kawalead 2026-12-04: a node declared hotter-tolerant (limit 95 C) slows at 85 and is slowest at 90; a node
    without its own lines keeps the defaults 80/85/90. Its own declaration (#380): the real one is the ops repository's,
    rewritten by every checkout-pull tick."""
    decl = tmp_path / "nodes.json"
    decl.write_text(json.dumps({"nodes": {"tolerant": {"thermal_pace": {"target_c": 85, "resume_c": 83,
                                                                          "min_speed_c": 90, "pause_c": 93}},
                                          "plain": {}}}))
    assert tp.thresholds("plain", decl) == {"target_c": 80.0, "resume_c": 78.0, "min_speed_c": 85.0, "pause_c": 90.0}
    hot = tp.thresholds("tolerant", decl)
    assert (hot["target_c"], hot["min_speed_c"]) == (85.0, 90.0) and hot["pause_c"] < 95
    assert tp.next_state({}, 84, 0, hot)["interval_s"] == 0        # 84 C is fine on the tolerant node
    assert tp.next_state({}, 84, 0)["interval_s"] == 1.0             # and slows a node on the defaults
    assert tp.thresholds("no-such-host", decl) == tp.thresholds("plain", decl)
    assert tp.thresholds("plain", tmp_path / "missing.json") == tp.thresholds("plain", decl)   # no file: defaults


def test_heat_that_is_not_kuras_releases_the_slowest_pace_but_never_the_pause():
    """kuralead 2026-12-04: 5 minutes at the slowest pace without a 1 C drop means the heat is someone else's."""
    s = {"interval_s": tp.MAX_INTERVAL_S}
    s = tp.next_state(s, 79, 0)                       # slowest pace, 79 C (held band): the window starts
    assert s["slowest_since"] == 0 and not s["foreign"]
    s = tp.next_state(s, 78.5, 200)
    assert s["interval_s"] == tp.MAX_INTERVAL_S and not s["foreign"]
    s = tp.next_state(s, 78.5, 310)                   # 5 min, only 0.5 C down: foreign
    assert s["foreign"] and s["interval_s"] == tp.FOREIGN_INTERVAL_S and "not Kura's" in tp.describe(s)
    s = tp.next_state(s, 86, 320)
    s = tp.next_state(s, 86, 400)                     # 85+ for a minute would be the slowest pace — capped while foreign
    assert s["interval_s"] <= tp.FOREIGN_INTERVAL_S and not s["paused"]
    assert tp.next_state(s, 91, 410)["paused"]        # the pause line always holds
    later = tp.next_state(s, 86, 310 + tp.FOREIGN_HOLD_S + 10)
    assert not later["foreign"]


def test_a_real_cooldown_is_not_foreign():
    s = {"interval_s": tp.MAX_INTERVAL_S}
    s = tp.next_state(s, 79.5, 0)
    s = tp.next_state(s, 78.2, 310)                   # fell 1.3 C: slowing Kura works, keep going
    assert not s["foreign"]


def test_a_pace_that_swings_below_the_slowest_still_finds_foreign_heat():
    """nodec 2026-12-04: another workload's spikes kept the pace between 5 and 30 s at ~75 C; it never sat at the
    slowest pace, so the first rule never started its window."""
    s = {"interval_s": 18.0}
    t = 0
    for celsius in [81, 76, 81, 76, 81, 76] * 6:           # swings, never 85 for a minute, never below 75
        t += 10
        s = tp.next_state(s, celsius, t)
        if s.get("foreign"):
            break
    assert s["foreign"] and s["interval_s"] <= tp.FOREIGN_INTERVAL_S
