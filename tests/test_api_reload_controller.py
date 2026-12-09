import io,json,os,signal,subprocess,time
from types import SimpleNamespace
import pytest
from pathlib import Path
from scripts import kura_api_reload as m

def setup(monkeypatch):
    repo=str(Path(m.__file__).resolve().parents[1])
    monkeypatch.setattr(m.subprocess,'check_output',lambda args,**k:repo if 'WorkingDirectory' in args else str(os.getpid()))
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0))
    monkeypatch.setattr(m.urllib.request,'urlopen',lambda *a,**k:io.BytesIO(json.dumps({'commit':'abcdef123'}).encode()))
    killed=[];monkeypatch.setattr(m.os,'kill',lambda *a:killed.append(a));return killed

def test_complete_worker_set_must_change_before_reload_succeeds(monkeypatch):
    killed=setup(monkeypatch);samples=iter([{1,2},{2,3},{3,4}]);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:next(samples))
    monkeypatch.setattr(m,'verify',lambda repo,port:'abcdef123'+'0'*31)
    monkeypatch.setattr(m.time,'sleep',lambda _:None);m._reload()
    assert killed==[(os.getpid(),signal.SIGHUP)]

def test_schema_change_refuses_before_signalling(monkeypatch):
    killed=setup(monkeypatch);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:{1,2})
    monkeypatch.setattr(m.subprocess,'run',lambda args,**k:SimpleNamespace(returncode=1 if args[0]=='git' else 0))
    with pytest.raises(RuntimeError,match='Schema'):m._reload()
    assert not killed

def test_unsupported_runtime_never_falls_back_to_stop_start(monkeypatch):
    killed=setup(monkeypatch);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:{1,2})
    def fail(*a,**k):raise subprocess.CalledProcessError(1,'capability check')
    monkeypatch.setattr(m.subprocess,'run',fail)
    with pytest.raises(subprocess.CalledProcessError):m._reload()
    assert not killed

def test_serving_age_uses_workers_instead_of_supervisor(monkeypatch):
    monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:{os.getpid()})
    assert 0<m.serving_started_at()<=time.time()


def test_a_replica_reloads_across_schema_revisions(monkeypatch, tmp_path):
    """2026-11-29: trainer's replica refused on every tick; a replica never migrates at start."""
    killed=setup(monkeypatch);samples=iter([{1,2},{3,4}]);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:next(samples))
    monkeypatch.setattr(m.subprocess,'run',lambda args,**k:SimpleNamespace(returncode=1 if args[0]=='git' else 0))
    monkeypatch.setattr(m,'db_role',lambda repo:'replica');monkeypatch.setattr(m,'verify',lambda repo,port:'abcdef123'+'0'*31)
    monkeypatch.setattr(m.time,'sleep',lambda _:None);m._reload()
    assert killed==[(os.getpid(),signal.SIGHUP)]


def test_db_role_reads_the_env_file(tmp_path):
    (tmp_path/'api').mkdir();(tmp_path/'api/env').write_text('X=1\nKURA_DB_ROLE=replica\n')
    assert m.db_role(tmp_path)=='replica'
    (tmp_path/'api/env').write_text('X=1\n');assert m.db_role(tmp_path)=='canonical'


def test_a_worker_still_on_the_old_commit_fails_the_reload(monkeypatch):
    answers=iter(['e9e67c12','5c6f0afe']*8)
    monkeypatch.setattr(m.subprocess,'check_output',lambda *a,**k:'e9e67c12'+'0'*32)
    opener=lambda *a,**k:io.BytesIO(json.dumps({'commit':next(answers)}).encode())
    with pytest.raises(RuntimeError,match='serves 5c6f0afe'):m.verify('/repo',urlopen=opener,retry_s=0)
    answers=iter(['e9e67c12']*8)
    assert m.verify('/repo',urlopen=opener).startswith('e9e67c12')


# ── kuralead 2026-11-29: canonical migrations restart the API, guarded ──────────────────────
def _versions(tmp_path, decls):
    v = tmp_path / "api/alembic/versions"; v.mkdir(parents=True)
    for rev, decl in decls.items():
        body = f'revision = "{rev}"\n'
        if decl is not m.UNDECLARED:
            body += f"REPLICA_DDL = {decl!r}\n"
        (v / f"{rev}_x.py").write_text(body)
    return tmp_path


