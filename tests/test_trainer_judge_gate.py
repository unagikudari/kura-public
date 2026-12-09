"""trainer's judge gate: a refusal is an answer (503), not a failed start, and an allowed request is relayed."""
import asyncio

from tagger import trainer_judge_gate as g


async def _serve(gate):
    server = await asyncio.start_server(gate.handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _ask(port, request=b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(request)
    await w.drain()
    data = await asyncio.wait_for(r.read(), 5)
    w.close()
    return data


def test_training_window_refuses_every_request_without_starting_the_judge():
    starts = []

    async def run():
        gate = g.Gate(training=lambda: True, judge_active=lambda: False, start_judge=lambda: starts.append(1) or True)
        server, port = await _serve(gate)
        async with server:
            answers = [await _ask(port) for _ in range(30)]
        return answers

    answers = asyncio.run(run())
    assert all(a.startswith(b"HTTP/1.1 503") and b"training" in a for a in answers)
    assert starts == []


def test_free_gpu_starts_the_judge_once_and_relays(monkeypatch):
    starts = []

    async def run():
        async def upstream(r, w):
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await w.drain()
            w.close()

        up = await asyncio.start_server(upstream, "127.0.0.1", 0)
        monkeypatch.setattr(g, "UPSTREAM", ("127.0.0.1", up.sockets[0].getsockname()[1]))
        state = {"up": False}
        gate = g.Gate(training=lambda: False, judge_active=lambda: state["up"],
                      start_judge=lambda: starts.append(1) or state.update(up=True) or True)
        server, port = await _serve(gate)
        async with server, up:
            return [await _ask(port) for _ in range(3)]

    answers = asyncio.run(run())
    assert all(a.endswith(b"ok") for a in answers)
    assert starts == [1]


def test_judge_that_does_not_start_is_a_503():
    async def run():
        gate = g.Gate(training=lambda: False, judge_active=lambda: False, start_judge=lambda: False)
        server, port = await _serve(gate)
        async with server:
            return await _ask(port)

    assert asyncio.run(run()).startswith(b"HTTP/1.1 503")


def test_each_yield_flag_holds_the_judge_back(tmp_path, monkeypatch):
    """LoRA training, a Kura measurement and a dev ComfyUI test window (comfy-dev-yield, kuralead 2026-12-02) each keep
    the judge from starting; with none of them the GPU is free."""
    flags = {n: tmp_path / n for n in ("TRAINING_FLAG", "LEARNING_FLAG", "DEV_FLAG")}
    for n, f in flags.items():
        monkeypatch.setattr(g, n, str(f))
    monkeypatch.setattr(g, "TRAINING_PID", str(tmp_path / "no-pid-file"))
    assert g.training() is False
    for f in flags.values():
        f.touch()
        assert g.training() is True
        f.unlink()


def test_a_health_probe_never_starts_the_judge():
    """2026-12-03: primary's vlmproxy probes /health every 30 s; each probe used to start the judge (a 21 GB load) and keep
    the tagger yielded while it failed. A probe is answered from the judge's state."""
    starts = []

    async def run(up):
        gate = g.Gate(training=lambda: False, judge_active=lambda: up, start_judge=lambda: starts.append(1) or True)
        server, port = await _serve(gate)
        async with server:
            return [await _ask(port, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n") for _ in range(5)]

    assert all(a.startswith(b"HTTP/1.1 503") for a in asyncio.run(run(False)))
    assert all(a.startswith(b"HTTP/1.1 200") for a in asyncio.run(run(True)))
    assert starts == []


def test_failed_starts_back_off_10_20_40_minutes_and_a_success_resets():
    now = [0.0]
    results = iter([False, False, False, False, True])
    starts = []

    def start():
        starts.append(now[0])
        return next(results)

    async def run():
        gate = g.Gate(training=lambda: False, judge_active=lambda: False, start_judge=start, clock=lambda: now[0])
        out = []
        for t in (0, 60, 600, 1200, 1800, 3000, 4200, 5400, 7800):
            now[0] = t
            out.append(await gate.ready())
        return gate, out

    gate, out = asyncio.run(run())
    # tries at 0 (fail, wait 600), 600 (fail, wait 1200 -> 1800), 1800 (fail, wait 2400 -> 4200), 4200 (fail, 2400 -> 6600), 7800 (ok)
    assert starts == [0, 600, 1800, 4200, 7800]
    assert out[-1] is None and gate.failures == 0


def test_a_training_pid_file_counts_only_while_its_process_lives(tmp_path, monkeypatch):
    import os
    for n in ("TRAINING_FLAG", "LEARNING_FLAG", "DEV_FLAG"):
        monkeypatch.setattr(g, n, str(tmp_path / n))
    pid = tmp_path / "lora-training.pid"
    monkeypatch.setattr(g, "TRAINING_PID", str(pid))
    pid.write_text(str(os.getpid()))
    assert g.training() is True
    pid.write_text("999999999")
    assert g.training() is False


def test_health_probes_do_not_keep_an_idle_judge_loaded():
    """kuralead 2026-12-04: the judge sat loaded and idle for hours because each /health probe reset the idle clock,
    and the tagger waited on its flag the whole time. Only a request that reaches the judge counts as use."""
    async def run():
        gate = g.Gate(training=lambda: True, judge_active=lambda: True, start_judge=lambda: True)
        gate.last = 0.0
        server, port = await _serve(gate)
        async with server:
            await _ask(port, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
            after_probe = gate.last
            await _ask(port)                      # work (refused here: training) still counts as use
            return after_probe, gate.last

    after_probe, after_work = asyncio.run(run())
    assert after_probe == 0.0 and after_work > 0.0
