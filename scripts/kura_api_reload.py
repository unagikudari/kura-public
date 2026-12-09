#!/usr/bin/env python3
"""Warm-worker API reload. Refuse unsupported runtimes; never fall back to stop/start."""
import argparse,fcntl,json,os,re,shlex,signal,subprocess,sys,time,urllib.request
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.media_replication_gate import _serving_worker_pids

def serving_started_at(unit='kura-api.service',port=8001):
    pids=_serving_worker_pids(unit,port)
    if not pids:return 0
    boot=int(next(l.split()[1] for l in Path('/proc/stat').read_text().splitlines() if l.startswith('btime ')))
    ticks=os.sysconf('SC_CLK_TCK')
    return int(min(boot+int(Path(f'/proc/{pid}/stat').read_text().rsplit(') ',1)[1].split()[19])/ticks for pid in pids))
DRAIN_S=60     # an old worker's time to finish its requests once its replacement serves
FORCE_S=10     # then uvicorn's force quit, then SIGKILL
TOPOLOGY_GRACE_S=30   # a holder the gate cannot name, during the roll: looked at again for this long before failing
class BehindHead(RuntimeError):
    """Workers serve commits that are ancestors of HEAD: a merge landed during the reload. Reloaded again."""
    def __init__(self,msg,stale):
        super().__init__(msg);self.stale=stale
class MixedWorkers(RuntimeError):
    """Old and new code both serving after the reload's time: never left silently."""
def _started_ticks(pid):
    try:return int(Path(f'/proc/{pid}/stat').read_text().rsplit(') ',1)[1].split()[19])
    except (OSError,IndexError,ValueError):return 0
def _signal(pid,sig):
    try:os.kill(pid,sig)
    except ProcessLookupError:pass
class MigrationRequired(RuntimeError):
    """New revisions on the canonical node: a rolling reload would migrate from every worker."""
class ReplicaDDLPending(RuntimeError):
    """A revision needs replica DDL that the replica's ledger does not show as done yet."""
class OwnerUpgradePending(RuntimeError):
    """A revision replaces objects the runtime role does not own (api/alembic/owner.py as_owner): only the owner's
    privileged upgrade (ops/install/database.py upgrade, sudo) can apply it. A restart would start the API into a
    migration it cannot run and leave it down (2026-12-03, 0227), so the old workers keep serving instead."""
def owner_only(repo,pre,post):
    """Pending revisions whose migration runs DDL as another owner (as_owner)."""
    out=[]
    for path in sorted((Path(repo)/'api/alembic/versions').glob('[0-9][0-9][0-9][0-9]_*.py')):
        rev=path.name[:4]
        if int(pre)<int(rev)<=int(post) and 'as_owner(' in path.read_text():out.append(rev)
    return out
UNDECLARED='undeclared'
def declarations(repo):
    """{revision: None | 'ddl' | UNDECLARED} from api/alembic/versions, read without importing alembic.

    The contract is api/replica_propagation.py's: only an explicit REPLICA_DDL = None is
    publisher-only; a DDL string or a missing declaration needs the replica first."""
    import ast
    out={}
    for path in sorted((Path(repo)/'api/alembic/versions').glob('[0-9][0-9][0-9][0-9]_*.py')):
        rev,decl=None,UNDECLARED
        for node in ast.parse(path.read_text()).body:
            if isinstance(node,(ast.Assign,ast.AnnAssign)):
                targets=node.targets if isinstance(node,ast.Assign) else [node.target]
                names={t.id for t in targets if isinstance(t,ast.Name)}
                if 'revision' in names and isinstance(node.value,ast.Constant):rev=str(node.value.value)
                if 'REPLICA_DDL' in names:
                    decl=None if isinstance(node.value,ast.Constant) and node.value.value is None else 'ddl'
        if rev and re.fullmatch('[0-9]{4}',rev):out[rev]=decl
    return out
