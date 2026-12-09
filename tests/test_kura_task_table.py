"""Kura's task table (0231, api/routers/tasks.py, scripts/kura_task.py; owner 2026-12-05 via kuralead).

On a database migrated to head the way the owner's upgrade does it (alembic through asyncpg, running as kura):
the tables exist, the history refuses UPDATE / DELETE / TRUNCATE, done_at follows state; the API adds and changes
tasks with the token's user (or the machine key's `by`) in the history, takes the states by their Japanese words,
and refuses a machine-key write that does not say who it is. The CLI's import reads the seed's TSV shape."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import BIN, ROOT, cluster, load  # noqa: E402


def _psql(url, sql, *, ok=True):
    u = urlsplit(url); q = dict(p.split("=") for p in u.query.split("&"))
    r = subprocess.run([str(BIN / "psql"), "-h", q["host"], "-p", q["port"], "-U", "postgres", "-d", u.path.lstrip("/"),
                        "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
    if ok:
        assert r.returncode == 0, r.stderr
    return r


@pytest.fixture(scope="module")
def db_url():
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        yield url


def test_0231_makes_the_tables_and_the_history_is_append_only(db_url):
    assert _psql(db_url, "SELECT version_num FROM kura_alembic_version").stdout.strip() >= "0231"
    _psql(db_url, "INSERT INTO kura_task (area, title, owner, requested_by) VALUES ('t', 'x', 'a', 'b')")
    tid = _psql(db_url, "SELECT max(id) FROM kura_task").stdout.strip()
    _psql(db_url, f"INSERT INTO kura_task_event (task_id, actor, via, kind, change) VALUES ({tid}, 'a', 'token', 'add', '{{}}')")
    for sql in ("UPDATE kura_task_event SET actor = 'z'", "DELETE FROM kura_task_event", "TRUNCATE kura_task_event"):
        r = _psql(db_url, sql, ok=False)
        assert r.returncode != 0 and "append-only" in r.stderr, (sql, r.stderr)
    r = _psql(db_url, f"UPDATE kura_task SET state = 'done' WHERE id = {tid}", ok=False)        # done needs done_at
    assert r.returncode != 0 and "kura_task_done_at" in r.stderr
    r = _psql(db_url, f"UPDATE kura_task SET state = 'finished' WHERE id = {tid}", ok=False)
    assert r.returncode != 0
    assert _psql(db_url, "SELECT tableowner FROM pg_tables WHERE tablename = 'kura_task'").stdout.strip() == "kura"


@pytest.fixture()
def client(db_url, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api import api_key
    from api.db.session import get_db
    from api.routers import tasks

    from sqlalchemy.pool import NullPool
    engine = create_async_engine(db_url, poolclass=NullPool)      # each request runs in its own event loop
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _db():
        async with maker() as s:
            yield s

    app = FastAPI()

    @app.middleware("http")
    async def _who(request, call_next):           # stands in for CommandAuthMiddleware's verified user
        name = request.headers.get("x-test-user")
        if name:
            request.state.kura_authenticated_user = SimpleNamespace(name=name)
        return await call_next(request)

    app.include_router(tasks.router)
    from fastapi.responses import JSONResponse
    from api.errors import KuraError
    app.add_exception_handler(KuraError, lambda request, e: JSONResponse({"detail": e.body()}, status_code=e.status))
    app.dependency_overrides[get_db] = _db
    monkeypatch.setattr(api_key, "key_matches", lambda v: v == "the-key")
    monkeypatch.delenv("KURA_DB_ROLE", raising=False)

    def run(method, path, json=None, headers=None):
        async def go():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                return await c.request(method, path, json=json, headers=headers or {})
        return asyncio.run(go())
    yield run
    asyncio.run(engine.dispose())


def test_add_and_change_record_who_did_it(client):
    me = {"x-test-user": "kura-cc-web"}
    r = client("POST", "/api/tasks", {"area": "web", "title": "タスク表", "owner": "kura-cc-web", "requested_by": "kuralead",
                                      "kind": "fix", "state": "作業中", "by": "someone-else"}, me)
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["state"] == "working" and t["done_at"] is None
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "試験中", "note": "画面を確認"}, me)
    assert r.json()["state"] == "testing" and r.json()["note"] == "画面を確認"
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "済"}, {"x-api-key": "the-key"})
    assert r.status_code == 422 and "by_required" in r.text                  # the machine key must say who
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "済", "by": "kura-cc-tagger"}, {"x-api-key": "the-key"})
    done = r.json()
    assert done["state"] == "done" and done["done_at"]
    r = client("PATCH", f"/api/tasks/{t['id']}", {"note": "後から追記"}, me)        # done_at stays while done
    assert r.json()["done_at"] == done["done_at"]
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "working"}, me)        # reopened: done_at clears
    assert r.json()["done_at"] is None
    events = client("GET", f"/api/tasks/{t['id']}").json()["events"]
    assert [(e["actor"], e["via"], e["kind"]) for e in events] == [
        ("kura-cc-web", "token", "add"), ("kura-cc-web", "token", "set"), ("kura-cc-tagger", "machine_key", "set"),
        ("kura-cc-web", "token", "set"), ("kura-cc-web", "token", "set")]
    assert events[1]["change"] == {"state": "testing", "note": "画面を確認"}
    assert any(x["id"] == t["id"] for x in client("GET", "/api/tasks").json()["tasks"])


def test_a_task_has_a_priority(client):                   # #208 step 2 (0283): 0–100, 50 by default, smaller sooner
    me = {"x-test-user": "kura-cc-web"}
    base = {"area": "ops", "title": "順", "owner": "a", "requested_by": "b", "kind": "fix"}
    t = client("POST", "/api/tasks", base, me).json()
    assert t["priority"] == 50
    t = client("POST", "/api/tasks", {**base, "priority": 10}, me).json()
    assert t["priority"] == 10
    r = client("PATCH", f"/api/tasks/{t['id']}", {"priority": 80}, me)
    assert r.json()["priority"] == 80
    assert client("GET", f"/api/tasks/{t['id']}").json()["events"][-1]["change"] == {"priority": 80}
    assert client("POST", "/api/tasks", {**base, "priority": 101}, me).status_code == 422
    assert client("PATCH", f"/api/tasks/{t['id']}", {"priority": -1}, me).status_code == 422


def test_bad_input_is_refused(client):
    me = {"x-test-user": "kura-cc-web"}
    base = {"area": "web", "title": "x", "owner": "a", "requested_by": "b", "kind": "fix"}
    assert client("POST", "/api/tasks", {**base, "state": "finished"}, me).status_code == 422
    assert client("POST", "/api/tasks", {k: v for k, v in base.items() if k != "kind"}, me).status_code == 422
    assert client("POST", "/api/tasks", {**base, "kind": "chore"}, me).status_code == 422
    assert client("POST", "/api/tasks", {**base, "title": "   "}, me).status_code == 422
    assert client("POST", "/api/tasks", {**base, "extra": 1}, me).status_code == 422
    assert client("PATCH", "/api/tasks/999999", {"state": "done"}, me).status_code == 404
    assert client("POST", "/api/tasks", base).status_code == 401                    # neither a user nor the key


def test_a_replica_does_not_serve_the_table(client, monkeypatch):
    monkeypatch.setenv("KURA_DB_ROLE", "replica")
    assert client("GET", "/api/tasks").status_code == 503


def test_the_cli_imports_the_seed_shape(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import kura_task
    sent = []
    monkeypatch.setattr(kura_task, "credentials", lambda env: {"url": "http://x", "auth": None})
    row = {"area": "a", "title": "t", "owner": "o", "state": "working", "note": ""}
    monkeypatch.setattr(kura_task, "call", lambda cred, m, p, body=None: sent.append((m, p, body)) or
                        {"id": len(sent), **row, **(body or {})})
    f = tmp_path / "seed.tsv"
    f.write_text("area\ttitle\towner\tstate\trequested_by\tkind\tnote\n"
                 "comfy\t69 の直し\tkura-cc-comfy\t試験中\towner\t直し\t07:00 打率\n"
                 "web\tタスク表\tkura-cc-web\t作業中\tkuralead\t表\t\n", encoding="utf-8")
    assert kura_task.main(["--by", "kura-cc-web", "import", str(f)]) == 0
    assert [b["title"] for _, _, b in sent] == ["69 の直し", "タスク表"]
    assert sent[0][2] == {"area": "comfy", "title": "69 の直し", "owner": "kura-cc-comfy", "state": "試験中",
                          "requested_by": "owner", "kind": "直し", "note": "07:00 打率", "by": "kura-cc-web"}
    assert kura_task.main(["set", "3", "--state", "待ち", "--requested-by", "owner"]) == 0
    assert sent[-1] == ("PATCH", "/api/tasks/3", {"state": "待ち", "requested_by": "owner"})
    assert kura_task.main(["set", "3", "--cause", "手置き", "--fixes-cause", ""]) == 0
    assert sent[-1] == ("PATCH", "/api/tasks/3", {"cause": "手置き", "fixes_cause": ""})
    assert kura_task.main(["set", "3", "--kind", "表", "--design", "kura-ops:docs/task-design-gate.md"]) == 0
    assert sent[-1] == ("PATCH", "/api/tasks/3", {"kind": "表", "design_doc": "kura-ops:docs/task-design-gate.md"})
    with pytest.raises(SystemExit):                                       # add without --kind: argparse refuses
        kura_task.main(["add", "--area", "a", "--title", "t", "--owner", "o", "--requested-by", "r"])


def test_a_token_that_comes_with_the_machine_key_names_the_writer(client, monkeypatch):
    """The web proxy sends the user's Authorization and the machine key together; the user is the writer."""
    from api.routers import tasks

    async def fake_user(request, db):
        if request.headers.get("authorization") != "Token good":
            raise tasks.HTTPException(401, "bad token")
        return SimpleNamespace(name="kura-cc-web")
    monkeypatch.setattr(tasks, "get_current_user", fake_user)
    both = {"x-api-key": "the-key", "authorization": "Token good"}
    r = client("POST", "/api/tasks", {"area": "web", "title": "proxy", "owner": "a", "requested_by": "b",
                                      "kind": "ops"}, both)
    assert r.status_code == 201, r.text
    events = client("GET", f"/api/tasks/{r.json()['id']}").json()["events"]
    assert [(e["actor"], e["via"]) for e in events] == [("kura-cc-web", "token")]
    bad = {"x-api-key": "the-key", "authorization": "Token wrong"}
    assert client("POST", "/api/tasks", {"area": "w", "title": "x", "owner": "a", "requested_by": "b", "kind": "ops"},
                  bad).status_code == 401


