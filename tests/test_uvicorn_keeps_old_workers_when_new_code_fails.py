"""With the real uvicorn the API runs (its own multiprocess supervisor): when the code a SIGHUP brings in dies at import,
the old workers keep answering (the lead 12-06, after the 00:15 outage). kura_api_reload.py relies on this; it is
measured here, not assumed. Runs a throwaway app on a loopback port for a few seconds."""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

uvicorn = pytest.importorskip("uvicorn")

APP_OK = "async def app(scope, receive, send):\n" \
         "    if scope['type'] != 'http': return\n" \
         "    await send({'type': 'http.response.start', 'status': 200, 'headers': []})\n" \
         "    await send({'type': 'http.response.body', 'body': b'ok'})\n"


def _port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def _get(port, timeout=5):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=timeout) as r:
            return r.status
    except Exception:
        return None


def _probe(port):
    """One answer, retried once: under a parallel suite a single slow probe is the machine, not the API (#335)."""
    return _get(port) or _get(port)


def _start(tmp_path):
    """The throwaway API on a free loopback port. A port picked and closed can be taken by another test before uvicorn
    binds it (#335): then uvicorn exits, and it starts again on another port."""
    for _ in range(3):
        port = _port()
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app_mod:app", "--host", "127.0.0.1",
                                 "--port", str(port), "--workers", "2", "--timeout-worker-healthcheck", "5"],
                                cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 30
        while proc.poll() is None and _get(port) != 200:
            assert time.monotonic() < deadline, "the throwaway API did not start"
            time.sleep(0.2)
        if proc.poll() is None:
            return proc, port
    pytest.fail("the throwaway API could not bind a port three times")


def test_old_workers_answer_while_the_new_code_dies_at_import(tmp_path):
    (tmp_path / "app_mod.py").write_text(APP_OK)
    proc, port = _start(tmp_path)
    try:
        (tmp_path / "app_mod.py").write_text("import nothing_called_this  # the new code dies at import\n" + APP_OK)
        os.kill(proc.pid, signal.SIGHUP)
        answers = []
        end = time.monotonic() + 15            # past uvicorn's healthcheck for the new worker
        while time.monotonic() < end:
            answers.append(_probe(port))
            time.sleep(0.25)
        # an outage is answers missing in a row; one slow answer on a loaded machine (the merge gate runs the suite in
        # parallel) is not the API stopping (#404). Any answer that is not 200 or a miss still fails.
        assert answers and all(a in (200, None) for a in answers), f"the API answered errors: {answers}"
        assert not any(a is None and b is None for a, b in zip(answers, answers[1:])), (
            f"the API stopped answering: {answers.count(None)} misses, some in a row")
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