COMPATIBLE='OLD_CODE_COMPATIBLE'
def incompatible(repo,pre,post):
    """Pending revisions (pre, post] that do not declare OLD_CODE_COMPATIBLE = True: the code before them may break on
    the new schema (a dropped or renamed column, a changed type), so the API stops for them. Undeclared counts as
    incompatible — the safe side (kuralead 2026-12-05)."""
    import ast
    out=[]
    for path in sorted((Path(repo)/'api/alembic/versions').glob('[0-9][0-9][0-9][0-9]_*.py')):
        rev,ok=None,False
        for node in ast.parse(path.read_text()).body:
            if isinstance(node,(ast.Assign,ast.AnnAssign)):
                targets=node.targets if isinstance(node,ast.Assign) else [node.target]
                names={t.id for t in targets if isinstance(t,ast.Name)}
                if 'revision' in names and isinstance(node.value,ast.Constant):rev=str(node.value.value)
                if COMPATIBLE in names:ok=isinstance(node.value,ast.Constant) and node.value.value is True
        if rev and pre<rev<=post and not ok:out.append(rev)
    return out
def _env(repo):
    """The unit's environment (EnvironmentFile=api/env) for a process run beside it."""
    env=dict(os.environ)
    try:
        for line in (Path(repo)/'api/env').read_text().splitlines():
            line=line.strip()
            if line and not line.startswith('#') and '=' in line:
                k,v=line.split('=',1);env[k.strip()]=v.strip().strip('"\'')
    except OSError:
        pass
    return env
class ImportFailed(RuntimeError):
    """The new code does not import: no worker was signalled, every old worker keeps serving."""


def import_gate(repo,runtime,*,run=None):
    """kuralead 2026-12-06 (the 00:15 outage: 1.515.0's api/db/session.py used os without importing it; every new
    worker died at import): before any SIGHUP, import api.main with the unit's own runtime and environment. A failure
    stops the reload here — nothing is signalled."""
    env=_env(repo);env['KURA_DB_ROLE']='rehearsal'   # import only: no boot hooks, no migration
    result=(run or subprocess.run)([runtime,'-c','import api.main'],cwd=str(repo),env=env,capture_output=True,text=True,timeout=180)
    if result.returncode!=0:
        tail=(result.stderr or '').strip().splitlines()[-1:] or ['']
        raise ImportFailed(f'the new code does not import ({tail[0][:300]}); no worker signalled, old workers left serving')


class SnapshotHeld(RuntimeError):
    """A pending revision builds an index CONCURRENTLY and another session holds an old snapshot: the build would wait
    for it (12-06 01:19: kura-library-recovery holds an exported snapshot for hours; 0248 waited 10 minutes and timed out)."""


OLD_SNAPSHOT_S=60
# the lead 12-06 (#419): a reload stopped on SnapshotHeld waited for a person while the holder (a reconciler's 115 s
# transaction on tagger_gt_label) ended by itself. It waits for the holder instead, polling, up to this many seconds,
# and only then refuses as before.
HELD_WAIT_S=int(os.environ.get('KURA_RELOAD_HELD_WAIT_S','600'))
HELD_POLL_S=10


def _wait_released(check,what,wait_s,sleep):
    """check() → the holders now ([] when none). Wait up to wait_s for them to end; the holders still there, or []."""
    held=check()
    waited=0
    if held and wait_s>0:
        print(f'kura-api-reload: {what}; waiting up to {wait_s}s for: {"; ".join(held)[:300]}',file=sys.stderr,flush=True)
    while held and waited<wait_s:
        sleep(HELD_POLL_S);waited+=HELD_POLL_S
        held=check()
    if waited and not held:print(f'kura-api-reload: released after {waited}s — continuing',file=sys.stderr,flush=True)
    return held


def concurrent_index_revisions(repo,pre,post):
    """Pending revisions whose file builds or drops an index CONCURRENTLY."""
    out=[]
    for rev,_ in pending(declarations(repo),pre,post):
        for f in sorted((Path(repo)/'api/alembic/versions').glob(f'{rev}_*.py')):
            if 'CONCURRENTLY' in f.read_text():out.append(rev);break
    return out


def _local_sql(repo,sql,run=subprocess.run):
    """Rows of `sql` on this node's DB (as api/env's user; the ledger line remote_command adds is dropped)."""
    from api.replica_propagation import remote_command
    cmd=remote_command(sql).replace('cd ~/kura','cd '+shlex.quote(str(repo)),1)
    out=run(['bash','-c',cmd],capture_output=True,text=True,timeout=60)
    if out.returncode:raise RuntimeError(f'query failed on this node: {(out.stderr or "").strip()[-200:]}')
    return (out.stdout or '').strip().splitlines()[:-1]