def test_cause_types_are_chosen_counted_and_extendable(client):
    me = {"x-test-user": "kura-cc-web"}
    base = {"area": "web", "owner": "kura-cc-web", "requested_by": "kuralead", "kind": "fix"}
    a = client("POST", "/api/tasks", {**base, "title": "c1", "cause": "手置き"}, me).json()
    assert a["cause"] == "hand_placed"                                   # the label in, the key out
    b = client("POST", "/api/tasks", {**base, "title": "c2"}, me).json()
    r = client("PATCH", f"/api/tasks/{b['id']}", {"cause": "hand_placed"}, me)
    assert r.json()["cause"] == "hand_placed"
    r = client("POST", "/api/tasks", {**base, "title": "x", "cause": "なんとなく"}, me)
    assert r.status_code == 422 and "unknown_cause" in r.text and "手置き" in r.text
    hp = next(c for c in client("GET", "/api/tasks").json()["causes"] if c["key"] == "hand_placed")
    assert hp["label"] == "手置き" and hp["count"] >= 2 and hp["fixes"] == []   # twice, no fixing task yet
    fix = client("POST", "/api/tasks", {**base, "title": "道具を Git へ", "fixes_cause": "hand_placed"}, me).json()
    hp = next(c for c in client("GET", "/api/tasks").json()["causes"] if c["key"] == "hand_placed")
    assert hp["fixes"] == [{"id": fix["id"], "state": "requested"}]
    r = client("PATCH", f"/api/tasks/{b['id']}", {"cause": ""}, me)         # "" clears
    assert r.json()["cause"] is None
    assert client("GET", f"/api/tasks/{b['id']}").json()["events"][-1]["change"] == {"cause": ""}
    r = client("POST", "/api/tasks/causes", {"key": "spec_gap", "label": "仕様の穴"}, me)
    assert r.status_code == 201 and r.json()["created_by"] == "kura-cc-web"
    assert client("POST", "/api/tasks/causes", {"key": "spec_gap2", "label": "仕様の穴"}, me).status_code == 409
    assert client("POST", "/api/tasks/causes", {"key": "Bad Key", "label": "x"}, me).status_code == 422
    assert client("POST", "/api/tasks", {**base, "title": "y", "cause": "仕様の穴"}, me).json()["cause"] == "spec_gap"
    assert {c["key"] for c in client("GET", "/api/tasks").json()["causes"]} >= {
        "assembly", "env_mismatch", "number_collision", "hand_placed", "estimate_miss", "report_missed", "spec_gap"}