def test_declarations_follow_the_publisher_only_contract(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": "ALTER TABLE x ADD c int", "0222": m.UNDECLARED})
    assert m.declarations(repo) == {"0220": None, "0221": "ddl", "0222": m.UNDECLARED}
    assert m.pending(m.declarations(repo), "0220", "0222") == [("0221", "ddl"), ("0222", m.UNDECLARED)]


def test_publisher_only_migrations_need_no_replica_check(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    asked = []
    assert m.replica_ready(repo, "0220", "0221", ledger=lambda r, h=None: asked.append(h), hosts=["trainer"]) is None
    assert asked == []


def test_replica_ddl_not_done_holds_the_restart(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": "ALTER TABLE x ADD c int"})
    why = m.replica_ready(repo, "0220", "0221", ledger=lambda r, h=None: "0220", hosts=["trainer"])
    assert "0221" in why and "trainer ledger 0220" in why
    assert m.replica_ready(repo, "0220", "0221", ledger=lambda r, h=None: "0221", hosts=["trainer"]) is None


def test_a_held_migration_never_restarts(tmp_path, monkeypatch):
    repo = _versions(tmp_path, {"0220": None, "0221": m.UNDECLARED})
    calls = []
    ledger = lambda r, h=None: "0220"
    with pytest.raises(m.ReplicaDDLPending):
        m.migration_restart(repo, run=lambda *a, **k: calls.append(a), sleep=lambda _: None, ledger=ledger, hosts=["trainer"])
    assert calls == []


def test_an_owner_only_migration_never_restarts_the_api(tmp_path):
    """2026-12-03 (0227): a migration that replaces kura_reconciler's functions cannot run at a plain start; a restart
    would leave the API down. The reload refuses and the old workers keep serving until the owner's upgrade."""
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    (tmp_path / "api/alembic/versions/0221_x.py").write_text(
        'revision = "0221"\nREPLICA_DDL = None\nfrom api.alembic.owner import as_owner\ndef upgrade():\n    as_owner(op, "kura_reconciler", "x")\n')
    assert m.owner_only(repo, "0220", "0221") == ["0221"]
    calls = []
    with pytest.raises(m.OwnerUpgradePending, match="0221"):
        m.migration_restart(repo, run=lambda *a, **k: calls.append(a), sleep=lambda _: None,
                            ledger=lambda r, h=None: "0220", hosts=[])
    assert calls == []
    assert m.owner_only(repo, "0221", "0221") == []


def test_the_restart_is_watched_for_5xx_and_never_rolled_back(tmp_path, monkeypatch):
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    monkeypatch.setattr(m, "verify", lambda repo, port: "a" * 40)
    calls = []
    log = 'INFO: 1.2.3.4 - "GET /api/posts HTTP/1.1" 500 Internal Server Error\n'

    def run(args, **k):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=log if args[0] == "journalctl" else "")
    with pytest.raises(RuntimeError, match="1 5xx"):
        m.migration_restart(repo, run=run, sleep=lambda _: None, ledger=lambda r, h=None: "0220", hosts=[])
    assert [a[:3] for a in calls if a[0] == "systemctl"] == [["systemctl", "--user", "restart"]]
    log = 'INFO: 1.2.3.4 - "GET /api/posts HTTP/1.1" 200 OK\n'
    assert m.migration_restart(repo, run=run, sleep=lambda _: None, ledger=lambda r, h=None: "0220",
                               hosts=[])["migrated"] == "0220->0221"


def test_state_changes_reach_the_notify_hook_once(tmp_path):
    hook = tmp_path / "notify"; hook.write_text("#!/bin/sh\n"); hook.chmod(0o755)
    sent = []
    run = lambda args, **k: sent.append(args[1])
    path = tmp_path / "s.json"
    m.record(False, "waits", path=path, state="awaiting_replica_ddl", notify=hook, run=run)
    m.record(False, "waits", path=path, state="awaiting_replica_ddl", notify=hook, run=run)
    m.record(True, "served commit = HEAD", path=path, notify=hook, run=run)
    m.record(True, "served commit = HEAD", path=path, notify=hook, run=run)
    assert len(sent) == 2 and "awaiting_replica_ddl" in sent[0] and ": ok" in sent[1]


def test_an_old_worker_that_never_drains_is_forced_out(monkeypatch):
    """2026-11-29: an MCP session held an old worker in 'Waiting for background tasks'; the
    reload timed out half old, half new. After DRAIN_S it gets force quit, then SIGKILL."""
    killed=setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+5))
    gone=set()
    monkeypatch.setattr(m,'_signal',lambda pid,sig:(killed.append((pid,sig)),sig==signal.SIGKILL and gone.add(pid)))
    def pids(*a):
        if not killed or killed==[(os.getpid(),signal.SIGHUP)] and clock[0]==0:return {1,2}
        return {3,4}|({2}-gone)
    monkeypatch.setattr(m,'_serving_worker_pids',pids);monkeypatch.setattr(m,'verify',lambda repo,port:'a'*40)
    m._reload(timeout=600)
    assert (2,signal.SIGINT) in killed and (2,signal.SIGKILL) in killed
    assert killed.index((2,signal.SIGINT))<killed.index((2,signal.SIGKILL))


