"""Server-Timing for a handler (kuralead 2026-12-04: /api/posts?limit=1 took 85–94 ms on primary against the 40 ms target —
split it into its stages before changing anything). One instance per request; each call closes a stage."""
from __future__ import annotations

import time


class Stages:
    def __init__(self, clock=time.perf_counter, sql=None):
        self.clock = clock
        self.sql = sql
        self.t0 = self.last = clock()
        self.ms: dict[str, float] = {}

    def __call__(self, stage: str) -> None:
        now = self.clock()
        self.ms[stage] = round(self.ms.get(stage, 0.0) + (now - self.last) * 1000, 1)
        self.last = now

    def header(self) -> str:
        parts = [f"{k};dur={v}" for k, v in self.ms.items()]
        parts.append(f"handler;dur={round((self.clock() - self.t0) * 1000, 1)}")
        if self.sql is not None:
            parts.append(f"sql;dur={round(self.sql[1] * 1000, 1)};desc=\"{self.sql[0]} statements\"")
        return ", ".join(parts)


# SQL statements and their time inside one request: a ContextVar fed by the engine's cursor events (installed once).
import contextvars

_sql = contextvars.ContextVar("kura_sql_timing", default=None)
_installed = set()


def sql_counter(db):
    """Start counting this request's SQL on db's engine; returns the counter Stages reports as sql_n / sql."""
    from sqlalchemy import event
    engine = db.bind.sync_engine if hasattr(db.bind, "sync_engine") else db.bind
    if id(engine) not in _installed:
        _installed.add(id(engine))

        def _before(conn, cursor, statement, parameters, context, executemany):
            conn.info["kura_t0"] = time.perf_counter()

        def _after(conn, cursor, statement, parameters, context, executemany):
            c = _sql.get()
            if c is not None:
                c[0] += 1
                c[1] += time.perf_counter() - conn.info.pop("kura_t0", time.perf_counter())

        # Timing never stops a request: a session without a real engine (a test's stand-in) is simply not counted.
        try:
            event.listen(engine, "before_cursor_execute", _before)
            event.listen(engine, "after_cursor_execute", _after)
        except Exception:  # noqa: BLE001
            pass
    counter = [0, 0.0]
    _sql.set(counter)
    return counter
