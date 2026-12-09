"""テストが本番の broker へ届かないようにする。

■ なぜ (2026-08-08 実測)

owner の inbox にこの escalation が届いた:

    [vnext escalation E0] tag=deepthroat
    構造前提が崩れている: replica_schema_matches
    測定: /tmp/pytest-of-desk/pytest-161/test_gt_unchanged_remeasures_w1/
          deepthroat.measurement.json

**測定ファイルのパスが pytest の一時ディレクトリ**。つまりテスト実行が
本番の broker に escalation を送っていた。

`tagger/vnext_runner.py` の

    BROKER_URL = os.environ.get("BROKER_URL", "http://localhost:8000")

は **既定が本番**で、テスト側が `broker` を monkeypatch し忘れるとそのまま
届く。実測すると runner/escalation の経路に触れるテスト 12 本のうち
**patch していたのは 1 本だけ**だった。

「各テストで patch を忘れない」は作法であって機構ではない。**忘れても届かない**
形にする — env を到達しない値に倒しておき、broker とのやり取りを検証したい
テストは今まで通り明示的に patch する (patch する側が勝つので既存テストは
そのまま動く)。

■ なぜ KURA_API は触らないか

こちらは読み取りが主で、実際に live API を叩くことを意図した統合テストが
既にある (test_upload_visibility 等)。**意図せず本番へ書き込むのは broker への
escalation/task 生成の側**なので、そこだけを塞ぐ。範囲を広げると「落ちる
理由が変わっただけ」のテストを増やす。
"""
import os
import sys
from pathlib import Path

import pytest

# repo root を **一度だけ** import path に載せる。
#
# これまでは各テストが自分で `sys.path.insert(0, REPO)` していた (20 数ファイル)。
# full run では最初に走った 1 本のおかげで後続も `api` / `tagger` を import できるが、
# **単体実行すると入っていない側は落ちる** — 実測 (2026-09-04, primary-cc):
# `pytest tests/test_refguard_covers_every_served_surface.py` が
# `ModuleNotFoundError: No module named 'api'`。full suite では緑。
# CI が file 単位や shard 実行に変わった瞬間に偽の赤になる。
# 各ファイルの insert は冪等なので残してある (消すのは別の掃除)。
_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


# ── テストは自分の HOME で走り、本物の state には書けない (the lead 12-06) ──────────────────────────────────────────
#
# 12-06: test_pipeline_progress が本番の ~/.local/state/kura-tagger/gt-sync-status.json を書き、学習の qualification が
# 飛びかけた。1 本ずつ直すのは作法であって機構ではない。ここで (test module の import より先に — module が import 時に
# Path.home() で置き場を決めるので) HOME・XDG_*・state の置き場を指す KURA_* を一時フォルダへ向け、さらに本物の
# ~/.local/state などへの書き込みをこの process の中で拒む (audit hook)。子 process は向け直した env を継ぐ。
# 読むのはよい: 本物の home は KURA_TEST_REAL_HOME と REAL_HOME (live の test が api/env、extension の cache を読む)。
import re as _re
import tempfile as _tempfile