def test_a_reload_left_mixed_is_reported_as_mixed(monkeypatch):
    setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+5))
    monkeypatch.setattr(m,'_signal',lambda pid,sig:None)          # nothing dies
    samples=iter([{1,2}]);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:next(samples,{2,3}))
    with pytest.raises(m.MixedWorkers):m._reload(timeout=30)


def test_a_reload_run_from_another_checkout_refuses(monkeypatch):
    setup(monkeypatch);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:{1,2})
    monkeypatch.setattr(m.subprocess,'check_output',lambda args,**k:'/elsewhere' if 'WorkingDirectory' in args else str(os.getpid()))
    with pytest.raises(RuntimeError,match='runs /elsewhere'):m._reload()


def test_workers_are_replaced_one_at_a_time_and_a_stuck_one_is_forced(monkeypatch):
    """2026-11-29 21:42: uvicorn waits for each old worker before starting the next new one. The oldest
    old worker drained for 2.6 min with one replacement up; it is forced after DRAIN_S, not left."""
    killed=setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+5))
    monkeypatch.setattr(m,'_started_ticks',lambda pid:pid)
    gone=set()
    monkeypatch.setattr(m,'_signal',lambda pid,sig:(killed.append((pid,sig)),sig==signal.SIGKILL and gone.add(pid)))
    def pids(*a):
        if clock[0]==0 and len(killed)<=1:return {1,2}
        if 1 not in gone:return {1,2,3}          # one replacement up; the oldest old worker never exits
        return {3,4}                             # then the supervisor carries on
    monkeypatch.setattr(m,'_serving_worker_pids',pids);monkeypatch.setattr(m,'verify',lambda repo,port:'a'*40)
    m._reload(timeout=600)
    assert (1,signal.SIGINT) in killed and (1,signal.SIGKILL) in killed
    assert all(pid!=2 for pid,_ in killed[1:])   # the younger one was never draining, never touched
    assert clock[0] < 120

def test_workers_behind_head_after_a_merge_mid_reload_are_reloaded_again(monkeypatch,tmp_path):
    """kuralead 2026-11-30: 1.405.0 and 1.405.1 merged back to back, 9 workers served one and 7 the next."""
    monkeypatch.setattr(m.Path,'home',lambda:tmp_path)
    calls=[]
    def fake(unit,port,timeout,since=()):
        calls.append(since)
        if len(calls)<3:raise m.BehindHead('behind',['abc1234'])
        return {'rolling_reload':True}
    monkeypatch.setattr(m,'_reload',fake)
    assert m.reload()=={'rolling_reload':True} and calls==[(),('abc1234',),('abc1234',)]
    calls.clear()
    monkeypatch.setattr(m,'_reload',lambda unit,port,timeout,since=():(calls.append(1),(_ for _ in ()).throw(m.BehindHead('behind',['x'])))[1])
    with pytest.raises(m.BehindHead):m.reload()
    assert len(calls)==3