def test_signal_owners_are_declared_per_kind_and_the_longest_prefix_wins(client):
    """0244 (kuralead 12-05): each kind of dashboard alarm names its Review lane; '' catches what nobody declared."""
    me = {"x-test-user": "kura-cc-web"}
    assert client("GET", "/api/tasks/signal-owners").json() == {"owners": []}
    for prefix, lane in (("", "catch-all-lane"), ("slow_sql:", "speed-lane"), ("lora:use_waiting", "relay-lane")):
        r = client("PUT", "/api/tasks/signal-owners", {"prefix": prefix, "owner_lane": lane, "note": "test"}, me)
        assert r.status_code == 200 and r.json()["declared_by"] == "kura-cc-web", r.text
    r = client("PUT", "/api/tasks/signal-owners", {"prefix": "slow_sql:", "owner_lane": "other-lane"}, me)
    assert r.json()["owner_lane"] == "other-lane"                         # declared again: replaced
    owners = {o["prefix"]: o["owner_lane"] for o in client("GET", "/api/tasks/signal-owners").json()["owners"]}
    assert owners == {"": "catch-all-lane", "slow_sql:": "other-lane", "lora:use_waiting": "relay-lane"}
    from api.routers.dashboards_index import owner_of
    assert owner_of("lora:use_waiting", owners) == "relay-lane" and owner_of("lora:training_failed", owners) == "catch-all-lane"
    assert client("PUT", "/api/tasks/signal-owners", {"prefix": "x", "owner_lane": "Bad Lane"}, me).status_code == 422
    assert client("PUT", "/api/tasks/signal-owners", {"prefix": "x", "owner_lane": "ok-lane"}).status_code == 401
    assert client("DELETE", "/api/tasks/signal-owners?prefix=slow_sql:", None, me).json() == {"cleared": "slow_sql:"}
    assert client("DELETE", "/api/tasks/signal-owners?prefix=slow_sql:", None, me).status_code == 404


