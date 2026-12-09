"""DDL on a table that is always being written (post_tag: the tagger's completions hold it all day) — kuralead 12-05,
after 0240 waited 10 s for its lock, queued every writer behind it (11 x 500 on /api/internal/tagging/complete) and
timed out.

Each statement runs in its own savepoint with a short lock_timeout; when the lock is not free in time the savepoint
rolls back (the writers queued behind it go on), and it tries again after a short random pause. ADD COLUMN with a
constant default, CREATE TRIGGER and ADD CONSTRAINT ... NOT VALID only need the lock for an instant, so one free moment
is enough. Use it for every migration that touches a hot table:

    from api.alembic.hot_ddl import run_with_lock_retry
    def upgrade():
        run_with_lock_retry(op, UPGRADE)

Keep the lock short: once the first statement has the table's lock, the transaction holds it until it commits, and a
writer already half-way through its own transaction can deadlock against it (0240: 4 tagger completions at 22:05:57).
Put every change to the hot table in ONE ALTER TABLE statement, last in the migration, with nothing slow after it.
"""
from __future__ import annotations

import random
import time

LOCK_TIMEOUT = "2s"
ATTEMPTS = 30


def _lock_not_available(exc: BaseException) -> bool:
    seen = exc
    while seen is not None:
        if getattr(seen, "sqlstate", None) == "55P03" or type(seen).__name__ == "LockNotAvailableError":
            return True
        seen = getattr(seen, "orig", None) or seen.__cause__
    return "lock timeout" in str(exc).lower() or "ロックのタイムアウト" in str(exc)


def run_with_lock_retry(op, statements, *, lock_timeout: str = LOCK_TIMEOUT, attempts: int = ATTEMPTS,
                        sleep=time.sleep, pause=lambda n: random.uniform(0.5, 1.5) + min(n, 10) * 0.2):
    conn = op.get_bind()
    conn.exec_driver_sql(f"SET LOCAL lock_timeout = '{lock_timeout}'")
    for statement in statements:
        for attempt in range(1, attempts + 1):
            savepoint = conn.begin_nested()
            try:
                conn.exec_driver_sql(statement)
                savepoint.commit()
                break
            except Exception as exc:  # noqa: BLE001 - only a lock timeout is retried
                savepoint.rollback()
                if not _lock_not_available(exc) or attempt == attempts:
                    raise
                sleep(pause(attempt))