def test_a_commit_behind_head_is_told_apart_from_a_foreign_one(monkeypatch):
    monkeypatch.setattr(m,'served_commits',lambda *a,**k:{'abc1234'})
    monkeypatch.setattr(m.time,'sleep',lambda _:None)
    monkeypatch.setattr(m.subprocess,'check_output',lambda *a,**k:'f'*40)
    monkeypatch.setattr(m.subprocess,'run',lambda args,**k:SimpleNamespace(returncode=0))
    with pytest.raises(m.BehindHead):m.verify('/repo')
    monkeypatch.setattr(m.subprocess,'run',lambda args,**k:SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError) as e:m.verify('/repo')
    assert not isinstance(e.value,m.BehindHead)

def test_a_migration_already_applied_by_hand_reloads_rolling(monkeypatch):
    """kuralead 2026-11-30: 0222 was applied by hand; the ledger at HEAD's head is a plain rolling reload, no restart."""
    killed=setup(monkeypatch);samples=iter([{1,2},{3,4}]);monkeypatch.setattr(m,'_serving_worker_pids',lambda *a:next(samples))
    monkeypatch.setattr(m.subprocess,'run',lambda args,**k:SimpleNamespace(returncode=1 if args[0]=='git' else 0))
    monkeypatch.setattr(m,'already_migrated',lambda repo:True);monkeypatch.setattr(m,'verify',lambda repo,port:'abcdef123'+'0'*31)
    monkeypatch.setattr(m.time,'sleep',lambda _:None);m._reload()
    assert killed==[(os.getpid(),signal.SIGHUP)]

def test_already_migrated_compares_the_ledger_with_heads_newest_revision():
    repo=str(Path(m.__file__).resolve().parents[1]);top=max(m.declarations(repo))
    assert m.already_migrated(repo,ledger=lambda r:top)
    assert not m.already_migrated(repo,ledger=lambda r:'%04d'%(int(top)-1))
    def broken(r):raise RuntimeError('ledger unreadable')
    assert not m.already_migrated(repo,ledger=broken)


# --- migrating beside the running workers (kuralead 2026-12-05: 0235-0238 stopped the API 4 times, 136 x 503) ---

def _compatible(repo, rev, value="True"):
    path = next((Path(repo) / "api/alembic/versions").glob(f"{rev}_*.py"))
    path.write_text(path.read_text() + f"OLD_CODE_COMPATIBLE = {value}\n")


