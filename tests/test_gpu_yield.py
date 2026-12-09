"""The tagger gives the GPU to the owner's ComfyUI generations (tagger/gpu_yield.py)."""
import io
import json

from tagger import gpu_yield as gy


def opener_for(payload=None, error=None):
    def opener(url, timeout):
        assert url == "http://127.0.0.1:8188/queue" and timeout == 3.0
        if error:
            raise error
        return io.BytesIO(json.dumps(payload).encode())
    return opener


def test_a_running_or_pending_prompt_is_busy():
    url = "http://127.0.0.1:8188/"
    assert gy.comfyui_busy(url, opener=opener_for({"queue_running": [[1]], "queue_pending": []}))
    assert gy.comfyui_busy(url, opener=opener_for({"queue_running": [], "queue_pending": [[2]]}))
    assert not gy.comfyui_busy(url, opener=opener_for({"queue_running": [], "queue_pending": []}))


def test_comfyui_down_or_malformed_is_idle():
    url = "http://127.0.0.1:8188"
    assert not gy.comfyui_busy(url, opener=opener_for(error=OSError("refused")))
    assert not gy.comfyui_busy(url, opener=opener_for(["not", "a", "queue"]))


def test_only_a_node_that_names_comfyui_yields():
    assert not gy.should_yield({}, busy=lambda url: True)
    assert gy.should_yield({gy.ENV_URL: "http://127.0.0.1:8188"}, busy=lambda url: True)
    assert not gy.should_yield({gy.ENV_URL: "http://127.0.0.1:8188"}, busy=lambda url: False)


def test_start_waits_for_a_quiet_period_and_a_new_prompt_restarts_it():
    states = iter([True, False, False, True, False, False, False, False])
    now = [0.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    gy.wait_until_idle("u", 20, busy=lambda url: next(states), sleep=sleep,
                       clock=lambda: now[0], poll_s=10, log=lambda *a, **k: None)
    # busy, idle 0, idle 10, busy (reset), idle 0, 10, 20 -> return
    assert len(sleeps) == 6


def test_a_node_without_comfyui_starts_at_once():
    gy.wait_from_environment({}, busy=lambda url: (_ for _ in ()).throw(AssertionError("asked")))


def test_the_worker_checks_before_each_image_and_before_loading():
    from pathlib import Path
    src = (Path(gy.__file__).resolve().parent / "nodec_autotag_worker.py").read_text()
    # each check, and again after a short thermal peak is ridden out with the models loaded (1.444.0)
    assert src.count("gpu_yield.yield_reason()") == 4
    assert src.count('why == "thermal" and gpu_yield.ride_out_thermal()') == 2
    assert src.index("gpu_yield.wait_from_environment()") < src.index("    _resolve_device()\n    # content head")


def test_a_raised_flag_yields_until_it_goes_stale(tmp_path):
    flag = tmp_path / "flag"
    env = {gy.ENV_FLAG: str(flag)}
    assert not gy.should_yield(env)
    flag.write_text("plan")
    assert gy.should_yield(env)
    import os
    os.utime(flag, (0, 0))  # raised long ago and never refreshed: a lost flag
    assert not gy.should_yield(env)


def test_start_waits_on_the_flag_without_loading_and_acknowledges_it(tmp_path):
    flag = tmp_path / "flag"
    flag.write_text("plan")
    seen = []

    def sleep(s):
        seen.append((tmp_path / "flag.yielded").exists())
        if len(seen) == 2:
            flag.unlink()  # the dispatcher collected the trial
    gy.wait_from_environment({gy.ENV_FLAG: str(flag)}, sleep=sleep, log=lambda *a, **k: None)
    assert seen == [True, True] and not (tmp_path / "flag.yielded").exists()


def test_waiting_on_one_flag_acknowledges_another_raised_meanwhile(tmp_path):
    # trainer 2026-12-02 03:39: waiting on the judge's flag, the worker never acknowledged the measurement's
    # flag, and the measurement waited its whole 10 minutes before it launched.
    judge, learning = tmp_path / "judge-yield", tmp_path / "learning-yield"
    judge.write_text("")
    seen = []

    def sleep(s):
        seen.append((judge.with_name("judge-yield.yielded").exists(),
                     learning.with_name("learning-yield.yielded").exists()))
        if len(seen) == 1:
            learning.write_text("1")   # the measurement raises its flag while the judge holds the worker
        elif len(seen) == 3:
            judge.unlink()
        elif len(seen) == 5:
            learning.unlink()
    gy.wait_from_environment({gy.ENV_FLAG: str(judge), gy.ENV_LEARNING_FLAG: str(learning)},
                             sleep=sleep, log=lambda *a, **k: None)
    assert seen[0] == (True, False) and seen[1] == (True, True)   # acknowledged on the next poll
    assert seen[3][1] is True                                      # still held for the measurement
    assert not list(tmp_path.glob("*.yielded"))


def test_a_short_thermal_peak_is_ridden_out_with_the_models_loaded(tmp_path):
    """kuralead 2026-12-04: a thermal flag that clears within 2 minutes means waiting, not exiting."""
    import os
    flag = tmp_path / "thermal"
    flag.touch()
    env = {"KURA_TAGGER_YIELD_THERMAL_FLAG": str(flag)}
    clock = [os.path.getmtime(flag)]
    slept = []

    def sleep(s):
        slept.append(s)
        clock[0] += s
        if len(slept) == 3:
            flag.unlink()
    assert gy.ride_out_thermal(env, sleep=sleep, now=lambda: clock[0]) is True
    assert len(slept) == 3


def test_heat_that_persists_past_two_minutes_still_exits(tmp_path):
    import os
    flag = tmp_path / "thermal"
    flag.touch()
    env = {"KURA_TAGGER_YIELD_THERMAL_FLAG": str(flag)}
    clock = [os.path.getmtime(flag)]

    def sleep(s):
        clock[0] += s
        os.utime(flag, (clock[0], clock[0]))  # the guard keeps refreshing it
    assert gy.ride_out_thermal(env, max_s=120, sleep=sleep, now=lambda: clock[0]) is False
    assert clock[0] - os.path.getmtime(flag) < 6