OLD_SNAPSHOTS_SQL=("SELECT pid||' '||coalesce(nullif(application_name,''),'(no application_name)')||' '||state||' for '||"
                   "(extract(epoch FROM now()-xact_start))::int||'s: '||left(regexp_replace(query,'\\s+',' ','g'),80) "
                   "FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid() "
                   "AND datname=current_database() AND (backend_xmin IS NOT NULL OR backend_xid IS NOT NULL) "
                   f"AND xact_start < now()-interval '{OLD_SNAPSHOT_S} seconds' ORDER BY xact_start")


def old_snapshots(repo,run=subprocess.run):
    return _local_sql(repo,OLD_SNAPSHOTS_SQL,run)


ALTERED=re.compile(r'ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?:public\.)?"?([a-z_][a-z0-9_]*)"?',re.I)


def altered_tables(repo,pre,post):
    """Tables the pending revisions ALTER (each needs a lock no long transaction may hold)."""
    out=set()
    for rev,_ in pending(declarations(repo),pre,post):
        for f in sorted((Path(repo)/'api/alembic/versions').glob(f'{rev}_*.py')):
            out|={t.lower() for t in ALTERED.findall(f.read_text())}
    return sorted(out)


def old_lock_holders(repo,tables,run=subprocess.run):
    """Sessions in a transaction older than OLD_SNAPSHOT_S holding any lock on one of `tables` (12-06 01:48: the
    library backup counts every table inside its snapshot transaction and keeps AccessShareLock for hours; 0250's
    ALTER on post_tag_audit timed out 30 times behind it)."""
    names=','.join("'"+t.replace("'","")+"'" for t in tables)
    return _local_sql(repo,
        "SELECT DISTINCT a.pid||' '||coalesce(nullif(a.application_name,''),'(no application_name)')||' '||a.state||' for '||"
        "(extract(epoch FROM now()-a.xact_start))::int||'s holds '||c.relname "
        "FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid JOIN pg_class c ON c.oid=l.relation "
        f"WHERE l.granted AND a.pid<>pg_backend_pid() AND c.relname IN ({names}) "
        f"AND a.xact_start < now()-interval '{OLD_SNAPSHOT_S} seconds'",run)


def _cancel_concurrent_builds(repo,since,run=subprocess.run):
    """After a timed-out alembic: cancel the index builds it left waiting, name the indexes left INVALID."""
    try:
        _local_sql(repo,"SELECT pg_cancel_backend(pid) FROM pg_stat_activity WHERE pid<>pg_backend_pid() "
                        "AND usename=current_user AND query ILIKE '%INDEX CONCURRENTLY%' "
                        f"AND query_start >= to_timestamp({since:.3f})",run)
        return _local_sql(repo,"SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid "
                               "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND NOT i.indisvalid",run)
    except Exception as exc:  # noqa: BLE001 - the timeout is reported either way
        return [f'(could not check: {exc})']