def test_only_a_declared_true_is_compatible(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": None, "0222": None, "0223": None})
    _compatible(repo, "0221"); _compatible(repo, "0222", "False")
    assert m.incompatible(repo, "0220", "0223") == ["0222", "0223"]      # False and undeclared stop the API
    assert m.incompatible(repo, "0220", "0221") == []
    assert m.incompatible(repo, "0221", "0221") == []


def test_a_compatible_migration_runs_beside_the_workers_and_then_rolls(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    _compatible(repo, "0221")
    state = {"ledger": "0220"}
    calls = []

    def run(args, **k):
        calls.append((args, k.get("cwd")))
        state["ledger"] = "0221"
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    assert m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: state["ledger"], hosts=[], python="py") == "0220->0221"
    assert calls == [(["py", "-c", "import api.main"], str(repo)), (["py", "-m", "alembic", "upgrade", "head"], str(repo))]
    assert not [a for a, _ in calls if a[0] == "systemctl"]                  # never a restart


def test_a_failed_or_short_migration_beside_the_workers_raises(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    with pytest.raises(RuntimeError, match="failed beside"):
        m.migrate_in_place(repo, run=lambda args, **k: SimpleNamespace(returncode=0 if args[-1] == "import api.main" else 1, stderr="boom"),
                           ledger=lambda r, h=None: "0220", hosts=[], python="py")
    with pytest.raises(RuntimeError, match="not 0221"):
        m.migrate_in_place(repo, run=lambda *a, **k: SimpleNamespace(returncode=0, stderr=""),
                           ledger=lambda r, h=None: "0220", hosts=[], python="py")


def test_the_replica_and_the_owner_still_come_first(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": m.UNDECLARED})
    calls = []
    with pytest.raises(m.ReplicaDDLPending):
        m.migrate_in_place(repo, run=lambda *a, **k: calls.append(a), ledger=lambda r, h=None: "0220",
                           hosts=["trainer"], python="py")
    assert calls == []


def test_the_reload_migrates_in_place_only_when_every_revision_is_compatible(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(m, "_psql_ledger", lambda repo, host=None, run=None: "0220")
    monkeypatch.setattr(m, "declarations", lambda repo: {"0220": None, "0221": None})
    monkeypatch.setattr(m, "migrate_in_place", lambda repo, unit: seen.append("in_place") or "0220->0221")
    monkeypatch.setattr(m, "migration_restart", lambda repo, unit, port: seen.append("restart") or {"migrated": "0220->0221", "watched_s": 1})
    monkeypatch.setenv("HOME", str(tmp_path))      # the reload lock lives under ~/.local/state
    calls = {"n": 0}

    def fake_reload(unit, port, timeout, since=()):
        calls["n"] += 1
        if calls["n"] == 1:
            raise m.MigrationRequired("x")
    monkeypatch.setattr(m, "_reload", fake_reload)
    monkeypatch.setattr(m, "incompatible", lambda repo, pre, post: [])
    assert m.reload()["in_place"] is True and seen == ["in_place"] and calls["n"] == 2
    calls["n"] = 0; seen.clear()
    monkeypatch.setattr(m, "incompatible", lambda repo, pre, post: ["0221"])
    out = m.reload()
    assert seen == ["restart"] and out["stopped"] is True and out["incompatible"] == ["0221"]


def test_a_migration_declared_compatible_only_adds():
    """OLD_CODE_COMPATIBLE = True promises the code before it still runs on the new schema: no drop, rename, type
    change or new NOT NULL on an existing column (those take the stopping path)."""
    import re
    bad = re.compile(r"\b(DROP\s+(COLUMN|TABLE|VIEW|FUNCTION)|RENAME\s+(COLUMN|TO)|ALTER\s+COLUMN\s+\w+\s+(TYPE|SET\s+NOT\s+NULL))\b", re.I)
    repo = Path(m.__file__).resolve().parents[1]
    found = []
    for path in sorted((repo / "api/alembic/versions").glob("[0-9][0-9][0-9][0-9]_*.py")):
        text = path.read_text()
        if re.search(r"^OLD_CODE_COMPATIBLE\s*=\s*True\s*$", text, re.M):
            hits = [h.group(0) for h in bad.finditer(text) if "IF EXISTS" not in text[h.start():h.end() + 12] or h.group(2) != "FUNCTION"]
            hits = [h for h in hits if not h.upper().startswith("DROP FUNCTION") and not h.upper().startswith("DROP VIEW")]
            if hits:
                found.append((path.name, hits))
    assert not found, f"declared OLD_CODE_COMPATIBLE but changes what old code reads: {found}"


def test_a_replacement_that_dies_forces_no_old_worker(monkeypatch):
    """2026-12-06 00:15: the new code failed at import (NameError); uvicorn kept the old workers and aborted, but the
    reload had counted the dead new worker as a replacement and force-quit the old ones — 7 minutes with no worker."""
    killed=setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+5))
    monkeypatch.setattr(m,'_signal',lambda pid,sig:killed.append((pid,sig)))
    seq=iter([{1,2},{1,2,3}])                      # old 1 and 2; new 3 shows up once, then is gone (died)
    def pids(*a):
        try:return next(seq)
        except StopIteration:return {1,2}
    monkeypatch.setattr(m,'_serving_worker_pids',pids);monkeypatch.setattr(m,'verify',lambda repo,port:'a'*40)
    with pytest.raises(RuntimeError, match="died during the reload"):
        m._reload(timeout=600)
    assert not [k for k in killed if k[0] in (1,2) and k[1] in (signal.SIGINT,signal.SIGKILL)]



def test_new_code_that_does_not_import_is_never_signalled(monkeypatch, tmp_path):
    """2026-12-06 00:15: 1.515.0 used os without importing it — every new worker died at import. The gate imports
    api.main first; a failure stops before SIGHUP, so every old worker keeps serving."""
    killed = setup(monkeypatch)
    def run(args, **k):
        if args[-1] == "import api.main":
            return SimpleNamespace(returncode=1, stdout="", stderr="NameError: name 'os' is not defined")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(m.subprocess, "run", run)
    monkeypatch.setattr(m, "_serving_worker_pids", lambda *a: {1, 2})
    with pytest.raises(m.ImportFailed, match="NameError"):
        m._reload(timeout=600)
    assert not [k for k in killed if k[1] == signal.SIGHUP]


def test_a_concurrent_index_waits_for_no_old_snapshot_and_names_its_holder(tmp_path):
    """12-06 01:19: 0248's CREATE INDEX CONCURRENTLY waited 10 minutes behind kura-library-recovery's exported snapshot
    (held for hours by design), the reload timed out, and the holder was then terminated without looking at who it was.
    The gate looks first, names the holder, and leaves it alone."""
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    (repo / "api/alembic/versions/0221_x.py").write_text('revision = "0221"\nREPLICA_DDL = None\n'
                                                         'X = "CREATE INDEX CONCURRENTLY ix ON post (a)"\n')
    calls = []
    def run(args, **k):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    held = ["4137027 (no application_name) idle in transaction for 720s: SELECT version_num FROM kura_alembic_version"]
    with pytest.raises(m.SnapshotHeld, match="4137027"):
        m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: "0220", hosts=[], python="py",
                           snapshots=lambda r: held, held_wait_s=0)
    assert not [c for c in calls if "alembic" in c]                 # nothing migrated, nothing terminated
    seen = iter(["0220", "0221"])
    assert m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: next(seen), hosts=[], python="py",
                              snapshots=lambda r: []) == "0220->0221"


