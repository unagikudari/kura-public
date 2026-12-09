"""api/alembic/hot_ddl.py: a lock timeout rolls back only that statement's savepoint and is retried; anything else, or
the last attempt, raises."""
import pytest

from api.alembic import hot_ddl


class LockErr(Exception):
    sqlstate = "55P03"


class _Savepoint:
    def __init__(self, log):
        self.log = log
    def commit(self):
        self.log.append("commit")
    def rollback(self):
        self.log.append("rollback")


class _Conn:
    def __init__(self, fail):
        self.fail, self.log = list(fail), []
    def exec_driver_sql(self, sql):
        self.log.append(sql)
        if not sql.startswith("SET") and self.fail:
            raise self.fail.pop(0)
    def begin_nested(self):
        return _Savepoint(self.log)


class _Op:
    def __init__(self, conn):
        self.conn = conn
    def get_bind(self):
        return self.conn


def test_a_lock_timeout_is_retried_in_its_savepoint():
    conn = _Conn([LockErr("x"), LockErr("x")])
    hot_ddl.run_with_lock_retry(_Op(conn), ["ALTER A"], sleep=lambda s: None)
    assert conn.log[0] == "SET LOCAL lock_timeout = '2s'"
    assert conn.log[1:] == ["ALTER A", "rollback", "ALTER A", "rollback", "ALTER A", "commit"]


def test_other_errors_and_the_last_attempt_raise():
    with pytest.raises(ValueError):
        hot_ddl.run_with_lock_retry(_Op(_Conn([ValueError("syntax")])), ["X"], sleep=lambda s: None)
    with pytest.raises(LockErr):
        hot_ddl.run_with_lock_retry(_Op(_Conn([LockErr("x")] * 3)), ["X"], attempts=3, sleep=lambda s: None)