REAL_HOME = Path(os.environ.get("KURA_TEST_REAL_HOME") or Path.home())
_REAL_RUNTIME = Path(os.environ.get("KURA_TEST_REAL_RUNTIME") or os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
_FAKE_HOME = Path(_tempfile.mkdtemp(prefix="kura-test-home-"))
_STATE_PATH_VAR = _re.compile(r"^KURA_[A-Z0-9_]*(STATE|DIR|ROOT|CACHE|FILE|PATH)$")


def _own_home() -> None:
    os.environ["KURA_TEST_REAL_HOME"] = str(REAL_HOME)
    os.environ["KURA_TEST_REAL_RUNTIME"] = str(_REAL_RUNTIME)
    os.environ["HOME"] = str(_FAKE_HOME)
    for var, sub in (("XDG_STATE_HOME", ".local/state"), ("XDG_CONFIG_HOME", ".config"), ("XDG_CACHE_HOME", ".cache"),
                     ("XDG_DATA_HOME", ".local/share"), ("XDG_RUNTIME_DIR", "run")):
        (_FAKE_HOME / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
        os.environ[var] = str(_FAKE_HOME / sub)
    from api.node_declaration import path as _declaration_path   # the node declaration: read where it is
    real_decl = _declaration_path({"HOME": str(REAL_HOME)})
    if real_decl.exists():
        os.environ.setdefault("KURA_NODES_DECLARATION", str(real_decl))
    if (REAL_HOME / ".gitconfig").exists():           # tests that commit need a name (read only)
        os.environ.setdefault("GIT_CONFIG_GLOBAL", str(REAL_HOME / ".gitconfig"))
    for var in list(os.environ):                       # a production place inherited from the shell or a unit
        if _STATE_PATH_VAR.match(var) and os.environ[var].startswith(("/", "~")):
            os.environ[var] = str(_FAKE_HOME / "env" / var)


_own_home()

# the places a test must never write (this process); the repository, the fake home and the temp folder stay writable
_GUARDED = tuple(str(p) + os.sep for p in (REAL_HOME / ".local/state", REAL_HOME / ".config", REAL_HOME / ".cache",
                                           REAL_HOME / ".local/share", _REAL_RUNTIME))
_ALLOWED = tuple(str(p) + os.sep for p in (_REPO, _FAKE_HOME, Path(_tempfile.gettempdir()), Path(sys.prefix),
                                             Path(sys.base_prefix), *(Path(x) for x in sys.path if "site" in x)))
WROTE_REAL_STATE: list[str] = []
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_WRITE_EVENTS = {"os.rename": (0, 1), "os.replace": (0, 1), "os.remove": (0,), "os.unlink": (0,), "os.mkdir": (0,),
                 "os.rmdir": (0,), "os.symlink": (1,), "os.link": (1,), "os.truncate": (0,), "os.utime": (0,),
                 "shutil.rmtree": (0,), "shutil.copyfile": (1,), "shutil.move": (1,)}


def _guarded(path) -> str | None:
    if isinstance(path, int) or path is None:
        return None
    try:
        p = os.path.abspath(os.fsdecode(path)) + os.sep
    except (TypeError, ValueError):
        return None
    if p.startswith(_GUARDED) and not p.startswith(_ALLOWED) and "/__pycache__/" not in p:   # bytecode is not state
        return p[:-1]
    return None


def _audit(event, args):
    if event == "open":
        path, mode, flags = args
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (mode is None and flags & _WRITE_FLAGS)
        hit = _guarded(path) if writes else None
    elif event in _WRITE_EVENTS:
        hit = next((h for i in _WRITE_EVENTS[event] if len(args) > i and (h := _guarded(args[i]))), None)
    else:
        return
    if hit:
        WROTE_REAL_STATE.append(f"{event} {hit}")
        raise PermissionError(f"a test wrote the real state: {event} {hit} (tests/conftest.py: tests run in their own HOME)")


sys.addaudithook(_audit)


@pytest.fixture(autouse=True)
def _never_the_real_state():
    """A test that caught the PermissionError still fails: the write is recorded."""
    before = len(WROTE_REAL_STATE)
    yield
    if len(WROTE_REAL_STATE) > before:
        pytest.fail("a test wrote the real state: " + "; ".join(WROTE_REAL_STATE[before:]))

# 到達しない前提のアドレス。RFC 5737 の TEST-NET-1 (192.0.2.0/24) は
# ドキュメント用に予約されていて経路が無い — 万一 patch を忘れても
# 本番へ届かず、接続エラーとしてテスト側で顕在化する。
_UNREACHABLE = "http://192.0.2.1:1"


@pytest.fixture(autouse=True)
def _no_live_broker(monkeypatch):
    """**忘れても本番へ届かない。** 明示的に patch するテストはそちらが勝つ。"""
    monkeypatch.setenv("BROKER_URL", _UNREACHABLE)
    # モジュールが import 済みで定数を束縛している場合も差し替える。
    for mod in ("tagger.vnext_runner", "tagger.reconciler"):
        m = __import__(mod, fromlist=["_"]) if mod in _loaded() else None
        if m is not None and hasattr(m, "BROKER_URL"):
            monkeypatch.setattr(m, "BROKER_URL", _UNREACHABLE, raising=False)


def _loaded():
    import sys
    return sys.modules


# --- #436 (the lead 12-07): a test never reaches the production database ---------------------------------------------
# The merge suite ran a 4.9 s count on the live database 906 times a day (tests/test_fast_total_matches_slow_total.py,
# caught by query_owner_catch): api.config's default DSN *is* production, so any test that opens a connection without
# its own cluster reached it. Test clusters listen on other ports, on sockets inside the test tree. A socket connect to
# production's address is refused here, at the lowest level (psycopg2, asyncpg and SQLAlchemy all end in it), unless
# the test carries @pytest.mark.live_db (a separate, explicit entrance). KURA_TEST_PRODUCTION_DB=record lets the
# connection through and writes the test's id to KURA_TEST_PRODUCTION_DB_LOG instead (to count who still does it).
import socket as _socket

PRODUCTION_DB = {("127.0.0.1", 5432), ("::1", 5432), ("localhost", 5432)}
PRODUCTION_SOCKETS = ("/var/run/postgresql/.s.PGSQL.5432", "/run/postgresql/.s.PGSQL.5432")
_current = {"item": None}
_connect = _socket.socket.connect
_connect_ex = _socket.socket.connect_ex


def _is_production(address) -> bool:
    if isinstance(address, (str, bytes)):
        a = address.decode() if isinstance(address, bytes) else address
        return a in PRODUCTION_SOCKETS
    return isinstance(address, tuple) and len(address) >= 2 and (address[0], address[1]) in PRODUCTION_DB


def _allowed(address) -> bool:
    if not _is_production(address):
        return True
    if os.environ.get("KURA_TEST_SLOT") == "1":
        return False    # slot mode (tests/isolated_dsn.py): production is never the target, live_db marker or not
    item = _current["item"]
    if item is not None and item.get_closest_marker("live_db"):
        return True
    if os.environ.get("KURA_TEST_PRODUCTION_DB") == "record":
        log = os.environ.get("KURA_TEST_PRODUCTION_DB_LOG")
        if log:
            with open(log, "a") as f:
                f.write(f"{item.nodeid if item is not None else '(collection)'}\n")
        return True
    return False


def _guarded_connect(self, address):
    if not _allowed(address):
        raise ConnectionRefusedError(
            f"#436: tests do not reach the production database ({address!r}); give the test its own cluster, or mark "
            "it @pytest.mark.live_db and run it from its own entrance")
    return _connect(self, address)


def _guarded_connect_ex(self, address):
    if not _allowed(address):
        return 111   # ECONNREFUSED
    return _connect_ex(self, address)


_socket.socket.connect = _guarded_connect
_socket.socket.connect_ex = _guarded_connect_ex


# libpq (psycopg2, psycopg) opens its sockets in C, below Python's socket module: its connect is checked by the
# address it will resolve to (dsn and keywords over PGHOST/PGPORT; libpq's defaults: the local socket, 5432).
def _libpq_target(dsn, kwargs, parse):
    params = dict(parse(dsn)) if dsn else {}
    params.update({k: v for k, v in kwargs.items() if v is not None})
    host = str(params.get("host") or os.environ.get("PGHOST") or "/var/run/postgresql").split(",")[0]
    port = int(str(params.get("port") or os.environ.get("PGPORT") or 5432).split(",")[0])
    if host.startswith("/"):
        return f"{host.rstrip('/')}/.s.PGSQL.{port}"
    return (host, port)


def _guard_libpq(module, parse):
    original = module.connect

    def connect(dsn=None, *args, **kwargs):
        try:
            target = _libpq_target(dsn, {k: kwargs.get(k) for k in ("host", "port", "dbname")}, parse)
        except Exception:  # noqa: BLE001 - an unparsable dsn fails in libpq itself
            target = None
        if target is not None and not _allowed(target):
            raise ConnectionRefusedError(
                f"#436: tests do not reach the production database ({target!r}); give the test its own cluster, or "
                "mark it @pytest.mark.live_db and run it from its own entrance")
        return original(dsn, *args, **kwargs)
    module.connect = connect


try:
    import psycopg2 as _psycopg2
    import psycopg2.extensions as _pg2ext
    _guard_libpq(_psycopg2, _pg2ext.parse_dsn)
except ImportError:
    pass
try:
    import psycopg as _psycopg
    from psycopg.conninfo import conninfo_to_dict as _pg3parse
    _guard_libpq(_psycopg, _pg3parse)
except ImportError:
    pass


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _current["item"] = item
    try:
        yield
    finally:
        _current["item"] = None


def pytest_configure(config):
    """`torch` マーカーを登録する。

    未登録だと PytestUnknownMarkWarning が出るだけで **走ってしまう** — 綴りを間違えた
    マーカーが黙って無視されるのと同じ形。scripts/run_torch_tests.sh は
    `-m torch` で選ぶので、ここの登録がゲートの前提になる。
    """
    config.addinivalue_line(
        "markers",
        "torch: torch を要するテスト。scripts/run_torch_tests.sh が torch を持つ "
        "interpreter で走らせる (通常の pytest 実行では deselect される)")
    config.addinivalue_line(
        "markers",
        "live_db: reads the production database on purpose (#436); refused otherwise, deselected unless -m live_db")


def pytest_collection_modifyitems(config, items):
    """`torch` マーカーのテストは、`-m` で明示されない限り **deselect** する。

    skip ではない。skip は緑に見えて「走らなかった」を隠す。deselect は集計に `N deselected` として残るので、走らなかったことが見える。
    走らせるのは scripts/run_torch_tests.sh (`-m torch`、torch の無い環境では **失敗**)。
    素の pytest でこの 2 本が落ちて赤くなる状態が 1.185.2〜1.187.0 の間あった — 落ちる
    テストは無視され、無視されるテストは gate にならない。
    """
    m = config.getoption("-m") or ""
    slot_mode = os.environ.get("KURA_TEST_SLOT") == "1"    # tests/isolated_dsn.py: marked tests run against the slot, not production
    keep, drop = [], []
    for it in items:
        # torch (as before) and live_db (#436): run only when -m names them (live_db also runs under a DSN slot)
        if (it.get_closest_marker("torch") and "torch" not in m) or (it.get_closest_marker("live_db") and "live_db" not in m and not slot_mode):
            drop.append(it)
        else:
            keep.append(it)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep




@pytest.fixture(autouse=True)
def _search_totals_in_tmp(monkeypatch, tmp_path):
    """Search totals snapshots (api.read_models.post_listing) go to the test's tmp, never to ~/.local/state, so one test's
    database never answers another's."""
    import sys
    m = sys.modules.get("api.read_models.post_listing")
    if m is not None:
        monkeypatch.setattr(m, "QUERY_TOTALS_DIR", tmp_path / "query-totals")
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