def test_export_writes_every_task_with_its_history(tmp_path, monkeypatch):
    import json as _json
    sys.path.insert(0, str(ROOT / "scripts"))
    import kura_task
    tasks = [{"id": 1, "state": "done"}, {"id": 2, "state": "working"}]
    def call(cred, m, p, body=None):
        if p == "/api/tasks":
            return {"server_now": "2026-12-05T00:00:00+00:00", "states": ["working", "done"],
                    "causes": [{"key": "assembly", "label": "組み立て", "count": 1, "fixes": []}], "tasks": tasks}
        tid = int(p.rsplit("/", 1)[1])
        return {"id": tid, "title": f"t{tid}", "events": [{"id": tid * 10, "kind": "add", "change": {}}]}
    monkeypatch.setattr(kura_task, "call", call)
    path = kura_task.export({"url": "http://x", "auth": None}, tmp_path / "out", now=0)
    doc = _json.loads(path.read_text(encoding="utf-8"))
    assert path.name.startswith("kura-tasks-") and doc["schema"] == "kura-task-export/1"
    assert [t["id"] for t in doc["tasks"]] == [1, 2] and doc["counts"] == {"tasks": 2, "events": 2}
    assert doc["causes"][0]["label"] == "組み立て" and not list((tmp_path / "out").glob(".*tmp"))
    for i in range(35):                                                   # only the newest EXPORT_KEEP stay
        (tmp_path / "out" / f"kura-tasks-20261101-{i:04d}.json").write_text("{}")
    newest = kura_task.export({"url": "http://x", "auth": None}, tmp_path / "out", now=4_000_000_000)
    left = sorted((tmp_path / "out").glob("kura-tasks-*.json"))
    assert len(left) == kura_task.EXPORT_KEEP and left[-1] == newest


def test_the_daily_export_waits_for_the_next_hhmm():
    import time as _t
    sys.path.insert(0, str(ROOT / "scripts"))
    import kura_task
    base = _t.mktime((2026, 12, 5, 4, 0, 0, 0, 0, -1))              # 04:00 local
    assert kura_task.seconds_until("05:30", base) == 90 * 60
    assert kura_task.seconds_until("03:00", base) == 23 * 3600       # passed today: tomorrow's
    with pytest.raises(ValueError):
        kura_task.seconds_until("5h", base)