def migrate_in_place(repo,unit='kura-api.service',*,run=subprocess.run,ledger=None,hosts=None,python=None,snapshots=None,lock_holders=None,
                     held_wait_s=None,sleep=time.sleep):
    """kuralead 2026-12-05 (owner: a reload drops neither images nor lists): when every pending revision declares that
    the old code still works on the new schema, run `alembic upgrade head` from a separate process while the old
    workers keep serving, then let the caller roll the workers as usual. The same checks as a restart come first
    (replica ledger, owner-only DDL). Returns 'pre->post'."""
    ledger=ledger or _psql_ledger
    pre=ledger(repo)
    post=max(declarations(repo))
    if pre==post:return f'{pre}->{post}'
    why=replica_ready(repo,pre,post,ledger=ledger,hosts=hosts)
    if why:raise ReplicaDDLPending(why)
    owned=owner_only(repo,pre,post)
    if owned:raise OwnerUpgradePending(f'{",".join(owned)} replace objects owned by another role: the owner runs '
                                       'ops/install/database.py upgrade (sudo), then this reload')
    if python is None:
        parent=int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip())
        python=Path('/proc',str(parent),'cmdline').read_bytes().split(b'\0')[0].decode()
    import_gate(repo,python,run=run)   # the new code imports before anything migrates
    concurrent=concurrent_index_revisions(repo,pre,post)
    if concurrent:
        wait_s=HELD_WAIT_S if held_wait_s is None else held_wait_s
        held=_wait_released(lambda:(snapshots or old_snapshots)(repo),f'{",".join(concurrent)} build an index CONCURRENTLY',
                            wait_s,sleep)
        if held:raise SnapshotHeld(f'{",".join(concurrent)} build an index CONCURRENTLY, which waits for every older '
                                   f'snapshot; held now: {"; ".join(held)[:600]} — it outlasted the wait ({HELD_WAIT_S if held_wait_s is None else held_wait_s}s); reload once it ends')
    altered=altered_tables(repo,pre,post)
    if altered:
        wait_s=HELD_WAIT_S if held_wait_s is None else held_wait_s
        held=_wait_released(lambda:(lock_holders or old_lock_holders)(repo,altered),f'{",".join(altered)} are altered',
                            wait_s,sleep)
        if held:raise SnapshotHeld(f'{",".join(altered)} are altered, and a long transaction holds a lock on them: '
                                   f'{"; ".join(held)[:600]} — the ALTER would only time out; it outlasted the wait ({HELD_WAIT_S if held_wait_s is None else held_wait_s}s); reload once it ends')
    started=time.time()
    try:
        result=run([python,'-m','alembic','upgrade','head'],cwd=str(repo),env=_env(repo),capture_output=True,text=True,timeout=600)
    except subprocess.TimeoutExpired:
        invalid=_cancel_concurrent_builds(repo,started) if concurrent else []
        raise RuntimeError(f'alembic upgrade head timed out beside the running API ({pre}->{post}); its index builds were '
                           f'cancelled; invalid indexes now: {", ".join(invalid) or "none"}') from None
    if result.returncode!=0:
        raise RuntimeError(f'alembic upgrade head failed beside the running API ({pre}->{post}): {(result.stderr or "")[-300:]}')
    now=ledger(repo)
    if now!=post:raise RuntimeError(f'after alembic upgrade the ledger is {now}, not {post}')
    return f'{pre}->{post}'
def pending(decls,pre,post):
    return [(r,d) for r,d in sorted(decls.items()) if int(pre)<int(r)<=int(post)]
def _psql_ledger(repo,host=None,run=subprocess.run):
    """kura_alembic_version on this node's DB, or on a replica over ssh."""
    from api.replica_propagation import remote_command
    cmd=remote_command('SELECT 1')
    args=['bash','-c',cmd.replace('cd ~/kura','cd '+shlex.quote(str(repo)),1)] if host is None else ['ssh','-n','-o','BatchMode=yes','-o','ConnectTimeout=10',host,cmd]
    out=run(args,capture_output=True,text=True,timeout=60)
    lines=(out.stdout or '').strip().splitlines()
    if out.returncode or not lines or not re.fullmatch('[0-9]{4}',lines[-1]):
        raise RuntimeError(f'ledger unreadable on {host or "this node"}: {(out.stderr or out.stdout or "").strip()[-200:]}')
    return lines[-1]
def replica_ready(repo,pre,post,*,ledger=_psql_ledger,hosts=None):
    """None when the range may be applied here; else why not (runbook: replica DDL, its ledger, then primary)."""
    from api.replica_propagation import replica_hosts
    needs=[r for r,d in pending(declarations(repo),pre,post) if d is not None]
    if not needs:return None
    waiting=[]
    for host in (replica_hosts() if hosts is None else hosts):
        try:at=ledger(repo,host)
        except Exception as exc:waiting.append(f'{host}: {exc}');continue
        if at!=post:waiting.append(f'{host} ledger {at}')
    if waiting:return f'revisions {",".join(needs)} need replica DDL first ({RUNBOOK}); not done: {"; ".join(waiting)}'
    return None
RUNBOOK='docs/notes/replica-ddl-propagation.md'
WATCH_S=300
def five_xx_since(unit,since,run=subprocess.run):
    """Requests answered 5xx in the unit's log since `since` (uvicorn access lines)."""
    out=run(['journalctl','--user','-u',unit,'--since',since,'--no-pager','-o','cat'],capture_output=True,text=True,timeout=60).stdout
    return [l for l in out.splitlines() if re.search(r'HTTP/[0-9.]+" 5[0-9][0-9]',l)]
