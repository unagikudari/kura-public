"""#309: with --jobs 2 a long video does not hold the other slot — the next encode starts as soon as either finishes."""
import importlib.util
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _job():
    spec = importlib.util.spec_from_file_location("vvb", ROOT / "scripts" / "video_view_backfill.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        conn = self

        class C:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, *a): pass
            def fetchall(self): return conn.rows
        return C()

    def rollback(self): pass


def test_a_long_encode_does_not_idle_the_other_slot(monkeypatch):
    job = _job()
    started, finished, lock = {}, {}, threading.Lock()

    def prepare(row, apply, strict):
        pid = row[0]
        with lock:
            started[pid] = time.monotonic()
        time.sleep(0.6 if pid == 1 else 0.05)       # post 1 is the long video
        with lock:
            finished[pid] = time.monotonic()
        return {"post_id": pid, "action": "skipped", "reason": "test"}

    monkeypatch.setattr(job, "_prepare", prepare)
    out = list(job.run(_Conn([(1, None, "video/webm"), (2, None, "video/webm"), (3, None, "video/webm"),
                              (4, None, "video/webm")]), jobs=2))
    assert sorted(r["post_id"] for r in out) == [1, 2, 3, 4]
    assert started[3] < finished[1] and started[4] < finished[1]    # 3 and 4 ran in the slot 2 freed