def test_the_dashboards_index_summarises_the_task_table(db_url, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from api.routers import dashboards_index as d
    monkeypatch.delenv("KURA_DB_ROLE", raising=False)
    _psql(db_url, "INSERT INTO kura_task (area, title, owner, requested_by, state, cause) VALUES "
                  "('a','s1','o','r','owner_waiting','env_mismatch'), ('a','s2','o','r','working','env_mismatch')")

    async def run():
        engine = create_async_engine(db_url, poolclass=NullPool)
        monkeypatch.setattr(d, "async_session", async_sessionmaker(engine, expire_on_commit=False))
        try:
            return await d._tasks()
        finally:
            await engine.dispose()
    c = asyncio.run(run())
    assert c["state"] == "alarm"
    signals = {a["signal"]: a for a in c["alarms"]}
    assert signals["tasks:unfixed_cause:env_mismatch"]["count"] >= 2
    assert signals["tasks:owner_waiting"]["count"] >= 1 and "owner待ち" in c["line"]


def test_a_feature_screen_or_table_task_does_not_start_without_its_design(client, db_url):
    """owner 2026-12-05 『先に理想のデータ構造を作れ』 (kura-ops:docs/task-design-gate.md): the API refuses, not an agent's memory"""
    me = {"x-test-user": "kura-ops"}
    base = {"area": "web", "owner": "kura-cc-web", "requested_by": "kuralead"}
    for kind in ("機能", "screen", "表"):
        r = client("POST", "/api/tasks", {**base, "title": f"{kind} 直に作業中", "kind": kind, "state": "作業中"}, me)
        assert r.status_code == 409 and r.json()["detail"]["error"] == "design_required"
    t = client("POST", "/api/tasks", {**base, "title": "lora の一覧", "kind": "表"}, me).json()
    assert (t["kind"], t["state"], t["design_doc"]) == ("table", "requested", None)    # asking is fine
    for state in ("working", "testing", "done"):
        r = client("PATCH", f"/api/tasks/{t['id']}", {"state": state}, me)
        assert r.status_code == 409 and "design_doc" in r.json()["detail"]["fix"]
    r = client("PATCH", f"/api/tasks/{t['id']}", {"design_doc": "docs/notes/no-such-design.md"}, me)
    assert r.status_code == 422                                           # a path must be a file in the repository
    r = client("PATCH", f"/api/tasks/{t['id']}", {"design_doc": "docs/notes/tag-evidence-rules.md", "state": "作業中"}, me)
    assert r.status_code == 200 and r.json()["state"] == "working"
    r = client("PATCH", f"/api/tasks/{t['id']}", {"design_doc": ""}, me)  # started: the design cannot be taken away
    assert r.status_code == 409
    for ref in ("kura-comfy:docs/removed.md", "https://primary.example/notes/x"):
        assert client("PATCH", f"/api/tasks/{t['id']}", {"design_doc": ref}, me).json()["design_doc"] == ref
    assert client("GET", f"/api/tasks/{t['id']}").json()["events"][-1]["change"] == {"design_doc": "https://primary.example/notes/x"}
    f = client("POST", "/api/tasks", {**base, "title": "直しは設計なしで", "kind": "fix", "state": "working"}, me)
    assert f.status_code == 201
    r = client("PATCH", f"/api/tasks/{f.json()['id']}", {"kind": "feature"}, me)   # no way round by renaming the kind
    assert r.status_code == 409


def test_an_untriaged_or_old_task_gets_a_kind_before_work_starts(client, db_url):
    me = {"x-test-user": "kuralead"}
    u = client("POST", "/api/tasks", {"area": "owner", "title": "owner の発言", "owner": "kuralead", "requested_by": "owner",
                                      "kind": "未分類"}, me).json()
    r = client("PATCH", f"/api/tasks/{u['id']}", {"state": "working", "owner": "kura-ops"}, me)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "kind_required"
    assert client("PATCH", f"/api/tasks/{u['id']}", {"state": "working", "kind": "ops"}, me).status_code == 200
    v = client("POST", "/api/tasks", {"area": "owner", "title": "相づち", "owner": "kuralead", "requested_by": "owner",
                                      "kind": "untriaged"}, me).json()
    assert client("PATCH", f"/api/tasks/{v['id']}", {"state": "done"}, me).status_code == 200   # not a request: closed
    _psql(db_url, "INSERT INTO kura_task (area, title, owner, requested_by, state) VALUES ('a','old-req','o','r','requested'),"
                  " ('a','old-work','o','r','working')")
    old_req = _psql(db_url, "SELECT id FROM kura_task WHERE title = 'old-req'").stdout.strip()
    old_work = _psql(db_url, "SELECT id FROM kura_task WHERE title = 'old-work'").stdout.strip()
    assert client("PATCH", f"/api/tasks/{old_req}", {"state": "working"}, me).status_code == 409
    assert client("PATCH", f"/api/tasks/{old_work}", {"state": "testing", "note": "続き"}, me).status_code == 200  # not stopped


# 0246 kura_task_wait (kura-ops #227, kuralead 12-05): a wait names its blocker; a met one returns the task to 依頼

def _task(client, me, title, **kw):
    r = client("POST", "/api/tasks", {"area": "ops", "title": title, "owner": "kura-ops", "requested_by": "kuralead",
                                      "kind": "fix", **kw}, me)
    assert r.status_code == 201, r.text
    return r.json()


def test_waiting_needs_a_named_blocker(client):
    me = {"x-test-user": "kura-ops"}
    t = _task(client, me, "待つ相手なし")
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "待ち", "note": "kuralead 待ち"}, me)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "blocked_by_required"
    r = client("PATCH", f"/api/tasks/{t['id']}", {"state": "owner待ち", "blocked_by": [{"on": "agent", "ref": "kuralead"}]}, me)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "owner_wait_required"
    r = client("POST", "/api/tasks", {"area": "ops", "title": "x", "owner": "kura-ops", "requested_by": "k", "kind": "fix",
                                      "state": "待ち"}, me)
    assert r.status_code == 409
    for bad in ({"on": "task", "ref": "abc"}, {"on": "task", "ref": str(t["id"])}, {"on": "task", "ref": "99999999"},
                {"on": "at", "ref": "tomorrow"}, {"on": "nobody", "ref": "x"}):
        assert client("PATCH", f"/api/tasks/{t['id']}", {"state": "待ち", "blocked_by": [bad]}, me).status_code == 422, bad
    assert client("GET", f"/api/tasks/{t['id']}").json()["state"] == "requested"     # nothing half-written