def migration_restart(repo,unit='kura-api.service',port=8001,*,run=subprocess.run,sleep=time.sleep,
                      ledger=_psql_ledger,hosts=None,watch_s=WATCH_S,ready_s=300):
    """kuralead 2026-11-29: the canonical API restarts for its migrations (its lifespan runs
    alembic upgrade once), only when the replica is ready, and is then watched. Never rolled
    back: a migration cannot be undone."""
    pre=ledger(repo)
    post=max(declarations(repo))
    if pre==post:raise RuntimeError(f'ledger already at {post} but the served code is older; not a migration')
    why=replica_ready(repo,pre,post,ledger=ledger,hosts=hosts)
    if why:raise ReplicaDDLPending(why)
    owned=owner_only(repo,pre,post)
    if owned:raise OwnerUpgradePending(f'{",".join(owned)} replace objects owned by another role: the owner runs '
                                       'ops/install/database.py upgrade (sudo), then this reload')
    since=time.strftime('%Y-%m-%d %H:%M:%S')
    # The start hook (scripts/api_start_notice.py) reports this start as planned, with its reason.
    marker=Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'kura'/'api-planned-start.json'
    marker.parent.mkdir(parents=True,exist_ok=True);marker.write_text(json.dumps({'at':int(time.time()),'why':f'migration {pre}->{post} (kura_api_reload.py)'}))
    run(['systemctl','--user','restart',unit],check=True,timeout=ready_s)
    deadline=time.monotonic()+ready_s
    while True:
        try:head=verify(repo,port);break
        except Exception:
            if time.monotonic()>deadline:raise
            sleep(2)
    sleep(watch_s)
    errors=five_xx_since(unit,since,run=run)
    if errors:raise RuntimeError(f'{len(errors)} 5xx in {watch_s}s after the migration restart ({pre}->{post}): {errors[-1][-160:]}')
    return {'migrated':f'{pre}->{post}','commit':head[:8],'five_xx':0,'watched_s':watch_s}
def already_migrated(repo,ledger=None):
    """The DB ledger already stands at HEAD's newest revision: the migration was applied by hand
    (primary-cc-2 2026-11-30, 0222), so new workers' start-up alembic upgrade is a no-op and a rolling
    reload is safe. Unreadable ledger = not migrated (the coordinated path decides)."""
    try:return (ledger or (lambda r:_psql_ledger(r,run=subprocess.run)))(repo)==max(declarations(repo))
    except Exception:return False
def db_role(repo):
    """KURA_DB_ROLE from the api/env the unit reads (unset = canonical, as in api/main.py)."""
    try:
        for line in (Path(repo)/'api/env').read_text().splitlines():
            if line.strip().startswith('KURA_DB_ROLE='):
                return line.split('=',1)[1].strip().strip('"\'').lower() or 'canonical'
    except OSError:
        pass
    return 'canonical'
def served_commits(port=8001,samples=8,urlopen=None):
    """/api/build commits answered by the workers (several requests: each may reach another worker)."""
    urlopen=urlopen or urllib.request.urlopen
    seen=set()
    for _ in range(samples):
        with urlopen(f'http://127.0.0.1:{port}/api/build',timeout=5) as response:seen.add(json.load(response)['commit'])
    return seen
def verify(repo,port=8001,urlopen=None,retry_s=5):
    """Every answering worker serves HEAD — otherwise the reload did not deploy (2026-11-29)."""
    # HEAD is read at the check, and once more after a pause on a mismatch: the checkout can move
    # during a reload (kuralead 2026-11-29), and workers spawned after the move serve the newer one.
    for attempt in range(2):
        head=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
        seen=served_commits(port,urlopen=urlopen)
        stale=sorted(c for c in seen if not head.startswith(c))
        if not stale:return head
        if attempt==0:time.sleep(retry_s)
    msg=f'kura-api serves {",".join(stale)} after the reload, HEAD is {head[:8]}'
    if all(subprocess.run(['git','-C',str(repo),'merge-base','--is-ancestor',c,head]).returncode==0 for c in stale):
        raise BehindHead(msg,stale)
    raise RuntimeError(msg)
