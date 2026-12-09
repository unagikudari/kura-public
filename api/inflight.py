"""What a worker is busy with, when it matters (kuralead 2026-11-29).

Two questions had no answer in the log: which request kept an old worker "Waiting for background
tasks" for five minutes, and what held two workers' fifteen database connections at 19:14–19:17
(every request on them answered 500, QueuePool limit reached). This middleware keeps the
worker's in-flight requests (method, path, age; no query string, no body, no identity) and logs
them in exactly two cases:

* a request fails on a pool checkout timeout — the oldest requests then in flight (once per 30 s);
* a request has been in flight over LONG_S — one line when it crosses, from a watcher started
  by the lifespan, which keeps running while uvicorn waits on shutdown.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import re
import time

log = logging.getLogger("kura.inflight")
LONG_S = 60.0
_INFLIGHT: dict[int, tuple[str, str, float]] = {}
_BUSY_AT_START: dict[int, int] = {}       # how many other requests this worker had when each one began
_REPORTED: set[int] = set()
# The last requests this worker finished: (ended, method, path, seconds) — for naming what ran through a stall.
_RECENT: "collections.deque[tuple[float, str, str, float]]" = collections.deque(maxlen=64)
_last_pool_dump = [0.0]


def oldest(n: int = 12, now=time.monotonic) -> list[str]:
    t = now()
    rows = sorted(_INFLIGHT.values(), key=lambda r: r[2])[:n]
    return [f"{m} {p} {t - s:.0f}s" for m, p, s in rows]


def _pool_timeout(exc: BaseException) -> bool:
    try:
        from sqlalchemy.exc import TimeoutError as PoolTimeout
    except ImportError:          # pragma: no cover
        return False
    return isinstance(exc, PoolTimeout) or isinstance(getattr(exc, "__cause__", None), PoolTimeout)


class InflightMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        key = id(scope)
        _BUSY_AT_START[key] = len(_INFLIGHT)
        _INFLIGHT[key] = (scope.get("method", "?"), scope.get("path", "?"), time.monotonic())
        try:
            return await self.app(scope, receive, send)
        except Exception as exc:
            if _pool_timeout(exc) and time.monotonic() - _last_pool_dump[0] > 30:
                _last_pool_dump[0] = time.monotonic()
                log.error("database pool exhausted — %d requests in flight here, oldest: %s",
                          len(_INFLIGHT), "; ".join(oldest()))
            raise
        finally:
            method, path, started = _INFLIGHT.pop(key, (None, None, None))
            busy = (_BUSY_AT_START.pop(key, 0), len(_INFLIGHT))
            _REPORTED.discard(key)
            if started is not None:
                _RECENT.append((time.monotonic(), method, path, time.monotonic() - started))
                record_slow_screen_request(scope, time.monotonic() - started, busy=busy)


SCREEN_INCIDENT_S = 0.200   # owner 2026-11-29: a page answers in 40 ms; over 200 ms is an incident
_NUMBER = re.compile(r"/[0-9]+(?=/|$)|/[0-9a-f]{64}(?=/|$)")


def _outside_budget(path: str) -> bool:
    global _OUTSIDE
    if _OUTSIDE is None:
        try:
            from api.list_budget import outside_matcher
            _OUTSIDE = outside_matcher()
        except (OSError, ValueError, KeyError):   # the declaration unreadable: count everything, as before
            _OUTSIDE = lambda p: False   # noqa: E731
    return _OUTSIDE(path)


_OUTSIDE = None


SCREEN_HEADER = b"x-kura-screen"


def screen_request(scope) -> bool:
    """A request a person's screen made: a GET for page data. Media and uploads are not page data.

    The web marks these with X-Kura-Screen: 1 (web/src/lib/server/access.ts) — its proxy for a signed-in person's
    reads and its page loads. The mark is needed because the web never forwards the browser's cookie and always
    adds Authorization and X-Api-Key, so the old test (a session cookie and no Authorization) matched no request
    and the 200 ms watch wrote nothing (#432, 12-06). A browser talking to the API directly with its cookie still
    counts. The mark only feeds this watch; it grants nothing."""
    if scope.get("method") != "GET" or not scope.get("path", "").startswith("/api/"):
        return False
    if _outside_budget(scope.get("path", "")):    # an original's bytes: no speed promise (#304, owner 12-06)
        return False
    headers = {k.lower(): v for k, v in scope.get("headers") or []}
    if headers.get(SCREEN_HEADER) == b"1":
        return True
    return (b"authorization" not in headers and b"x-api-key" not in headers
            and b"kura_session=" in headers.get(b"cookie", b""))


def record_slow_screen_request(scope, elapsed_s: float, *, path=None, busy=(0, 0)) -> None:
    """One JSON line per screen request over 200 ms (2026-12-04: the instant notice is for what the owner's screen
    waits on; scripts/slow_query_watch.py reads these lines). Never raises.

    With it, what the moment was like (#432, 12-06: slow requests spread over many paths at 200-260 ms looked like
    one jam, not six heavy paths): busy — the other requests this worker had in flight when it began and when it
    ended — and load1, the machine's 1-minute load average. A path slow while its worker was nearly idle is heavy
    itself; one slow only in a crowd is waiting."""
    if elapsed_s <= SCREEN_INCIDENT_S or not screen_request(scope):
        return
    try:
        import json
        import os
        from pathlib import Path
        target = path or (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"
                          / "slow-requests.jsonl")
        line = json.dumps({"at": time.time(), "method": scope.get("method"),
                           "route": _NUMBER.sub("/N", scope.get("path", "?")), "ms": round(elapsed_s * 1000),
                           "busy": list(busy), "load1": round(os.getloadavg()[0], 1)})
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001
        pass


def long_requests(now=time.monotonic) -> list[str]:
    """Requests that crossed LONG_S since the last look (each reported once)."""
    t = now()
    out = []
    for key, (m, p, s) in list(_INFLIGHT.items()):
        if t - s > LONG_S and key not in _REPORTED:
            _REPORTED.add(key)
            out.append(f"{m} {p} {t - s:.0f}s")
    return out


async def watch(interval: float = 15.0) -> None:
    while True:
        await asyncio.sleep(interval)
        for line in long_requests():
            log.warning("long request in flight: %s (%d in flight)", line, len(_INFLIGHT))


# ── event-loop stalls (#579, 12-07) ─────────────────────────────────────────────────────────────────────────────────
# 19:18–21:18 every route was slow alone (p50 250–350 ms) and the same reads took 30–40 ms an hour later. A request
# that runs Python without awaiting holds its worker's loop: every other request there waits, and busy (counted at a
# request's start and end) cannot see one that came and went in between. A probe wakes every STALL_TICK_S; when it
# wakes STALL_S late, one line names what was in flight and what finished during the stall — one of them held it.
STALL_TICK_S = 0.05
STALL_S = 0.100
STALL_LINES_PER_MIN = 30


def stall_line(lag_s: float, now: float, *, load1=None) -> dict:
    window = lag_s + STALL_TICK_S
    inflight = sorted(((m, _NUMBER.sub("/N", p), round((now - s) * 1000)) for m, p, s in _INFLIGHT.values()),
                      key=lambda r: -r[2])[:12]
    finished = [(m, _NUMBER.sub("/N", p), round(d * 1000)) for end, m, p, d in _RECENT if now - end <= window]
    return {"at": time.time(), "pid": __import__("os").getpid(), "lag_ms": round(lag_s * 1000),
            "inflight": [list(r) for r in inflight], "finished": [list(r) for r in finished][-12:],
            "load1": load1}


def record_stall(line: dict, path=None) -> None:
    """One JSON line per stall to loop-stalls.jsonl beside slow-requests.jsonl. Never raises."""
    try:
        import json
        import os
        from pathlib import Path
        target = path or (Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura"
                          / "loop-stalls.jsonl")
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (json.dumps(line) + "\n").encode())
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001
        pass


async def watch_loop(tick: float = STALL_TICK_S, threshold: float = STALL_S, record=record_stall) -> None:
    import os
    written: collections.deque = collections.deque()
    while True:
        before = time.monotonic()
        await asyncio.sleep(tick)
        now = time.monotonic()
        lag = now - before - tick
        if lag <= threshold:
            continue
        while written and now - written[0] > 60:
            written.popleft()
        if len(written) >= STALL_LINES_PER_MIN:
            continue
        written.append(now)
        record(stall_line(lag, now, load1=round(os.getloadavg()[0], 1)))