def test_a_revision_without_a_concurrent_index_never_looks_at_snapshots(tmp_path):
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    seen = iter(["0220", "0221"])
    def snapshots(r):
        raise AssertionError("looked")
    assert m.migrate_in_place(repo, run=lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
                              ledger=lambda r, h=None: next(seen), hosts=[], python="py", snapshots=snapshots) == "0220->0221"


def test_the_old_snapshot_query_looks_at_snapshots_and_collapses_whitespace():
    assert "backend_xmin IS NOT NULL" in m.OLD_SNAPSHOTS_SQL and "\\s+" in m.OLD_SNAPSHOTS_SQL



def test_an_alter_waits_for_no_long_lock_on_its_table_and_names_the_holder(tmp_path):
    """12-06 01:48: 0250's ALTER on post_tag_audit timed out 30 times behind the library backup, which keeps
    AccessShareLock on every table for hours. The gate names the holder and touches nothing."""
    repo = _versions(tmp_path, {"0220": None, "0221": None})
    (repo / "api/alembic/versions/0221_x.py").write_text('revision = "0221"\nREPLICA_DDL = None\n'
                                                         'A = "ALTER TABLE public.post_tag_audit DROP CONSTRAINT c"\n')
    assert m.altered_tables(repo, "0220", "0221") == ["post_tag_audit"]
    calls, asked = [], []
    def run(args, **k):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    def holders(r, tables):
        asked.append(tables)
        return ["63095 kura-library-recovery idle in transaction for 870s holds post_tag_audit"]
    with pytest.raises(m.SnapshotHeld, match="kura-library-recovery"):
        m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: "0220", hosts=[], python="py", lock_holders=holders,
                           held_wait_s=0)
    assert asked == [["post_tag_audit"]] and not [c for c in calls if "alembic" in c]
    seen = iter(["0220", "0221"])
    assert m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: next(seen), hosts=[], python="py",
                              lock_holders=lambda r, t: []) == "0220->0221"