def _reload(unit='kura-api.service',port=8001,timeout=420,since=()):
    parent=int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip())
    old=_serving_worker_pids(unit,port)
    if len(old)<2:raise RuntimeError('At least two serving workers are required; no restart fallback')
    runtime=Path('/proc',str(parent),'cmdline').read_bytes().split(b'\0')[0].decode()
    # Check the exact runtime supervising this service, not the caller's venv.
    code="import inspect;from uvicorn.supervisors.multiprocess import Multiprocess; s=inspect.getsource(Multiprocess.restart_all);assert 'wait_until_ready' in s and s.index('wait_until_ready')<s.index('old_process.terminate')"
    subprocess.run([runtime,'-c',code],check=True,capture_output=True,timeout=10)
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/build',timeout=15) as response:previous=json.load(response)['commit']
    if not re.fullmatch('[0-9a-f]{7,40}',previous):raise RuntimeError('Unknown running API revision')
    repo=Path(__file__).resolve().parents[1]
    # The checkout this script compares against must be the one the unit runs (2026-11-29: run
    # from a worktree, it judged the API by the worktree's HEAD and reported a false failure).
    workdir=subprocess.check_output(['systemctl','--user','show',unit,'-p','WorkingDirectory','--value'],text=True).strip()
    if workdir and Path(os.path.expanduser(workdir)).resolve()!=repo.resolve():
        raise RuntimeError(f'run from {repo}, but {unit} runs {workdir}: use that checkout\'s script')
    # A replica or rehearsal API never migrates (api/main.py _DB_ROLE), so new revisions change
    # nothing at its start: only the canonical node needs the coordinated migration. 2026-11-29:
    # trainer's replica refused here on every tick and served 1.360.61 for two days.
    if db_role(repo)=='canonical' and any(subprocess.run(['git','-C',str(repo),'diff','--quiet',c,'HEAD','--','api/alembic/versions']).returncode
                                          for c in {previous,*since}) \
            and not already_migrated(repo):
        raise MigrationRequired('Schema revisions changed: coordinated migration required, no rolling reload fallback')
    import_gate(repo,runtime)   # 12-06: never signal a worker for code that cannot even import
    os.kill(parent,signal.SIGHUP)
    deadline=time.monotonic()+timeout
    forced={};draining={};seen_new=set();odd_since=None
    old_by_age=sorted(old,key=_started_ticks)
    while time.monotonic()<deadline:
        if int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip())!=parent:
            raise RuntimeError('Supervisor changed during reload')
        try:
            current=_serving_worker_pids(unit,port)
        except RuntimeError as exc:
            # 12-06 21:30 (kura #430): mid-roll, a process that lived a moment (unclassified 1544267, next to a worker
            # still starting) held the listening socket; the gate refused that sample and the reload failed while
            # uvicorn finished the roll by itself 14 s later. A refusal during the roll is looked at again; one that
            # lasts TOPOLOGY_GRACE_S is real and fails as before.
            if 'unrecognised holder topology' not in str(exc):
                raise
            odd_since=odd_since or time.monotonic()
            if time.monotonic()-odd_since>=TOPOLOGY_GRACE_S:
                raise
            time.sleep(.25);continue
        odd_since=None
        if len(current)==len(old) and not current.intersection(old):
            head=verify(repo,port)
            out={'rolling_reload':True,'workers':len(current),'commit':head[:8]}
            if forced:out['forced_old_workers']=sorted(forced)
            print(json.dumps(out));return
        live_new=current-old
        if seen_new-live_new:
            # 12-06 00:15: a new worker died at import (NameError); uvicorn kept the old ones and aborted, but this
            # loop had already counted the dead one as a replacement and force-quit the old workers one by one —
            # 7 minutes with no worker at all. A replacement that is gone means the new code does not start:
            # stop here and leave every old worker alone.
            raise RuntimeError(f'new worker(s) {sorted(seen_new-live_new)} died during the reload; '
                               'old workers left serving, nothing forced')
        seen_new|=live_new
        # uvicorn's restart_all replaces workers ONE AT A TIME: it starts a new worker, waits
        # until it is ready, terminates the oldest old one and waits for it to exit before the
        # next (2026-11-29 21:42: one old worker took 2.6 min to drain, its replacements 2–4 were
        # not started yet, and the reload timed out mixed). So the k-th oldest old worker is
        # draining once k replacements exist; each draining worker gets DRAIN_S, then uvicorn's
        # second signal (force quit), then SIGKILL. What held it: POST /api/acquisition/upload
        # requests over 60 s (api/inflight.py).
        for rank,pid in enumerate(old_by_age,1):
            if pid not in current or len(live_new)<rank:   # only replacements that are alive now count
                continue
            draining.setdefault(pid,time.monotonic())
            if time.monotonic()-draining[pid]>=DRAIN_S and pid not in forced:
                _signal(pid,signal.SIGINT);forced[pid]=time.monotonic()
            elif pid in forced and time.monotonic()-forced[pid]>=FORCE_S:
                _signal(pid,signal.SIGKILL)
        time.sleep(.25)
    current=_serving_worker_pids(unit,port)
    if current&old and current-old:
        raise MixedWorkers(f'reload timed out with {len(current&old)} old and {len(current-old)} new workers serving')
    raise RuntimeError('Reload did not finish; warm handoff keeps existing workers on startup failure')
