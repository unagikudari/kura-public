#!/usr/bin/env python3
"""trainer's on-demand vision judge: the front door on :8094 (trainer-vision-judge.socket hands it the socket).

kura-cc-tagger 2026-12-01 (kuralead). Before this, a connection started systemd-socket-proxyd, which Required the
judge; while a LoRA training window held the GPU the judge's start was refused, nobody accepted the connection, the
socket kept re-triggering and systemd shut it down for good (trigger-limit-hit, 12-01 08:41) — the judge then took
no requests until someone restarted the socket. Now this gate accepts every connection itself:

- a LoRA training window holds the GPU (the training flag or train-window.sh), a Kura measurement job (learning-yield)
  or a dev ComfyUI test window (comfy-dev-yield): answer 503 at once, Retry-After;
- otherwise start the judge if it is not running (its ExecStartPre makes the Kura tagger leave the GPU, the start
  waits until llama-server answers /health) and relay bytes both ways to 127.0.0.1:8095;
- no connection for 20 min: exit; the unit's ExecStopPost stops the judge (and with it the tagger's yield flag).

Refusals never fail a unit, so the socket's trigger and start limits are not counted against them.

2026-12-03 (kuralead, after the judge failed to load every ~7 min and kept the tagger yielded with the GPU idle):
- a health probe (`GET /health`, primary's vlmproxy asks every 30 s) is answered from the judge's state and never starts
  it — the probes were what started the judge again and again;
- after a failed start the gate waits 10, then 20, then 40 min before trying again (a success resets it);
- a LoRA training is read from its flag (or a pid file whose process is alive), never `pgrep -f`, which matched itself.
"""
import asyncio
import os
import socket
import subprocess
import time

UPSTREAM = (os.environ.get("JUDGE_GATE_UPSTREAM_HOST", "127.0.0.1"), int(os.environ.get("JUDGE_GATE_UPSTREAM_PORT", "8095")))
IDLE_S = float(os.environ.get("JUDGE_GATE_IDLE_S", 20 * 60))
TRAINING_FLAG = os.environ.get("JUDGE_GATE_TRAINING_FLAG",
                               os.path.expanduser("~/.local/state/kura-tagger/lora-training-yield"))
TRAINING_PID = os.environ.get("JUDGE_GATE_TRAINING_PID", os.path.expanduser("~/.local/state/kura-tagger/lora-training.pid"))
BACKOFF_S = (600, 1200, 2400)
# a Kura measurement job on this GPU comes before the judge too (kuralead 2026-12-01: LoRA > measurement > judge)
LEARNING_FLAG = os.environ.get("JUDGE_GATE_LEARNING_FLAG",
                               os.path.expanduser("~/.local/state/kura-tagger/learning-yield"))
# a dev ComfyUI test window comes before the judge too (kuralead 2026-12-02): tagger/comfy_dev_yield.sh raises it only
# while the owner is idle and nothing above holds the GPU, and logs when it was raised and lowered
DEV_FLAG = os.environ.get("JUDGE_GATE_DEV_FLAG", os.path.expanduser("~/.local/state/kura-tagger/comfy-dev-yield"))
JUDGE = "trainer-vision-judge.service"