def test_a_held_lock_is_waited_for_and_the_reload_goes_on_by_itself(tmp_path, capsys):
    """#419 (the lead 12-06 20:4x): a reconciler's 115 s transaction held tagger_gt_label; the reload stopped and a person
    reloaded by hand after it ended. Now it waits (bounded) and continues; a holder that outlasts the wait still refuses."""
    repo = _versions(tmp_path, {"0280": None, "0281": None})
    (repo / "api/alembic/versions/0281_x.py").write_text('revision = "0281"\nREPLICA_DDL = None\n'
                                                         'A = "ALTER TABLE public.tagger_gt_label ADD COLUMN x int"\n')
    calls, slept = [], []
    def run(args, **k):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    answers = iter([["77 kura-lora-reconciler idle in transaction for 115s holds tagger_gt_label"]] * 3 + [[]])
    seen = iter(["0280", "0281"])
    assert m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: next(seen), hosts=[], python="py",
                              lock_holders=lambda r, t: next(answers), held_wait_s=600, sleep=slept.append) == "0280->0281"
    assert slept == [m.HELD_POLL_S] * 3 and [c for c in calls if "alembic" in c]
    err = capsys.readouterr().err
    assert "waiting up to 600s" in err and "kura-lora-reconciler" in err and "released after 30s" in err
    slept.clear()
    with pytest.raises(m.SnapshotHeld, match="outlasted the wait \\(30s\\)"):
        m.migrate_in_place(repo, run=run, ledger=lambda r, h=None: "0280", hosts=[], python="py",
                           lock_holders=lambda r, t: ["77 never ends"], held_wait_s=30, sleep=slept.append)
    assert slept == [m.HELD_POLL_S] * 3


def _repo(tmp_path, name):
    r = tmp_path / name
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", name], check=True)
    return r


def test_a_wait_is_told_once_across_new_commits_then_reminded_every_two_hours(tmp_path, monkeypatch):
    """The lead 12-06: awaiting_owner_upgrade came four times, once per checkout-pull tick, each on a new commit."""
    hook = tmp_path / "notify"; hook.write_text("#!/bin/sh\n"); hook.chmod(0o755)
    sent = []
    run = lambda args, **k: sent.append(args[1])
    path, clock = tmp_path / "s.json", [1_000_000]
    monkeypatch.setattr(m.time, "time", lambda: clock[0])
    a, b = _repo(tmp_path, "a"), _repo(tmp_path, "b")
    wait = "0267 replace objects owned by another role: the owner runs ops/install/database.py upgrade"
    for repo in (a, b, a, b):                     # new commits, same wait
        m.record(False, wait, repo=repo, path=path, state="awaiting_owner_upgrade", notify=hook, run=run)
        clock[0] += 600
    assert len(sent) == 1
    clock[0] += 2 * 3600
    m.record(False, wait, repo=b, path=path, state="awaiting_owner_upgrade", notify=hook, run=run)
    m.record(False, wait, repo=b, path=path, state="awaiting_owner_upgrade", notify=hook, run=run)
    assert len(sent) == 2 and sent[1].startswith("kura-api on") and "still awaiting_owner_upgrade" in sent[1]
    m.record(False, wait + "; 0268 too", repo=b, path=path, state="awaiting_owner_upgrade", notify=hook, run=run)
    m.record(True, "served commit = HEAD", repo=b, path=path, notify=hook, run=run)
    assert len(sent) == 4 and "0268" in sent[2] and ": ok" in sent[3]


def test_a_wait_recorded_before_the_reminders_is_reminded_too(tmp_path, monkeypatch):
    hook = tmp_path / "notify"; hook.write_text("#!/bin/sh\n"); hook.chmod(0o755)
    sent = []
    run = lambda args, **k: sent.append(args[1])
    path, clock = tmp_path / "s.json", [1_000_000]
    monkeypatch.setattr(m.time, "time", lambda: clock[0])
    a = _repo(tmp_path, "a")
    head = subprocess.run(["git", "-C", str(a), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    path.write_text(json.dumps({"schema": "kura-api-serving/1", "at": clock[0], "head": head, "ok": False,
                                "state": "awaiting_owner_upgrade", "detail": "w"}))       # no notified_at / since
    for _ in range(13):                           # every 10 minutes for 2 h 10 min
        clock[0] += 600
        m.record(False, "w", repo=a, path=path, state="awaiting_owner_upgrade", notify=hook, run=run)
    assert len(sent) == 1 and "still awaiting_owner_upgrade" in sent[0]


def _odd(*a):
    raise RuntimeError('unrecognised holder topology on the attested port: masters=[9] spawn_workers=[1, 3] unclassified=[7]')


def test_a_holder_that_lives_a_moment_during_the_roll_is_looked_at_again(monkeypatch):
    """kura #430 (12-06 21:30): a moment's unclassified socket holder mid-roll failed the reload while uvicorn finished
    the roll by itself. A refusal that clears is ridden out; the reload ends on the new workers."""
    killed=setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+s))
    samples=iter([{1,2},{1,2},'odd','odd',{2,3},{3,4}])
    def pids(*a):
        x=next(samples)
        return _odd() if x=='odd' else x
    monkeypatch.setattr(m,'_serving_worker_pids',pids);monkeypatch.setattr(m,'verify',lambda repo,port:'a'*40)
    m._reload()
    assert killed==[(os.getpid(),signal.SIGHUP)]


