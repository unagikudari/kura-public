"""kuralead/kawalead 2026-11-30: primary writes its GPU state every 30 s; Review's agent-vlm wakes only after ComfyUI has
been idle 5 minutes and yields when comfy_busy is set. gpu_busy_percent is not used."""
import datetime
import importlib.util
import io
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("gpu_state", Path(__file__).resolve().parent.parent / "scripts/gpu_state.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

T0 = datetime.datetime(2026, 11, 30, 19, 0, tzinfo=datetime.timezone.utc)
FIXED = dict(kfd=[], mem=[], tagger=[], learn={}, render=[])


def test_idle_since_is_carried_until_comfy_is_busy():
    idle = {"up": True, "running": 0, "pending": 0}
    first = g.state(None, at=T0, comfy=idle, **FIXED)
    assert first["comfy_busy"] is False and first["comfy_idle_since"] == T0.isoformat(timespec="seconds")
    later = g.state(first, at=T0 + datetime.timedelta(minutes=6), comfy=idle, **FIXED)
    assert later["comfy_idle_since"] == first["comfy_idle_since"]      # idle for 6 minutes, not "just now"
    busy = g.state(later, at=T0 + datetime.timedelta(minutes=7), comfy={"up": True, "running": 0, "pending": 1}, **FIXED)
    assert busy["comfy_busy"] is True and busy["comfy_idle_since"] is None
    again = g.state(busy, at=T0 + datetime.timedelta(minutes=8), comfy=idle, **FIXED)
    assert again["comfy_idle_since"] == (T0 + datetime.timedelta(minutes=8)).isoformat(timespec="seconds")
    assert "gpu_busy_percent" not in json.dumps(again)


def test_comfy_queue_counts_and_down_is_idle():
    doc = {"queue_running": [[1]], "queue_pending": [[2], [3]]}
    assert g.comfy_queue("http://x", opener=lambda *a, **k: io.BytesIO(json.dumps(doc).encode())) == \
        {"up": True, "running": 1, "pending": 2}

    def refused(*a, **k):
        raise OSError("refused")
    assert g.comfy_queue("http://x", opener=refused) == {"up": False, "running": 0, "pending": 0}


def test_memory_and_kfd_come_from_sysfs_and_proc(tmp_path):
    dev = tmp_path / "drm/card0/device"
    dev.mkdir(parents=True)
    for k, v in {"vram_used": 5, "vram_total": 64, "gtt_used": 1, "gtt_total": 61}.items():
        (dev / f"mem_info_{k}").write_text(f"{v}\n")
    (tmp_path / "drm/card0-DP-1").mkdir()
    assert g.memory(tmp_path / "drm") == [{"card": "card0", "vram_used": 5, "vram_total": 64, "gtt_used": 1, "gtt_total": 61}]
    (tmp_path / "kfd/42").mkdir(parents=True)
    (tmp_path / "kfd/43").mkdir()                      # exited before its /proc entry was read
    (tmp_path / "proc/42").mkdir(parents=True)
    (tmp_path / "proc/42/comm").write_text("python\n")
    (tmp_path / "proc/42/cgroup").write_text("0::/user.slice/user@1000.service/app.slice/kura-tagger@wd14.service\n")
    assert g.kfd_processes(tmp_path / "kfd", tmp_path / "proc") == \
        [{"pid": 42, "command": "python", "unit": "kura-tagger@wd14.service"}]


def test_the_file_is_replaced_atomically(tmp_path):
    path = tmp_path / "primary.json"
    g.write(path, {"a": 1})
    g.write(path, {"a": 2})
    assert json.loads(path.read_text()) == {"a": 2} and [p.name for p in tmp_path.iterdir()] == ["primary.json"]


class Run:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def fake_logs(kernel="", vlm="", tagger="", comfy="", listing="comfyui-wan\tcomfyui-gfx1151:local\nother\tnginx\n",
              fail=()):
    calls = []

    def run(argv, **k):
        calls.append(argv)
        key = ("kernel" if argv[:2] == ["journalctl", "-k"] else "agent-vlm" if "agent-vlm.service" in argv
               else "tagger" if "kura-tagger@wd14.service" in argv else "listing" if argv[:2] == ["docker", "ps"]
               else "comfy")
        if key in fail:
            return Run("", 1, f"{key} unreadable")
        return Run({"kernel": kernel, "agent-vlm": vlm, "tagger": tagger, "comfy": comfy, "listing": listing}[key])
    return run, calls


def test_gpu_errors_are_counted_by_source():
    run, calls = fake_logs(
        kernel="2026-11-30T20:00:01 primary kernel: usb 1-1: error\n"
               "2026-11-30T20:01:02 primary kernel: amdgpu 0000:c5:00.0: amdgpu: ring gfx_0.0.0 timeout\n",
        vlm="20:02 llama-server: terminate called after throwing an instance of 'vk::DeviceLostError'\n"
            "20:02 llama-server: what():  vk::Device::waitForFences: ErrorDeviceLost\n20:02 srv ok\n",
        tagger="20:03 python: HSA_STATUS_ERROR_EXCEPTION: An HSAIL operation resulted in a hardware exception\n",
        comfy="!!! Exception during processing !!! VK_ERROR_DEVICE_LOST\nprompt executed\n")
    got = g.amdgpu_errors(run)
    assert {k: v["count"] for k, v in got["sources"].items()} == {"kernel": 1, "agent-vlm": 2, "tagger": 1, "comfy": 1}
    assert got["count"] == 5 and got["sources"]["comfy"]["last"].startswith("comfyui-wan: ")
    assert ["docker", "logs", "--since", "1h", "other"] not in calls                  # not a ComfyUI-image container
    assert any(c[:4] == ["journalctl", "-k", "-p", "err"] for c in calls)
    quiet, _ = fake_logs(vlm="srv  llama_server: more info: https://github.com/ggml-org/llama.cpp/pull/25655\n")
    assert g.amdgpu_errors(quiet)["count"] == 0
    broken, _ = fake_logs(fail=("listing",))
    got = g.amdgpu_errors(broken)
    assert got["count"] is None and got["sources"]["comfy"]["count"] is None and "comfy" in got["error"]


def test_an_error_pauses_agent_vlm_once_and_never_unpauses(tmp_path):
    flag = tmp_path / "agent-vlm.paused"
    stops, tells = [], []
    kw = dict(flag=flag, unit="agent-vlm.service", at=T0, stop=lambda u: stops.append(u) or True,
              tell=lambda text: tells.append(text) or {"kuralead": True})
    assert g.guard({"count": 0}, **kw) == {"paused": False, "action": None} and not flag.exists()
    act = g.guard({"count": 2, "last": "amdgpu: page fault",
                   "sources": {"kernel": {"count": 1}, "agent-vlm": {"count": 1}, "comfy": {"count": 0}}}, **kw)
    assert "kernel 1, agent-vlm 1" in act["action"]["why"]
    assert act["paused"] and flag.exists() and stops == ["agent-vlm.service"] and len(tells) == 1
    assert "page fault" in tells[0] and "page fault" in flag.read_text()
    assert g.guard({"count": 3, "last": "x"}, **kw) == {"paused": True, "action": None}   # already paused: silent
    assert len(stops) == 1 and len(tells) == 1
    assert g.guard({"count": 0}, **kw)["paused"] and flag.exists()                        # errors gone: still paused


def test_an_unreadable_journal_also_pauses(tmp_path):
    act = g.guard({"count": None, "error": "no access"}, flag=tmp_path / "f", at=T0,
                  stop=lambda u: True, tell=lambda t: {})
    assert act["paused"] and "unreadable" in act["action"]["why"]


def test_the_health_panel_shows_errors_and_the_pause(tmp_path):
    from api.services import lifecycle_health as h
    now = T0.timestamp() + 30
    assert h.gpu_state(tmp_path, host="primary", now=lambda: now) == {"state": "unmeasured"}
    doc = g.state(None, at=T0, comfy={"up": False, "running": 0, "pending": 0}, errors={"count": 0, "last": None}, **FIXED)
    doc["agent_vlm"] = {"paused": False}
    g.write(tmp_path / "primary.json", doc)
    got = h.gpu_state(tmp_path, host="primary", now=lambda: now)
    assert got["state"] == "ok" and "エラー 0 件" in h.render_gpu_state(got, str)
    doc.update(amdgpu_errors={"count": 1, "last": "agent-vlm: ErrorDeviceLost",
                              "sources": {"kernel": {"count": 0}, "agent-vlm": {"count": 1}}}, agent_vlm={"paused": True})
    g.write(tmp_path / "primary.json", doc)
    got = h.gpu_state(tmp_path, host="primary", now=lambda: now)
    assert got["state"] == "errors" and got["paused"]
    html = h.render_gpu_state(got, str)
    assert "perf-warn" in html and "ErrorDeviceLost" in html and "停止中" in html and "agent-vlm 1" in html
    assert h.gpu_state(tmp_path, host="primary", now=lambda: now + 600)["state"] == "stale"


def test_a_declared_known_incident_is_not_counted_until_it_expires(tmp_path):
    """kuralead 2026-12-05: the 02:50 LoRA-trial reset is known; a new error outside the window still pauses."""
    import datetime as dt
    tz = dt.timezone(dt.timedelta(hours=9))
    known = tmp_path / "known.json"
    known.write_text(json.dumps([{"from": "2026-12-05T02:49:00+09:00", "until": "2026-12-05T02:51:00+09:00",
                                  "expires": "2026-12-05T03:50:00+09:00", "reason": "LoRA trial reset", "by": "kuralead"},
                                 {"from": "2026-12-05T00:00:00+09:00", "until": "2026-12-05T23:00:00+09:00",
                                  "expires": "2026-12-06T00:00:00+09:00", "reason": "", "by": "nobody"}]))
    in_force = g.known_windows(known, at=dt.datetime(2026, 12, 5, 3, 0, tzinfo=tz))
    assert len(in_force) == 1                                         # the entry without a reason is ignored
    assert g.known_windows(known, at=dt.datetime(2026, 12, 5, 3, 50, tzinfo=tz)) == []   # expired
    run, _ = fake_logs(kernel="2026-12-05T02:50:04+09:00 primary kernel: amdgpu 0000:c5:00.0: GPU reset begin\n"
                              "2026-12-05T03:10:00+09:00 primary kernel: amdgpu 0000:c5:00.0: ring gfx timeout\n")
    got = g.amdgpu_errors(run, known=in_force)
    assert got["sources"]["kernel"] == {"count": 1, "known": 1, "last": "2026-12-05T03:10:00+09:00 primary kernel: amdgpu 0000:c5:00.0: ring gfx timeout"}
    assert g.amdgpu_errors(run, known=[])["sources"]["kernel"]["count"] == 2
    assert g.known_windows(tmp_path / "missing.json") == []