def reload(unit='kura-api.service',port=8001,timeout=420):   # 4 workers x (DRAIN_S + FORCE_S), one at a time
    root=Path.home()/'.local/state/kura-api-reload';root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (root/'reload.lock').open('a') as lock:
        # Another reload in progress is waited for, not a failure (primary 19:20 2026-11-29: the tick
        # that lost the lock left the API on the old commit and said nothing more).
        deadline=time.monotonic()+timeout
        while True:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>deadline:raise
                time.sleep(1)
        try:
            # kuralead 2026-11-30: two merges in a row (1.405.0, then 1.405.1) left 9 workers on one commit and 7
            # on the next. When what the workers serve is behind HEAD, the lock is kept and the reload runs again
            # (at most twice more), so no path ends mixed.
            since=()
            for attempt in range(3):
                try:
                    result=_reload(unit,port,timeout,since=since)
                    roll_machine(timeout,since)
                    return result
                except BehindHead as exc:
                    if attempt==2:raise
                    since=tuple(exc.stale)
        except MigrationRequired:
            repo=Path(__file__).resolve().parents[1]
            pre,post=_psql_ledger(repo),max(declarations(repo))
            blocking=incompatible(repo,pre,post)
            if not blocking:
                # every pending revision keeps the old code working: migrate beside the old workers, then roll
                migrated=migrate_in_place(repo,unit)
                _reload(unit,port,timeout)
                roll_machine(timeout)
                result={'migrated':migrated,'in_place':True,'stopped':False}
                print(json.dumps(result));return result
            print(f'kura-api STOPS for migration {pre}->{post}: {",".join(blocking)} not declared OLD_CODE_COMPATIBLE',
                  file=sys.stderr)
            result=machine_stopped_for(lambda:migration_restart(repo,unit,port))
            result.update({'stopped':True,'incompatible':blocking})
            print(json.dumps(result));return result
MACHINE=('kura-api-machine.service',8003)   # every caller but a person's screen (docs/notes/machine-workers.md)
def machine_running(run=subprocess.run):
    return run(['systemctl','--user','is-active','--quiet',MACHINE[0]]).returncode==0
def roll_machine(timeout,since=(),*,running=None,roll=None):
    """The machine workers run the same code and write: rolled in the same run, right after the API (#579). Not running
    is fine — the web sends their callers to the API and says so. True when they were rolled."""
    if not (running or machine_running)():return False
    (roll or _reload)(MACHINE[0],MACHINE[1],timeout,since=since)
    return True
def machine_stopped_for(migrate,*,run=subprocess.run,running=None,wait=None):
    """A migration that stops the API stops the machine workers first — old code must not write to the new schema —
    and starts them after it, once the API serves again."""
    was=(running or machine_running)()
    if was:run(['systemctl','--user','stop',MACHINE[0]],check=True,timeout=120)
    try:
        return migrate()
    finally:
        if was:
            run(['systemctl','--user','start',MACHINE[0]],check=True,timeout=300)
            (wait or (lambda:_wait_serving(MACHINE[1])))()
def _wait_serving(port,ready_s=300,sleep=time.sleep):
    deadline=time.monotonic()+ready_s
    while True:
        try:return verify(Path(__file__).resolve().parents[1],port)
        except Exception:
            if time.monotonic()>deadline:raise
            sleep(2)