def test_a_topology_that_stays_unrecognised_still_fails(monkeypatch):
    killed=setup(monkeypatch);clock=[0.0]
    monkeypatch.setattr(m.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(m.time,'sleep',lambda s:clock.__setitem__(0,clock[0]+s))
    first=[True]
    def pids(*a):
        if first[0]:
            first[0]=False;return {1,2}
        return _odd()
    monkeypatch.setattr(m,'_serving_worker_pids',pids)
    with pytest.raises(RuntimeError,match='unrecognised holder topology'):
        m._reload()
    assert clock[0]>=m.TOPOLOGY_GRACE_S


def test_the_thumbnail_workers_are_reloaded_after_the_api_only_when_running():
    # #432: kura-thumb runs the same code; reloaded (never restarted) after the API, and skipped where it does not run
    calls = []

    def run(active):
        def go(cmd, **_):
            calls.append(cmd[2:])
            return SimpleNamespace(returncode=0 if (cmd[2] != 'is-active' or active) else 3, stderr='')
        return go

    assert m.reload_thumbnails(run=run(True)) is True
    assert calls == [['is-active', '--quiet', 'kura-thumb.service'], ['reload', 'kura-thumb.service']]
    calls.clear()
    assert m.reload_thumbnails(run=run(False)) is False
    assert calls == [['is-active', '--quiet', 'kura-thumb.service']]


def test_the_machine_workers_roll_in_the_same_run_right_after_the_api(monkeypatch, tmp_path):
    # #579: one reload rolls 8001 then 8003; not running, only 8001
    monkeypatch.setenv('HOME', str(tmp_path))
    rolled = []
    monkeypatch.setattr(m, '_reload', lambda unit, port, timeout, since=(): rolled.append((unit, port)) or 'ok')
    monkeypatch.setattr(m, 'machine_running', lambda run=None: True)
    assert m.reload() == 'ok'
    assert rolled == [('kura-api.service', 8001), ('kura-api-machine.service', 8003)]
    rolled.clear()
    monkeypatch.setattr(m, 'machine_running', lambda run=None: False)
    m.reload()
    assert rolled == [('kura-api.service', 8001)]


def test_a_stopping_migration_stops_the_machine_workers_first_and_starts_them_after():
    calls = []
    run = lambda cmd, **_: calls.append(cmd[2:]) or SimpleNamespace(returncode=0)
    result = m.machine_stopped_for(lambda: calls.append(['migrate']) or {'migrated': '1->2'}, run=run,
                                   running=lambda: True, wait=lambda: calls.append(['serving 8003']))
    assert result == {'migrated': '1->2'}
    assert calls == [['stop', 'kura-api-machine.service'], ['migrate'], ['start', 'kura-api-machine.service'], ['serving 8003']]
    calls.clear()
    m.machine_stopped_for(lambda: calls.append(['migrate']), run=run, running=lambda: False, wait=lambda: None)
    assert calls == [['migrate']]


def test_the_machine_workers_are_started_again_even_when_the_migration_fails():
    calls = []
    run = lambda cmd, **_: calls.append(cmd[2]) or SimpleNamespace(returncode=0)

    def failing():
        raise RuntimeError('5xx after the migration restart')
    with pytest.raises(RuntimeError):
        m.machine_stopped_for(failing, run=run, running=lambda: True, wait=lambda: None)
    assert calls == ['stop', 'start']