def test_a_done_task_returns_the_ones_waiting_only_on_it(client):
    me = {"x-test-user": "kura-ops"}
    first, second = _task(client, me, "先"), _task(client, me, "後")
    other = _task(client, me, "別の待ち")
    r = client("PATCH", f"/api/tasks/{second['id']}", {"state": "待ち", "blocked_by": [{"on": "task", "ref": f"#{first['id']}"}]}, me)
    assert r.status_code == 200 and r.json()["waits"][0]["on_task"] == first["id"]
    client("PATCH", f"/api/tasks/{other['id']}", {"state": "待ち", "blocked_by": [
        {"on": "task", "ref": str(first["id"])}, {"on": "agent", "ref": "kura-cc-comfy", "what": "restart"}]}, me)
    r = client("PATCH", f"/api/tasks/{first['id']}", {"state": "済"}, me)
    assert r.json()["returned"] == [second["id"]]                       # other still waits on kura-cc-comfy
    assert client("GET", f"/api/tasks/{second['id']}").json()["state"] == "requested"
    o = client("GET", f"/api/tasks/{other['id']}").json()
    assert o["state"] == "waiting" and [w["standing"] for w in o["waits"]] == ["satisfied", "pending"]
    pend = next(w for w in o["waits"] if w["standing"] == "pending")
    r = client("POST", f"/api/tasks/{other['id']}/waits/{pend['id']}", {"note": "kura-cc-comfy restarted 23:02"}, me)
    assert r.status_code == 200 and r.json()["returned"] == [other["id"]]
    ev = client("GET", f"/api/tasks/{second['id']}").json()["events"]
    assert (ev[-1]["actor"], ev[-1]["via"], ev[-1]["change"]["state"]) == ("kura", "rule", "requested")