def pid_alive(path):
    try:
        pid = int(open(path).read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def training():
    if os.path.exists(TRAINING_FLAG) or os.path.exists(LEARNING_FLAG) or os.path.exists(DEV_FLAG):
        return True
    return pid_alive(TRAINING_PID)


def judge_active():
    return subprocess.run(["systemctl", "--user", "is-active", "-q", JUDGE]).returncode == 0


def start_judge():
    subprocess.run(["systemctl", "--user", "reset-failed", JUDGE], capture_output=True)
    return subprocess.run(["systemctl", "--user", "start", JUDGE]).returncode == 0


def refusal(why, retry_after=600):
    body = f"trainer-vision-judge: {why}; ask again later\n".encode()
    return (b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain\r\nRetry-After: %d\r\n"
            b"Connection: close\r\nContent-Length: %d\r\n\r\n%s" % (int(retry_after), len(body), body))


def status(state, **kw):
    """kura-status/1 for the judge (kuralead 2026-12-04): ~/.local/state/kura/status/trainer-vision-judge.json."""
    try:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from tagger import status_file
        status_file.write(state, unit_name="trainer-vision-judge", app="kura-judge", **kw)
    except Exception:
        pass


def health_answer(up):
    body = (b'{"status":"ok"}' if up else b'{"status":"not running (started by a request, not by a probe)"}')
    head = b"HTTP/1.1 200 OK" if up else b"HTTP/1.1 503 Service Unavailable"
    return head + b"\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)


class Gate:
    def __init__(self, *, training=training, judge_active=judge_active, start_judge=start_judge, clock=time.monotonic):
        self.training, self.judge_active, self.start_judge, self.clock = training, judge_active, start_judge, clock
        self.failures = 0
        self.retry_at = 0.0
        self.lock = asyncio.Lock()
        self.open = 0
        self.last = time.monotonic()

    async def ready(self):
        """None when the judge can take the request, else why not."""
        if await asyncio.to_thread(self.training):
            return "a LoRA training or a Kura learning job holds the GPU"
        if await asyncio.to_thread(self.judge_active):
            return None
        async with self.lock:
            if await asyncio.to_thread(self.judge_active):
                return None
            if await asyncio.to_thread(self.training):
                return "a LoRA training or a Kura learning job holds the GPU"
            if self.clock() < self.retry_at:
                return "the judge failed to start; waiting before the next try"
            if await asyncio.to_thread(self.start_judge):
                self.failures, self.retry_at = 0, 0.0
                status("working")
                return None
            self.retry_at = self.clock() + BACKOFF_S[min(self.failures, len(BACKOFF_S) - 1)]
            self.failures += 1
            status("error", detail=f"the judge did not start ({self.failures} in a row); next try in "
                                   f"{int(self.retry_at - self.clock())} s")
            return "the judge did not start"

    async def handle(self, reader, writer):
        self.open += 1
        work = False
        try:
            try:  # the request line tells a health probe from work
                first = await asyncio.wait_for(reader.read(65536), 5)
            except (asyncio.TimeoutError, ConnectionError):
                first = b""
            if first.startswith(b"GET /health"):
                writer.write(health_answer(await asyncio.to_thread(self.judge_active)))
                await writer.drain()
                return
            # Only work keeps the judge loaded: primary's VLM proxy probes /health every few seconds, and counting those
            # held the idle judge (12.7 GB) for hours while the tagger waited on its flag (kuralead 2026-12-04).
            work = True
            why = await self.ready()
            if why:
                writer.write(refusal(why, max(60, self.retry_at - self.clock()) if self.retry_at else 600))
                await writer.drain()
                return
            up_r, up_w = await asyncio.open_connection(*UPSTREAM)
            if first:
                up_w.write(first)
                await up_w.drain()
            await asyncio.gather(relay(reader, up_w, half_close=True), relay(up_r, writer, half_close=False),
                                 return_exceptions=True)
            up_w.close()
        except Exception:
            pass
        finally:
            writer.close()
            self.open -= 1
            if work:
                self.last = time.monotonic()

    async def idle(self, every=30.0):
        while self.open or time.monotonic() - self.last < IDLE_S:
            if await asyncio.to_thread(self.training):
                status("waiting", wait_reason="learning_job", detail="a LoRA training, a Kura measurement or a dev window holds the GPU")
            elif await asyncio.to_thread(self.judge_active):
                status("working" if self.open else "idle", detail=None if self.open else "loaded, no request now")
            else:
                status("idle", detail="not loaded; started by a request")
            await asyncio.sleep(every)
        status("idle", detail="the gate exits after 20 min without a request; the judge stops")


async def relay(reader, writer, *, half_close):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        if half_close and writer.can_write_eof():
            try:
                writer.write_eof()
            except OSError:
                pass
        elif not half_close:
            writer.close()


def listening_socket():
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and int(os.environ.get("LISTEN_FDS", "0")) >= 1:
        return socket.socket(fileno=3)
    return socket.create_server(("0.0.0.0", 8094))


async def main():
    gate = Gate()
    server = await asyncio.start_server(gate.handle, sock=listening_socket())
    async with server:
        await gate.idle()


if __name__ == "__main__":
    asyncio.run(main())
