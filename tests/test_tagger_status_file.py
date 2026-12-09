"""kura-status/1 for the tagger worker (kuralead 2026-12-03): Review's Console reads it; a yielded node is not silent."""
import json

from tagger import gpu_yield, status_file


def _reset(monkeypatch, tmp_path):
    monkeypatch.setenv("KURA_STATUS_DIR", str(tmp_path))
    monkeypatch.setenv("TAGGER_PROFILE", "wd14")
    status_file._last.update(at=0.0, key=None, since=None)


def test_written_every_30_s_or_at_once_on_a_change(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    t = [1000.0]
    assert status_file.write("working", done=5, now=lambda: t[0]) is True
    doc = json.loads((tmp_path / "kura-tagger@wd14.json").read_text())
    assert doc["schema"] == "kura-status/1" and doc["unit"] == "kura-tagger@wd14" and doc["state"] == "working" and doc["done"] == 5
    t[0] += 10
    assert status_file.write("working", done=6, now=lambda: t[0]) is False          # same state within 30 s
    assert status_file.write("waiting", wait_reason="judge", now=lambda: t[0]) is True  # changed: at once
    t[0] += 31
    assert status_file.write("waiting", wait_reason="judge", now=lambda: t[0]) is True
    doc = json.loads((tmp_path / "kura-tagger@wd14.json").read_text())
    assert doc["state"] == "waiting" and doc["wait_reason"] == "judge" and doc["since"] < doc["updated_at"]


def test_a_status_failure_never_reaches_the_worker(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    (tmp_path / "kura-tagger@wd14.json").mkdir()           # cannot be replaced by a file
    assert status_file.write("working") is False


def test_the_flag_wait_reports_waiting_while_it_holds(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    flag = tmp_path / "judge-yield"
    flag.write_text("")
    polls = []

    def sleep(_):
        polls.append(1)
        if len(polls) == 2:
            flag.unlink()

    gpu_yield.wait_for_flag(str(flag), 3600, sleep=sleep, log=lambda *a, **k: None, label="trial")
    doc = json.loads((tmp_path / "kura-tagger@wd14.json").read_text())
    assert doc["state"] == "waiting" and doc["wait_reason"] == "yield_flag" and "trial flag raised" in doc["detail"]


def test_comfyui_busy_is_reported_by_its_code(tmp_path, monkeypatch):
    """kawalead 2026-12-04: wait_reason=comfyui_busy whenever the owner's ComfyUI holds the worker back."""
    _reset(monkeypatch, tmp_path)
    states = iter([True, False])
    t = [0.0]
    gpu_yield.wait_until_idle("http://x", 0, busy=lambda url: next(states), sleep=lambda s: None,
                              clock=lambda: t[0], log=lambda *a, **k: None)
    doc = json.loads((tmp_path / "kura-tagger@wd14.json").read_text())
    assert doc["wait_reason"] == "comfyui_busy"
    assert set(gpu_yield.WAIT_CODES) == set(gpu_yield.REASONS) and gpu_yield.WAIT_CODES["comfyui"] == "comfyui_busy"


def test_other_units_keep_their_own_file_and_state(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    status_file._by_unit.clear()
    assert status_file.write("working", unit_name="trainer-vision-judge", app="kura-judge", now=lambda: 1.0)
    assert status_file.write("waiting", wait_reason="comfyui_busy", now=lambda: 2.0)      # the worker's own state
    judge = json.loads((tmp_path / "trainer-vision-judge.json").read_text())
    assert judge["app"] == "kura-judge" and judge["unit"] == "trainer-vision-judge" and judge["state"] == "working"
    assert json.loads((tmp_path / "kura-tagger@wd14.json").read_text())["state"] == "waiting"


def test_the_full_worker_and_the_judge_gate_report_status():
    import inspect
    from pathlib import Path
    from tagger import trainer_judge_gate
    src = (Path(__file__).resolve().parents[1] / "tagger/loop.py").read_text()   # importing loop needs the ML stack
    for code in ('"loading_models"', '"yield_flag"', '"idle"', '"working"', '"content_unavailable"', '"error"'):
        assert code in src
    assert 'unit_name="trainer-vision-judge"' in inspect.getsource(trainer_judge_gate.status)