def test_times_and_events_settle_by_rule(client):
    me = {"x-test-user": "kura-ops"}
    past, later, ev = _task(client, me, "時刻"), _task(client, me, "未来"), _task(client, me, "事象")
    client("PATCH", f"/api/tasks/{past['id']}", {"state": "待ち", "blocked_by": [{"on": "at", "ref": "2020-01-01 05:30"}]}, me)
    client("PATCH", f"/api/tasks/{later['id']}", {"state": "待ち", "blocked_by": [{"on": "at", "ref": "2999-01-01T00:00+09:00"}]}, me)
    client("PATCH", f"/api/tasks/{ev['id']}", {"state": "待ち", "blocked_by": [{"on": "event", "ref": "deploy:1.506.1"}]}, me)
    r = client("POST", "/api/tasks/sweep", None, me)
    assert past["id"] in r.json()["returned"] and later["id"] not in r.json()["returned"]
    assert client("POST", "/api/tasks/events/deploy:1.506.1", None, me).json()["returned"] == [ev["id"]]
    assert client("GET", f"/api/tasks/{later['id']}").json()["state"] == "waiting"


def test_leaving_waiting_by_hand_retires_its_waits_and_the_list_shows_pending_ones(client):
    me = {"x-test-user": "kura-ops"}
    t = _task(client, me, "手で戻す")
    client("PATCH", f"/api/tasks/{t['id']}", {"state": "待ち", "blocked_by": [{"on": "agent", "ref": "kuralead"}]}, me)
    listed = next(x for x in client("GET", "/api/tasks").json()["tasks"] if x["id"] == t["id"])
    assert [w["on_ref"] for w in listed["waits"]] == ["kuralead"]
    client("PATCH", f"/api/tasks/{t['id']}", {"state": "作業中"}, me)
    w = client("GET", f"/api/tasks/{t['id']}").json()["waits"]
    assert [(x["standing"], x["settled_via"]) for x in w] == [("retired", "token")]
    r = client("PATCH", f"/api/tasks/{t['id']}", {"note": "a note alone"}, me)        # no gate when the state stays
    assert r.status_code == 200


def test_a_task_is_withdrawn_with_a_reason_and_who_decided(client):
    """#225: withdrawn is its own end — not done, no design gate, a reason (Review's three), a sentence, someone other
    than the owner deciding; what waited on it fails rather than returning."""
    me = {"x-test-user": "kura-ops"}
    table = _task(client, me, "表の設計", kind="table")
    newer = _task(client, me, "後継")
    waiter = _task(client, me, "待つ側")
    client("PATCH", f"/api/tasks/{waiter['id']}", {"state": "待ち", "blocked_by": [{"on": "task", "ref": str(table["id"])}]}, me)
    path = f"/api/tasks/{table['id']}"
    assert client("PATCH", path, {"state": "取り下げ"}, me).json()["detail"]["error"] == "withdraw_reason_required"
    w = {"reason": "superseded", "superseded_by": newer["id"], "why": "the design moved to the newer task",
         "decided_by": "kuralead"}
    for bad, err in (({**w, "decided_by": "kura-ops"}, "withdraw_by_its_owner"),
                     ({**w, "superseded_by": None}, "superseded_by_required"),
                     ({**w, "reason": "obsolete"}, "superseded_by_only_when_superseded"),
                     ({**w, "superseded_by": table["id"]}, "superseded_by_unknown")):
        r = client("PATCH", path, {"state": "取り下げ", "withdraw": bad}, me)
        assert r.status_code == 409 and r.json()["detail"]["error"] == err, (bad, r.text)
    r = client("PATCH", path, {"state": "取り下げ", "kind": "ops", "withdraw": w}, me)
    assert r.json()["detail"]["error"] == "withdraw_with_kind_change"            # the #206 detour
    assert client("PATCH", path, {"note": "x", "withdraw": w}, me).json()["detail"]["error"] == "withdraw_without_state"
    r = client("PATCH", path, {"state": "取り下げ", "withdraw": w}, me)          # no design, still allowed
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["state"] == "withdrawn" and got["done_at"] is None and got["withdrawn_at"]
    assert (got["withdrawn_reason"], got["withdrawn_superseded_by"], got["withdrawn_by"]) == ("superseded", newer["id"], "kuralead")
    assert got["failed_for"] == [waiter["id"]]
    wt = client("GET", f"/api/tasks/{waiter['id']}").json()
    assert wt["state"] == "waiting" and [x["standing"] for x in wt["waits"]] == ["failed"]
    r = client("PATCH", path, {"state": "依頼", "note": "reopened: the newer task was dropped"}, me)
    assert r.status_code == 200 and r.json()["withdrawn_by"] == "kuralead"       # the record stays
    r = client("POST", "/api/tasks", {"area": "ops", "title": "x", "owner": "a", "requested_by": "b", "kind": "fix",
                                      "state": "取り下げ"}, me)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "withdraw_on_add"