def reload_thumbnails(run=subprocess.run):
    """The thumbnail workers (kura-thumb, #432) run the same code: replaced after the API (SIGHUP, worker by worker),
    never stopped. Not running is fine — the web serves thumbnails from the API then. True when they were reloaded."""
    if run(['systemctl','--user','is-active','--quiet','kura-thumb.service']).returncode!=0:return False
    r=run(['systemctl','--user','reload','kura-thumb.service'],capture_output=True,text=True)
    if r.returncode:print(f'kura-thumb reload failed: {(r.stderr or "").strip()[:200]}',file=sys.stderr)
    return r.returncode==0
STATE=Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'kura'/'api-serving.json'
NOTIFY=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'kura'/'deploy-notify'
REMIND=2*3600
def record(ok,detail,repo=Path(__file__).resolve().parents[1],path=None,state=None,notify=NOTIFY,run=subprocess.run):
    """What this node's API serves after the last reload — read by checkout_lag.py and the health
    panel. A change of state is also handed to the node-local notify hook (an executable at
    ~/.config/kura/deploy-notify, given the message as its argument) so a person hears of it."""
    path=Path(path or STATE);path.parent.mkdir(parents=True,exist_ok=True)
    head=subprocess.run(['git','-C',str(repo),'rev-parse','HEAD'],capture_output=True,text=True).stdout.strip()
    state=state or ('ok' if ok else 'failed')
    try:before=json.loads(path.read_text())
    except (OSError,ValueError):before={}
    now=int(time.time())
    doc={'schema':'kura-api-serving/1','at':now,'head':head,'ok':ok,'state':state,'detail':detail[:300],
         'notified_at':before.get('notified_at') or before.get('at')}   # a record from before 1.548.7 had none
    # A wait (the owner's upgrade, the replica) is the same news on every new commit: told once, again when it changes
    # (met, or more waits), and a one-line reminder every REMIND seconds — not on each tick (the lead 12-06: four times)
    waiting=state.startswith('awaiting_')
    key=lambda s,h,d:(s,d) if s.startswith('awaiting_') else (s,h,d)
    changed=key(before.get('state') or '',before.get('head'),before.get('detail'))!=key(state,head,doc['detail'])
    tell=changed and (state!='ok' or before.get('state') not in (None,'ok') or 'migrated' in detail)
    remind=(not changed and waiting and now-int(doc['notified_at'] or now)>=REMIND)
    if (tell or remind) and os.access(notify,os.X_OK):
        host=os.uname().nodename.split('.')[0]
        msg=(f'kura-api on {host} ({head[:8]}): {state} — {doc["detail"]}' if tell else
             f'kura-api on {host}: still {state} (since {time.strftime("%H:%M",time.localtime(int(before.get("since") or before.get("notified_at") or now)))})')
        try:
            run([str(notify),msg],timeout=60,capture_output=True);doc['notified_at']=now
        except Exception:pass
    doc['since']=(before.get('since') or before.get('at')) if (not changed and waiting) else (now if waiting else None)
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(doc))
    os.replace(tmp,path)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--started-at',action='store_true');a=p.parse_args()
    if a.started_at:print(serving_started_at());sys.exit(0)
    try:
        result=reload()
    except ReplicaDDLPending as exc:
        record(False,str(exc),state='awaiting_replica_ddl')
        print(f'kura-api migration waits for the replica: {exc}',file=sys.stderr);sys.exit(1)
    except OwnerUpgradePending as exc:
        record(False,str(exc),state='awaiting_owner_upgrade')
        print(f'kura-api migration waits for the owner\'s upgrade: {exc}',file=sys.stderr);sys.exit(1)
    except MixedWorkers as exc:
        record(False,str(exc),state='mixed')
        print(f'kura-api reload FAILED, workers mixed: {exc}',file=sys.stderr);sys.exit(1)
    except Exception as exc:
        record(False,f'{type(exc).__name__}: {exc}')
        print(f'kura-api reload FAILED: {type(exc).__name__}: {exc}',file=sys.stderr);sys.exit(1)
    if isinstance(result,dict) and result.get('in_place'):
        detail='migrated '+result['migrated']+' beside the running workers, then a rolling reload (no stop)'
    elif isinstance(result,dict) and 'migrated' in result:
        detail=('migrated '+result['migrated']+' — the API STOPPED for it ('+','.join(result.get('incompatible',[]))+
                ' not declared OLD_CODE_COMPATIBLE), 5xx 0 in '+str(result['watched_s'])+'s')
    else:
        detail='served commit = HEAD'
    record(True,detail)
    reload_thumbnails()
