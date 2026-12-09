"""Canonical preparation and credential-free node-local candidate measurement.

Called by learn.py under its existing lifecycle lease. This child returns a
registration payload; only the parent may submit it with the current fence.
"""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import shutil
import tempfile
from collections import Counter

from api.tagger_core.learning_artifacts import job_root

from . import dedicated_protocol as p
from . import learning_status
from .label_identity import label_identity

REPO=Path(__file__).resolve().parent.parent
SSH_OPTIONS=['-o','BatchMode=yes','-o','ConnectTimeout=10','-o','ForwardAgent=no',
             '-o','ClearAllForwardings=yes','-o','SendEnv=-*','-o','ControlPath=none']
RSYNC_SSH='ssh '+shlex.join(SSH_OPTIONS)


def local_host():
    import socket
    return socket.gethostname().split('.')[0]


def localize(args, here=None):
    """A worker on this very host (primary measuring on its own iGPU, kuralead 2026-12-04) is reached without ssh:
    primary holds no key for itself. ssh runs its command in a local shell; rsync drops ``-e ssh`` and ``host:``."""
    here = here or local_host()
    args = [str(a) for a in args]
    if args and args[0] == 'ssh' and len(args) >= 3 and args[-2] == here:
        return ['sh', '-c', args[-1]]
    if 'rsync' in args and any(a.startswith(here + ':') for a in args):
        out, skip = [], False
        for a in args:
            if skip:
                skip = False
                continue
            if a == '-e':
                skip = True
                continue
            out.append(a[len(here) + 1:] if a.startswith(here + ':') else a)
        return out
    return args


def command(args, *, timeout=60, cwd=None):
    return subprocess.check_output(localize(args),timeout=timeout,cwd=cwd,text=True,
                                   stderr=subprocess.DEVNULL).strip()


def profile(path):
    doc=json.loads(Path(path).read_text())
    required = {'host','root','python','device','threads','memory_bytes','runtime_s',
                'min_free_ram_bytes','gpu_fraction'}
    if not required <= set(doc) <= required | {'min_free_gpu_bytes','wait_while','stop_while','stop_units',
                                               'wait_comfyui','memory_pressure'}:
        raise p.ProtocolError('worker profile fields invalid')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*',doc['host']):
        raise p.ProtocolError('worker host invalid')
    for key in ('root','python'):
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+',doc[key]) or '..' in Path(doc[key]).parts:
            raise p.ProtocolError('worker path invalid')
    for key in ('wait_while','stop_while'):
        for flag in doc.get(key,[]):
            if not re.fullmatch(r'/[A-Za-z0-9_./-]+',flag) or '..' in Path(flag).parts:
                raise p.ProtocolError(f'worker {key} path invalid')
    mp = doc.get('memory_pressure')
    if mp is not None and not (isinstance(mp, dict) and set(mp) == {'zram_growth_bytes_15m', 'swapin_bytes_s'}
                               and all(type(v) is int and v > 0 for v in mp.values())):
        raise p.ProtocolError('worker memory_pressure invalid')
    if 'wait_comfyui' in doc and not re.fullmatch(r'http://127\.0\.0\.1:[0-9]{2,5}', str(doc['wait_comfyui'])):
        raise p.ProtocolError('worker wait_comfyui invalid')
    for unit in doc.get('stop_units',[]):
        if not re.fullmatch(r'[A-Za-z0-9@_.-]+\.service',unit):
            raise p.ProtocolError('worker stop_units invalid')
    from .offline_learning_job import validate
    validate(dict(doc,schema='tagger-offline-job/1',snapshot_sha256='0'*64,
                  dataset_sha256='0'*64,code_sha256='0'*64))
    if type(doc['memory_bytes']) is not int or not 2*1024**3<=doc['memory_bytes']<=16*1024**3:
        raise p.ProtocolError('worker memory limit invalid')
    return doc


def ssh(worker, args, *, timeout=60):
    return command(['ssh',*SSH_OPTIONS,worker['host'],
                    shlex.join([str(v) for v in args])],timeout=timeout)


GPU_ABSENT = 3


def stop_flag_raised(worker):
    """The first of the worker's ``stop_while`` flags that exists, or None (primary-cc-2 2026-12-05: on trainer a tagger
    learning job that started at 15:45:40 kept the GPU after LoRA training 145 raised its flag at 15:49; Tctl reached
    90 C and the training stopped at 16:01). ``wait_while`` only keeps a job from starting; these also end a running one."""
    flags = worker.get('stop_while') or []
    if not flags:
        return None
    raised = ssh(worker, ['sh', '-c', 'for f; do test -e "$f" && echo "$f"; done; true', 'busy', *flags]).split()
    return raised[0] if raised else None


def stop_for_priority(worker, unit):
    """Stop a running job for its betters. A unit the thermal guard froze cannot be stopped until it is thawed;
    the stop follows the thaw in the same command, so it never computes in between. The monitor then finds the
    job stopped and concludes it as interrupted: back to candidate, a new event resumes from its features."""
    ssh(worker, ['sh', '-c', 'systemctl --user thaw "$1" 2>/dev/null; systemctl --user stop "$1"', 'stop', unit])


def require_free_of_priority(worker):
    """A worker shares its GPU with users that come first (trainer 2026-12-01, kuralead: LoRA training >
    measurement > vision judge > tagger). While one of ``wait_while`` exists on the host (the LoRA training
    window's flag), the job waits like a missing GPU — it is not a failure of the tag."""
    flags = worker.get('wait_while') or []
    if flags:
        raised = ssh(worker, ['sh', '-c', 'for f; do test -e "$f" && echo "$f"; done; true', 'busy', *flags])
        if raised.strip():
            raise NotForThisWorker(f"{worker['host']}: {raised.split()[0]} holds the GPU (comes before measurement)")
    # The owner's ComfyUI on the host comes first too (primary 2026-12-04): a job waits while its queue is not empty.
    url = worker.get('wait_comfyui')
    if url:
        q = ssh(worker, ['sh', '-c', 'curl -sf --max-time 10 "$1/queue" || true', 'queue', url])
        try:
            doc = json.loads(q) if q.strip() else {}
        except ValueError:
            doc = {}
        if doc.get('queue_running') or doc.get('queue_pending'):
            raise NotForThisWorker(f"{worker['host']}: the owner's ComfyUI is generating (comes before measurement)")
    why = under_memory_pressure(worker)
    if why:
        raise NotForThisWorker(f"{worker['host']}: memory pressure ({why}); the measurement waits")


PRESSURE_WINDOW_S = 15 * 60


def memory_samples_path(host):
    root = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'kura-tagger'
    return root / f'memory-pressure-{host}.json'


def under_memory_pressure(worker, *, now=None, read=None):
    """kawalead 2026-12-04: on primary the iGPU shares memory with the 27B judge and the tagger; when swap keeps
    growing (zram +2 GB in 15 min) or swap-in stays above 10 MB/s, a measurement does not start (the judge or the
    job — one of them stops; the job is the one Kura controls). Samples are kept by the controller per host,
    one per check (every learning tick), 20 minutes back. Returns the reason, or None."""
    import time as _t
    limits = worker.get('memory_pressure')
    if not limits:
        return None
    now = _t.time() if now is None else now
    if read is None:
        def read():
            out = ssh(worker, ['sh', '-c', 'awk \'{print $3}\' /sys/block/zram0/mm_stat 2>/dev/null || echo 0; '
                                           'awk \'$1=="pswpin"{print $2}\' /proc/vmstat'])
            zram, pswpin = (int(x) for x in out.split()[:2])
            return zram, pswpin * 4096
    zram, swapin = read()
    path = memory_samples_path(worker['host'])
    try:
        samples = json.loads(path.read_text())
    except (OSError, ValueError):
        samples = []
    samples = [s for s in samples if now - s[0] <= PRESSURE_WINDOW_S + 300] + [[now, zram, swapin]]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(samples))
    except OSError:
        pass
    old = [s for s in samples if now - s[0] >= PRESSURE_WINDOW_S - 60]
    if old and zram - old[-1][1] > limits['zram_growth_bytes_15m']:
        return f"zram grew {(zram - old[-1][1]) / 1024**3:.1f} GB in {int((now - old[-1][0]) / 60)} min"
    rates = []
    for a, b in zip(samples[-3:], samples[-2:]):
        if b[0] - a[0] >= 30:
            rates.append((b[2] - a[2]) / (b[0] - a[0]))
    if len(rates) >= 2 and all(r > limits['swapin_bytes_s'] for r in rates):
        return f"swap-in {rates[-1] / 1024**2:.0f} MB/s and rising"
    return None


def stop_lower_priority(worker):
    """Units that come after measurement on this GPU (the vision judge) are stopped once the job's flag is up,
    so their VRAM is free; they refuse new work while the flag stands (the judge's gate answers 503)."""
    units = worker.get('stop_units') or []
    if units:
        ssh(worker, ['systemctl', '--user', 'stop', *units], timeout=120)


def require_device(worker):
    """A worker declared with a GPU whose GPU is gone now (nodeb 2026-11-30 11:13: the Thunderbolt GPU dropped off)
    cannot run the job; dispatching it there would fail and count against the tag. It is a wait, like no disk room."""
    if worker['device'] != 'cuda':
        return
    try:
        ssh(worker, [worker['python'], '-c',
                     f'import sys,torch; sys.exit(0 if torch.cuda.is_available() else {GPU_ABSENT})'], timeout=180)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == GPU_ABSENT:
            raise NotForThisWorker(f"{worker['host']} has no GPU now") from exc
        raise


def _gt_and_baseline(tag):
    from . import vnext_arms as a
    from api.tagger_core.post_exclusion import EVALUATION_AUDITS, training_label_in
    conn=a.connect_primary();conn.autocommit=False;conn.set_session(readonly=True)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout='30s'")
        # the evaluation-audit ids once, as a parameter: training_label() re-reads every review event for every label,
        # which on 12-05 passed 30 s for tags with many labels (rape, ass-to-ass, peeing_self — measurement failed with
        # QueryCanceled since 19:34); the refill had the same and was fixed the same way (1.493.4)
        audits=[r[0] for r in a.q(conn,EVALUATION_AUDITS)]
        rows=a.q(conn,"SELECT post_id, verdict, derived_from FROM tagger_gt_label g WHERE tag=%s AND " + training_label_in("g","%s"),
                 (tag,audits))
        gt=dict(Counter(verdict for _, verdict, _ in rows))
        gt.update(Counter('human_'+verdict for _, verdict, source in rows
                          if source=='human_correction'))
        for key in ('positive','negative','human_positive','human_negative'):
            gt.setdefault(key,0)
        gt['label_sha256']=label_identity(rows)
        row=a.q(conn,'SELECT content_sha256,threshold FROM tagger_current_head_policy WHERE tag=%s',(tag,))
        if len(row)>1:raise p.ProtocolError('ambiguous current head')
        floor={k:float(v) for k,v in a.q(conn,'SELECT key,value FROM tagger_config')}
        return gt,({'sha256':row[0][0],'threshold':float(row[0][1])} if row else None),floor
    finally:conn.rollback();conn.close()


def _snapshot_has_unavailable_images(snapshot):
    from . import vnext_arms as a
    from api.tagger_core.post_exclusion import not_excluded

    ids = [row["id"] for row in snapshot["media"] if not row["exclusion"]]
    if not ids:
        return False
    conn = a.connect_primary()
    conn.autocommit = False
    conn.set_session(readonly=True)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout='10s'")
        count = a.q(conn, "SELECT count(*) FROM post p WHERE p.id=ANY(%s) "
                          "AND p.status='ok' AND " + not_excluded("p.id"), (ids,))[0][0]
        return count != len(ids)
    finally:
        conn.rollback()
        conn.close()


def _hold(tag,event,gt,reason, *, support=None):
    learning_status.write(tag,event,'held',reason=reason)
    return {'outcome':'hold','registration':{'tag':tag,'source_host':'offline-learning',
        'artifact_ref':'(none: '+reason+')','artifact_sha256':'(none: '+reason+')',
        'lifecycle_event_id':event,'gt':gt,'metrics':{'disposition':'hold',
        'classification':{'verdict':'hold','why':reason},'reason':reason,
        **({'support': support} if support is not None else {})}}}


def _baseline(root, declaration):
    if declaration is None:return
    sha=declaration['sha256']
    if not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha):
        raise p.ProtocolError('current artifact digest invalid')
    path=root/'baseline.pt'
    if not path.exists():
        # Authentication remains on the canonical host. Only model bytes cross
        # to the trainer, never the header or source environment.
        import urllib.request
        from . import vnext_runner as r
        req=urllib.request.Request(r.KURA_API+'/tagger/artifact/'+sha,headers={'Authorization':r._auth()})
        with urllib.request.urlopen(req,context=r._ctx,timeout=300) as response:
            data=response.read(1024**3+1)
        if len(data)>1024**3 or hashlib.sha256(data).hexdigest()!=sha:
            raise p.ProtocolError('baseline download mismatch')
        p.write_bytes_once(path,data)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=sha:
        raise p.ProtocolError('baseline changed')


def _code(root):
    target=root/'code'
    if (root/'code-manifest.json').exists():
        manifest=p.read_verified(root/'code-manifest.json','tagger-job-code/1')
        if any(hashlib.sha256((target/name).read_bytes()).hexdigest()!=sha
               for name,sha in manifest['files'].items()):
            raise p.ProtocolError('staged code changed')
        return manifest
    if not target.exists():
        archive=subprocess.check_output(['git','archive','HEAD'],cwd=REPO,timeout=120)
        staging=Path(tempfile.mkdtemp(prefix='.code-staging-',dir=root))
        # A partial extraction is preserved for diagnosis but never mistaken for
        # the committed code directory on the next pass.
        subprocess.run(['tar','-xf','-','-C',str(staging)],input=archive,check=True,timeout=120)
        staging.rename(target)
    names=command(['git','ls-tree','-r','--name-only','HEAD'],cwd=REPO).splitlines()
    manifest={name:hashlib.sha256((target/name).read_bytes()).hexdigest()
              for name in names if (target/name).is_file()}
    if 'tagger/offline_learning_job.py' not in manifest:
        raise p.ProtocolError('learning worker not committed')
    return p.write_once(root/'code-manifest.json',{'schema':'tagger-job-code/1','files':manifest})


UNSENT_HANDOVER_S = 3600


def never_sent(root, *, now=time.time):
    """The job was frozen for a worker but never sent to it (no dispatch intent) and has waited over an hour.

    2026-12-03: no_humans (event 9063) was frozen for p52 at 2026-12-01 13:20:13, 30 s before measurement moved to
    trainer (1.420.0). p52 never ran it out of memory, so the hand-over above did not apply, and every remaining worker
    skipped it as another worker's job: 'measuring' for 2.5 days with nothing running. Nothing was sent anywhere, so any
    worker may take it (move_job_to keeps its frozen GT, baseline and floor)."""
    root = Path(root)
    inputs = root / 'inputs.json'
    return (inputs.exists() and not (root / 'dispatch-intent.json').exists()
            and now() - inputs.stat().st_mtime > UNSENT_HANDOVER_S)


def assigned_worker_matches(tag, event, worker):
    inputs = job_root(tag, event)/'inputs.json'
    if not inputs.exists():
        return True
    frozen = p.read_verified(inputs, 'tagger-dispatch-inputs/1')
    if (frozen['tag'], frozen['event']) != (tag, event):
        raise p.ProtocolError('dispatch input identity changed')
    # A job its worker gave up on for memory is free for any other worker (move_job_to hands it over).
    # The worker is its HOST, not its whole profile: 12-05 a profile edit (job root moved to tmpfs, stop_while added)
    # made bar_censor's running job 'another worker's' and every pass skipped it silently for 7 hours.
    return (frozen['worker'].get('host') == worker.get('host')
            or never_sent(job_root(tag, event))
            or (frozen['worker']['host'] in oom_exhausted_hosts(job_root(tag, event))
                and worker['host'] not in oom_exhausted_hosts(job_root(tag, event))))


def dispatch(tag,event,config,timeout_s):
    root = job_root(tag, event)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (root/'controller.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise p.ProtocolError('dispatch already running') from None
        return _dispatch_locked(tag,event,config,timeout_s)


def dedicated_runtime_s(base_seconds: int, image_count: int) -> int:
    """Budget extra time for validating and preparing large frozen datasets."""
    extra_seconds = max(0, image_count - 4000)
    return min(21600, base_seconds + extra_seconds)



# ── interrupted attempts (2026-11-29) ───────────────────────────────────────────
# smegma (event 8215) stopped at 9,308 of 12,499 features when its unit reached RuntimeMaxSec.
# dedicated_cycle never resumes a started stage in place ("preserve attempt"), and the failed
# unit stayed loaded, so every retry ended in 3 s with "remote job stopped without result"
# (11 failures, then a day of back-off). An interrupted attempt is now concluded: the event
# goes back to candidate (learning_execution), the reconciler opens a new one, and the new
# job starts from the interrupted attempt's verified features with a deadline sized by the
# rate the attempt measured.
STAGES = (('measure-started.json', 'result.json'), ('qualification-started.json', 'qualification.json'))
_CONTRACT = re.compile(r'^(\d+(?:\.\d+)?) \S+ \S+?\[(\d+)\]: .*contract (\d+)/(\d+)$', re.M)
SEED_PY = (
    "import pathlib,shutil,sys\n"
    "src=pathlib.Path(sys.argv[1])/'result'/'features';dst=pathlib.Path(sys.argv[2])/'feature-seed'\n"
    "dst.mkdir(mode=0o700,exist_ok=True);n=[]\n"
    "for f in sorted(src.glob('*.contract-v1/*.pt')):\n"
    " if f.name.endswith('.backbone.pt') or (dst/f.name).exists():continue\n"
    " shutil.copy2(f,dst/f.name);n.append(f.name)\n"
    "print(' '.join(n))\n")


class Interrupted(Exception):
    def __init__(self, info):
        super().__init__(info.get('stage'))
        self.info = info


def extraction_progress(journal):
    """(done, total, seconds per image) from the last invocation's ``contract a/b`` lines."""
    rows = [(float(t), pid, int(a), int(b)) for t, pid, a, b in _CONTRACT.findall(journal)]
    if not rows:
        return None, None, None
    last_pid = rows[-1][1]
    mine = [r for r in rows if r[1] == last_pid]
    first, last = mine[0], mine[-1]
    rate = ((last[0] - first[0]) / (last[2] - first[2])) if last[2] > first[2] else None
    return last[2], last[3], rate


def interruption(worker, remote, unit, *, receipt=None, predecessor_done=None):
    """Evidence that the attempt is over without a result, or None.

    Over = a stage was started and never produced its output, and the job is not running:
    the cycle refuses to resume that stage, so waiting or relaunching cannot finish it.
    An attempt that made no progress beyond the features it was seeded with is not
    concluded this way (it would loop); it stays a plain failure."""
    try:
        names = set(ssh(worker, ['ls', '-1', str(Path(remote) / 'result')]).split())
    except subprocess.CalledProcessError:
        return None
    stage = next((start.split('-')[0] for start, done in STAGES if start in names and done not in names), None)
    if stage is None:
        return None
    facts = dict(line.split('=', 1) for line in ssh(worker, [
        'systemctl', '--user', 'show', unit, '-p', 'ActiveState', '-p', 'Result']).splitlines() if '=' in line)
    if facts.get('ActiveState') in ('active', 'activating', 'deactivating'):
        return None
    try:
        journal = ssh(worker, ['journalctl', '--user', '-u', unit, '--no-pager', '-o', 'short-unix', '-n', '2000'])
    except subprocess.CalledProcessError:
        journal = ''
    done, total, rate = extraction_progress(journal)
    if predecessor_done is not None and (done is None or done <= predecessor_done):
        return None
    return dict(schema='tagger-interrupted-attempt/1', stage=stage, unit_result=facts.get('Result'),
                receipt_reason=(receipt or {}).get('reason'), features_done=done, features_total=total,
                seconds_per_image=rate, host=worker['host'], remote=str(remote), unit=unit)


TRANSIENT_PREFLIGHT = {'memory_unavailable', 'gpu_memory_unavailable'}
# kuralead 2026-11-29: on a node whose GPU is shared, running out of GPU memory mid-job is a wait for
# resources like the preflight refusal; the third time for the same job it is a real failure.
OOM_REASONS = {'OutOfMemoryError'}
OOM_LIMIT = 3


class ResourceWait(Exception):
    """The job stopped for lack of resources; it waits and starts again (no failure counted)."""


def oom_wait(root, receipt, device, *, now=time.time):
    """True when this refusal is an out-of-memory stop that is waited out: it records the stop on primary
    (root/oom-N.json). False when it is not one, or when OOM_LIMIT stops have been seen for this job."""
    if (device != 'cuda' or receipt.get('outcome') != 'refused'
            or receipt.get('reason') not in OOM_REASONS):
        return False
    earlier = sorted(Path(root).glob('oom-*.json'))
    if len(earlier) >= OOM_LIMIT - 1:
        return False
    p.write_once(Path(root) / f'oom-{len(earlier) + 1}.json',
                 {'schema': 'tagger-oom-stop/1', 'at': int(now()), 'phase': receipt.get('phase'),
                  'reason': receipt.get('reason')})
    return True


class NotForThisWorker(Exception):
    """This worker cannot take this job now (out of GPU memory OOM_LIMIT times, or no disk room): another worker, or a
    later pass, takes it. Not a failure, not counted."""


OOM_EXHAUSTED = 'oom-exhausted.json'


def oom_exhausted_hosts(root):
    try:
        return set(p.read_verified(Path(root) / OOM_EXHAUSTED, 'tagger-oom-exhausted/1')['hosts'])
    except (OSError, ValueError, KeyError, p.ProtocolError):
        return set()


def record_oom_exhausted(root, host):
    """kuralead 2026-11-30: a job that ran out of GPU memory OOM_LIMIT times on a node goes to another node
    (p52's 4 GB card: 11 tags). The record is replaced, not appended: it is a set of hosts."""
    hosts = sorted(oom_exhausted_hosts(root) | {host})
    body = {'schema': 'tagger-oom-exhausted/1', 'hosts': hosts}
    path = Path(root) / OOM_EXHAUSTED
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(dict(body, sha256=p.digest(body)), sort_keys=True, indent=1) + '\n')
    os.replace(tmp, path)


def moved_inputs(root):
    """The most recent inputs.json a hand-over moved aside (its GT, baseline and floor stay the job's), or None."""
    for path in sorted(Path(root).glob('moved-*/inputs.json'), reverse=True):
        return p.read_verified(path, 'tagger-dispatch-inputs/1')
    return None


def profile_changed(root, worker):
    """The job was frozen with an earlier profile of this same host (12-05: trainer's job root moved and stop_while
    was added while bar_censor's job was running): hand it over to the current profile as move_job_to does for
    another worker — the frozen GT, baseline and floor carry over, only the worker's own records start again."""
    inputs = Path(root) / 'inputs.json'
    if not inputs.exists():
        return False
    try:
        frozen = p.read_verified(inputs, 'tagger-dispatch-inputs/1')['worker']
    except p.ProtocolError:
        return False
    return frozen != worker and frozen.get('host') == worker.get('host')


def move_job_to(root, worker, *, now=time.time):
    """Before another worker prepares a job some other worker gave up on for memory: the job record, its launch
    attempts, receipt and stop records move aside (kept), so this worker writes its own. Snapshot and dataset stay."""
    root = Path(root)
    if not ((root / 'job.json').exists() or (root / 'inputs.json').exists()) or worker['host'] in oom_exhausted_hosts(root):
        return False
    if (root / 'inputs.json').exists():
        try:
            if p.read_verified(root / 'inputs.json', 'tagger-dispatch-inputs/1')['worker'] == worker:
                return False   # already this worker's (a later attempt after the hand-over)
        except p.ProtocolError:
            pass
    aside = root / f"moved-{int(now())}"
    aside.mkdir()
    # inputs.json names the worker too (readers take the worker from it), so it moves aside as well; the
    # GT, baseline and floor it froze are carried over unchanged by _dispatch_locked (moved_inputs).
    # dispatch-intent.json names the old job's digest and gates the transfer: left behind, the new worker's
    # job is refused as 'dispatch intent changed' and its files are never sent (nodeb 2026-12-01 20:27).
    for path in [root / 'job.json', root / 'received-job-result.json', *root.glob('launch-attempt-*.json'),
                 *root.glob('oom-[0-9]*.json'), root / 'inputs.json', root / 'dispatch-intent.json']:
        if path.exists():
            path.rename(aside / path.name)
    return True


def put_moved_intent_aside(root):
    """A dispatch intent left behind by a hand-over before 1.420.14 (it moved the job but not its intent): when the
    intent names a job that now sits in a moved-* directory, it joins that job there. Returns True if it moved."""
    root = Path(root)
    marker = root / 'dispatch-intent.json'
    if not marker.exists():
        return False
    wanted = p.read_verified(marker)['job_sha256']
    for job in sorted(root.glob('moved-*/job.json'), reverse=True):
        try:
            if p.read_verified(job, 'tagger-offline-job/1')['sha256'] == wanted:
                if not (job.parent / marker.name).exists():
                    marker.rename(job.parent / marker.name)
                    return True
        except p.ProtocolError:
            continue
    return False


def learning_yield_flag(host):
    """The worker's learning-job yield flag on ``host`` (nodes.json env), or None."""
    try:
        from .node_declaration import load as _declaration
        node = _declaration()['nodes'].get(host) or {}
    except (OSError, ValueError):
        return None
    # the setting may name several files (tagger/gpu_yield.paths); the job raises the first, its own
    # primary keeps its GPU worker's settings on the instance (instances.wd14.env), not on the node
    value = (node.get('env') or {}).get('KURA_TAGGER_YIELD_LEARNING_FLAG') or next(
        (inst['env']['KURA_TAGGER_YIELD_LEARNING_FLAG'] for inst in (node.get('instances') or {}).values()
         if (inst.get('env') or {}).get('KURA_TAGGER_YIELD_LEARNING_FLAG')), '')
    flag = value.split(':')[0]
    return flag if flag and flag.startswith('/') and '..' not in Path(flag).parts else None


def raise_learning_yield(worker, flag, *, wait_s=600, sleep=time.sleep, clock=time.monotonic):
    """Ask the node's tagger worker to leave the GPU for a learning job; wait for it to go.

    2026-11-29: nodeb's worker holds ~4 GiB once its character model runs on ROCm, and every
    learning job there was refused for GPU memory. The worker exits at the next image and
    waits without loading models while the flag is fresh (tagger/gpu_yield.py), writing
    ``<flag>.yielded``; a node whose worker is not running acknowledges at once."""
    ssh(worker, ['sh', '-c', 'mkdir -p "$(dirname "$1")" && date +%s > "$1"', 'raise', flag])
    deadline = clock() + wait_s
    while clock() < deadline:
        state = ssh(worker, ['sh', '-c', 'test -e "$1.yielded" && echo yielded || '
                             'systemctl --user is-active --quiet kura-tagger@wd14 || echo stopped', 'probe', flag])
        if state.strip() in ('yielded', 'stopped'):
            return True
        sleep(10)
    return False


def clear_learning_yield(worker, flag):
    try:
        ssh(worker, ['rm', '-f', flag])
    except subprocess.SubprocessError:
        pass  # a lost flag goes stale after three hours (gpu_yield.flag_raised)


def _conclude(tag, event, worker, unit, info):
    root = job_root(tag, event)
    doc = p.write_once(root / 'interrupted.json', dict(info, tag=tag, event=event))
    try:
        ssh(worker, ['systemctl', '--user', 'reset-failed', unit])
    except subprocess.SubprocessError:
        pass  # a leftover failed unit is harmless: the next job has its own unit name
    learning_status.write(tag, event, 'stopped', reason='interrupted')
    return {'outcome': 'interrupted', 'registration': None, 'interruption': doc}


def _seeded_from(root):
    seed = root / 'feature-seed.json'
    return p.read_verified(seed, 'tagger-feature-seed/1') if seed.exists() else None


def archive_transient_received(root, job_sha256):
    """The primary-side copy of a transient preflight refusal of this same job moves aside, like the worker's
    (1.390.0 renamed only the worker's): 2026-11-29 smegma 8926 trained for 47 minutes after the
    relaunch and then failed to record it — "immutable output exists: received-job-result.json"."""
    path = Path(root) / 'received-job-result.json'
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    if (old.get('outcome') == 'refused' and old.get('phase') == 'preflight'
            and old.get('reason') in TRANSIENT_PREFLIGHT and old.get('job_sha256') == job_sha256):
        path.rename(path.with_name(f'received-job-result.preflight-{int(time.time())}.json'))
        return True
    return False


def _transient_reason(worker, unit):
    """The reason a job exited 75 (a transient preflight refusal), or None for any other exit."""
    try:
        facts = dict(line.split('=', 1) for line in ssh(worker, [
            'systemctl', '--user', 'show', unit, '-p', 'ExecMainStatus']).splitlines() if '=' in line)
        if facts.get('ExecMainStatus') != '75':
            return None
        out = ssh(worker, ['journalctl', '--user', '-u', unit, '--no-pager', '-o', 'cat', '-n', '30'])
    except subprocess.SubprocessError:
        return None
    for line in reversed(out.splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get('outcome') == 'deferred':
            return str(doc.get('reason'))
    return 'resources_unavailable'


def _stage_started(worker, remote):
    try:
        names = set(ssh(worker, ['ls', '-1', str(Path(remote) / 'result')]).split())
    except subprocess.CalledProcessError:
        return False
    return any(start in names for start, _ in STAGES)


def predecessor(tag, host, root):
    """The newest interrupted attempt of this tag on this worker, other than ``root``."""
    best = None
    for path in root.parent.glob('*/interrupted.json'):
        if path.parent == root:
            continue
        try:
            doc = p.read_verified(path, 'tagger-interrupted-attempt/1')
        except (p.ProtocolError, ValueError, OSError):
            continue
        if doc.get('tag') == tag and doc.get('host') == host and (best is None or doc['event'] > best['event']):
            best = doc
    return best


def interrupted_runtime_s(base_seconds, image_count, previous, cap_s):
    """Deadline from the interrupted attempt's measured rate: the base budget for the other
    stages plus the remaining images at that rate (25% margin), capped."""
    runtime = dedicated_runtime_s(base_seconds, image_count)
    rate = (previous or {}).get('seconds_per_image')
    if rate:
        remaining = max(0, image_count - (previous.get('features_done') or 0))
        runtime = max(runtime, base_seconds + math.ceil(remaining * rate * 1.25))
    return min(21600, cap_s, runtime)


def probe_interrupted(tag, event, *, every_s=3600):
    """For an event in back-off: is its remote attempt interrupted? Concludes it if so.

    At most once per ``every_s`` per job (one ssh round), under the job's controller lock."""
    root = job_root(tag, event)
    if (root / 'interrupted.json').exists():
        return p.read_verified(root / 'interrupted.json', 'tagger-interrupted-attempt/1')
    if not (root / 'dispatch-intent.json').exists():
        return None
    probe = root / 'interruption-probe'
    if probe.exists() and time.time() - probe.stat().st_mtime < every_s:
        return None
    with (root / 'controller.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        probe.touch()
        worker = p.read_verified(root / 'inputs.json', 'tagger-dispatch-inputs/1')['worker']
        unit = p.read_verified(root / 'dispatch-intent.json')['unit']
        remote = Path(worker['root']) / root.name
        try:
            receipt = json.loads(ssh(worker, ['cat', str(remote / 'job-result.json')]))
        except (subprocess.CalledProcessError, ValueError):
            receipt = None
        if receipt and receipt.get('outcome') == 'succeeded':
            return None
        seed = _seeded_from(root)
        info = interruption(worker, remote, unit, receipt=receipt,
                            predecessor_done=(seed or {}).get('features_done'))
        return None if info is None else _conclude(tag, event, worker, unit, info)['interruption']


def _dispatch_locked(tag,event,config,timeout_s):
    if type(event) is not int or event<1:raise p.ProtocolError('lifecycle event required')
    worker=profile(config)
    if worker['runtime_s']+900>=timeout_s:raise p.ProtocolError('worker can outlive lease budget')
    start=time.monotonic()
    learning_status.write(tag,event,"preparing",fresh_for_s=1200)
    root = job_root(tag, event)
    key = root.name
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    exhausted=oom_exhausted_hosts(root)
    if worker['host'] in exhausted:
        raise NotForThisWorker(f"out of GPU memory {OOM_LIMIT} times on {worker['host']}")
    if exhausted or never_sent(root) or profile_changed(root, worker):
        move_job_to(root,worker)
    remote=Path(worker['root'])/key
    unit='kura-learning-'+key
    # Fail before bulk export if the selected node cannot even start its Python.
    ssh(worker,[worker['python'],'-c','import sys; assert sys.version_info >= (3,10)'])
    require_device(worker)
    require_free_of_priority(worker)
    if (root/'inputs.json').exists():
        inputs=p.read_verified(root/'inputs.json','tagger-dispatch-inputs/1')
        if inputs['tag']!=tag or inputs['event']!=event or inputs['worker']!=worker:
            raise p.ProtocolError('dispatch input changed')
        gt,baseline,floor=inputs['gt'],inputs['baseline'],inputs['floor']
    else:
        prior=moved_inputs(root)
        if prior is not None and (prior['tag'],prior['event'])==(tag,event):
            gt,baseline,floor=prior['gt'],prior['baseline'],prior['floor']   # same frozen job, another worker
        else:
            gt,baseline,floor=_gt_and_baseline(tag)
        p.write_once(root/'inputs.json',{'schema':'tagger-dispatch-inputs/1','tag':tag,'event':event,
                                       'gt':gt,'baseline':baseline,'floor':floor,'worker':worker})
    snapshot=root/'snapshot.json'
    if not snapshot.exists():
        # Targets are selected from label counts before any predictions. Low
        # support remains a measured precondition, not an infrastructure retry.
        minimum={k:math.ceil(floor[k]) for k in
                 ('min_val_pos_support','min_held_out_samples','min_gt_positive','min_gt_negative')}
        if any(v<1 for v in minimum.values()):raise p.ProtocolError('split support policy invalid')
        if (gt['human_positive']<minimum['min_val_pos_support']+minimum['min_gt_positive']
                or gt['human_negative']<minimum['min_held_out_samples']+minimum['min_gt_negative']):
            return _hold(tag,event,gt,'insufficient_human_split_support', support={
                'positive': {'observed': gt['human_positive'], 'required': minimum['min_val_pos_support']+minimum['min_gt_positive']},
                'negative': {'observed': gt['human_negative'], 'required': minimum['min_held_out_samples']+minimum['min_gt_negative']},
            })
        sampling = {}
        if os.environ.get('KURA_LEARNING_PRODUCTION_SCORES') == '1':
            # This is set only before the immutable snapshot exists, so a
            # resumed job keeps its original population and seed.
            try:
                sample_size = int(os.environ.get('KURA_LEARNING_CATALOG_SAMPLE_SIZE', '4000'))
            except ValueError as exc:
                raise p.ProtocolError('catalog sample size must be an integer') from exc
            if not 1 <= sample_size <= 20000:
                raise p.ProtocolError('catalog sample size outside budget')
            sampling['catalog_sample_size'] = sample_size
        try:p.prepare(tag,snapshot,
                      positive=max(minimum['min_val_pos_support'],min(300,gt['human_positive']//5)),
                      negative=max(minimum['min_held_out_samples'],min(1000,gt['human_negative']//5)),
                      fit_positive_to_groups=True, **sampling)
        except p.ProtocolError:
            if not snapshot.exists():raise
    doc=p.read_verified(snapshot,p.SCHEMA)
    gt=dict(Counter(row['verdict'] for row in doc['gt']))
    gt.setdefault('positive',0);gt.setdefault('negative',0)
    gt['label_sha256']=label_identity(
        (row['id'],row['verdict'],row['derived_from']) for row in doc['gt'])
    if doc['status'] != 'prepared':
        review_groups = root / 'review-groups.json'
        if not review_groups.exists():
            groups = p.unjudged_catalog_groups(doc)
            p.write_once(review_groups, {
                'schema': 'tagger-review-groups/1', 'event': event, 'tag': tag,
                'snapshot_sha256': doc['sha256'], 'groups': [posts[:8] for posts in groups[:512]],
            })
        return _hold(tag,event,gt,'whole_group_split_unavailable')
    marker=root/'dispatch-intent.json'
    put_moved_intent_aside(root)
    if not marker.exists() and _snapshot_has_unavailable_images(doc):
        return _hold(tag,event,gt,'frozen_images_no_longer_eligible')
    from .dedicated_dataset import export,FrozenImages
    dataset=root/'dataset'
    if not (dataset/'dataset.json').exists():
        # Do not delete another job's data to make room. The exporter has a
        # separate hard 16 GiB per-job cap; leave that much free as reserve too.
        if shutil.disk_usage(root).free<32*1024**3:
            raise p.ProtocolError('source dataset disk budget unavailable')
        if os.environ.get("KURA_LEARNING_PRODUCTION_SCORES") == "1":
            export(snapshot, dataset, include_production=True, resume=True)
        else:
            export(snapshot, dataset, resume=True)
    data=FrozenImages(dataset,doc)
    _baseline(root,baseline);code=_code(root)
    job_path = root / 'job.json'
    # Keep retries bound to the same job digest and remote receipts.
    previous = None if job_path.exists() else predecessor(tag, worker['host'], root)
    runtime_s = (
        p.read_verified(job_path, 'tagger-offline-job/1')['runtime_s']
        if job_path.exists()
        else interrupted_runtime_s(worker['runtime_s'], len(data.hashes), previous, timeout_s - 900)
    )
    job=p.write_once(job_path,{'schema':'tagger-offline-job/1','tag':tag,'event':event,
        'snapshot_sha256':doc['sha256'],'dataset_sha256':data.doc['sha256'],'code_sha256':code['sha256'],
        'baseline_sha256':baseline['sha256'] if baseline else None,
        'baseline_threshold':baseline['threshold'] if baseline else None,
        'runtime_s': runtime_s,
        **{k:worker[k] for k in ('device','threads','min_free_ram_bytes',
                                  'gpu_fraction','min_free_gpu_bytes') if k in worker}})
    if time.monotonic()-start+runtime_s+120>=timeout_s:
        raise p.ProtocolError('preparation exhausted dispatch budget')
    if not marker.exists():
        ssh(worker,['mkdir','-p',str(remote)])
        # --size-only, not --ignore-existing (2026-12-04): the job's files are written once and named by their
        # content, so an existing file of another size is a broken copy. smegma (event 9083) was refused 7 times in
        # preflight with JSONDecodeError: nodeb held snapshot.json and baseline.pt cut at 104 MiB, and
        # --ignore-existing never sent them again.
        stats=command(['env','LC_ALL=C','rsync','-e',RSYNC_SSH,'-a','--size-only',
             '--dry-run','--stats','--exclude=dispatch-intent.json','--exclude=received',
             '--exclude=.code-staging-*','--exclude=catalog-extension',str(root)+'/',worker['host']+':'+str(remote)+'/'],timeout=120)
        match=re.search(r'^Total transferred file size: ([0-9,]+) bytes$',stats,re.M)
        if not match:raise p.ProtocolError('transfer size unavailable')
        required=int(match.group(1).replace(',',''))+16*1024**3
        try:
            ssh(worker,[worker['python'],'-c',
                'import shutil,sys; assert shutil.disk_usage(sys.argv[1]).free >= int(sys.argv[2])',
                worker['root'],str(required)])
        except subprocess.CalledProcessError as exc:
            # The worker has no room for this job (p52 2026-11-30: five jobs counted as failures for this). A wait.
            if exc.returncode==1:raise NotForThisWorker(f"{worker['host']} has less than {required} bytes free")
            raise
        sync=['rsync','-e',RSYNC_SSH,'-a','--size-only','--chmod=D700,F600',
              '--exclude=dispatch-intent.json','--exclude=received','--exclude=.code-staging-*',
              '--exclude=catalog-extension',
              str(root)+'/',worker['host']+':'+str(remote)+'/']
        command(sync,timeout=600)
        # Nothing may still differ before the job is launched (a transfer cut short is not a job's input).
        left=command(['env','LC_ALL=C',*sync[:-2],'--dry-run','--itemize-changes',*sync[-2:]],timeout=120)
        if any(line.startswith('<f') for line in left.splitlines()):
            raise p.ProtocolError('transfer incomplete: '+', '.join(
                line.split(None,1)[1] for line in left.splitlines() if line.startswith('<f'))[:200])
        if previous is not None and previous.get('features_done'):
            copied = ssh(worker, [worker['python'], '-c', SEED_PY, previous['remote'], str(remote)], timeout=600)
            p.write_once(root / 'feature-seed.json', {
                'schema': 'tagger-feature-seed/1', 'from_event': previous['event'],
                'features_done': previous['features_done'], 'files': copied.split()})
        p.write_once(marker,{'schema':'tagger-dispatch-intent/1','job_sha256':job['sha256'],'unit':unit})
    elif p.read_verified(marker)['job_sha256']!=job['sha256']:
        raise p.ProtocolError('dispatch intent changed')

    def read_receipt():
        try: raw=ssh(worker,['cat',str(remote/'job-result.json')])
        except subprocess.CalledProcessError as exc:
            if exc.returncode==1:return None
            raise
        receipt=json.loads(raw)
        body={k:v for k,v in receipt.items() if k!='sha256'}
        if (receipt.get('schema')!='tagger-offline-job-result/1'
                or receipt.get('sha256')!=p.digest(body)
                or receipt.get('job_sha256')!=job['sha256']):
            raise p.ProtocolError('remote receipt corrupt')
        if (receipt['outcome']=='refused' and receipt.get('phase')=='preflight'
                and receipt.get('reason') in TRANSIENT_PREFLIGHT):
            # Recorded by a job before 2026-11-29 for a node without room: nothing ran. Keep the
            # record beside the job, and let the job start again.
            stamp=str(int(time.time()))
            ssh(worker,['mv',str(remote/'job-result.json'),str(remote/f'job-result.preflight-{stamp}.json')])
            return None
        if receipt['outcome']=='refused' and receipt.get('reason') in OOM_REASONS:
            # A stage it started and left without output is an interruption, as before; anything else
            # (production scoring has no stage marker) resumes where it stopped after a wait.
            info=interruption(worker,remote,unit,receipt=receipt,
                              predecessor_done=(_seeded_from(root) or {}).get('features_done'))
            if info is not None:raise Interrupted(info)
            if oom_wait(root,receipt,job.get('device')):
                stamp=str(int(time.time()))
                ssh(worker,['mv',str(remote/'job-result.json'),str(remote/f'job-result.oom-{stamp}.json')])
                raise ResourceWait(f"{receipt['reason']} on {worker['host']}")
            if receipt.get('outcome')=='refused' and receipt.get('reason') in OOM_REASONS and job.get('device')=='cuda':
                record_oom_exhausted(root,worker['host'])   # the next pass gives the job to another worker
        archive_transient_received(root,job['sha256'])
        p.write_once(root/'received-job-result.json',body)
        if receipt['outcome']!='succeeded':
            info=interruption(worker,remote,unit,receipt=receipt,
                              predecessor_done=(_seeded_from(root) or {}).get('features_done'))
            if info is not None:raise Interrupted(info)
            raise p.ProtocolError('remote job refused')
        return receipt

    def relaunch():
        # A resource wait does not spend the launch budget: the job never started.
        ssh(worker,['systemd-run','--user','--unit='+unit,*launch_properties(),
            worker['python'],'-m','tagger.offline_learning_job','--job-dir',str(remote)])

    def launch_properties():
        return ['--property=WorkingDirectory='+str(remote/'code'),
            '--property=RuntimeMaxSec='+str(runtime_s+120),  # the job's own alarm ends it first
            '--property=MemoryMax='+str(worker['memory_bytes']),
            '--property=CPUQuota='+str(worker['threads']*100)+'%',
            '--property=TimeoutStopSec=30','--property=NoNewPrivileges=yes',
            '--property=RestrictAddressFamilies=AF_UNIX AF_NETLINK',
            '--property=Nice=15','--property=UMask=0077']

    def launch():
        # Each attempt is recorded. A known absent unit may be launched again;
        # node-local flock + immutable cycle stage markers prevent retraining.
        attempts=list(root.glob('launch-attempt-*.json'))
        if len(attempts)>=3:raise p.ProtocolError('dispatch launch budget exhausted')
        p.write_once(root/f'launch-attempt-{len(attempts)+1}.json',
                     dict(schema='tagger-launch-attempt/1',job_sha256=job['sha256'],unit=unit))
        ssh(worker,['systemd-run','--user','--unit='+unit,
            '--property=WorkingDirectory='+str(remote/'code'),
            '--property=RuntimeMaxSec='+str(runtime_s+120),  # the job's own alarm ends it first
            '--property=MemoryMax='+str(worker['memory_bytes']),
            '--property=CPUQuota='+str(worker['threads']*100)+'%',
            '--property=TimeoutStopSec=30','--property=NoNewPrivileges=yes',
            '--property=RestrictAddressFamilies=AF_UNIX AF_NETLINK',
            '--property=Nice=15','--property=UMask=0077',worker['python'],
            '-m','tagger.offline_learning_job','--job-dir',str(remote)])

    # The node's tagger worker leaves the GPU to a learning job that needs it (2026-11-29).
    flag=learning_yield_flag(worker['host']) if job.get('device')=='cuda' else None
    if flag:raise_learning_yield(worker,flag)
    stop_lower_priority(worker)
    try:
        while time.monotonic()-start<timeout_s-60:
            try:
                if flag:ssh(worker,['touch',flag])  # fresh while the job runs (stale after 3 h)
                receipt=read_receipt()
                if receipt is not None:break
                observed=ssh(worker,['systemctl','--user','show',unit,'-p','ActiveState','-p','LoadState'])
                state=dict(line.split('=',1) for line in observed.splitlines() if '=' in line)
                if state.get('ActiveState') in ('active','activating'):
                    learning_status.write(tag,event,'measuring')
                    raised=stop_flag_raised(worker)
                    if raised:
                        stop_for_priority(worker,unit)
                        learning_status.write(tag,event,'waiting_resources',fresh_for_s=900,
                                              reason=f"{raised} on {worker['host']}: stopped for it")
                        print('[remote_learning] '+json.dumps({'tag':tag,'event':event,'stopped_for':raised,
                              'host':worker['host']}),file=sys.stderr,flush=True)
                        continue
                if state.get('ActiveState') not in ('active','activating'):
                    receipt=read_receipt()  # Publication can precede unit exit by milliseconds.
                    if receipt is not None:break
                    if state.get('LoadState')!='not-found':
                        info=interruption(worker,remote,unit,
                                          predecessor_done=(_seeded_from(root) or {}).get('features_done'))
                        if info is not None:raise Interrupted(info)
                        if not _stage_started(worker,remote):
                            if time.monotonic()-start+runtime_s+120>=timeout_s:
                                raise p.ProtocolError('dispatch budget exhausted')
                            why=_transient_reason(worker,unit)
                            ssh(worker,['systemctl','--user','reset-failed',unit])
                            if why is None:
                                launch()  # nothing started, not a resource wait: within the launch budget
                                continue
                            # The node had no room (exit 75, nothing recorded): a wait, not a failure. Said in
                            # the learn log and on the health panel; tried again every 5 minutes.
                            learning_status.write(tag,event,'waiting_resources',fresh_for_s=900,
                                                  reason=f"{why} on {worker['host']}")
                            print('[remote_learning] '+json.dumps({'tag':tag,'event':event,'waiting':why,
                                  'host':worker['host']}),file=sys.stderr,flush=True)
                            time.sleep(300)
                            relaunch()
                            continue
                        raise p.ProtocolError('remote job stopped without result')
                    if time.monotonic()-start+runtime_s+120>=timeout_s:
                        raise p.ProtocolError('dispatch budget exhausted')
                    if _snapshot_has_unavailable_images(doc):
                        return _hold(tag,event,gt,'frozen_images_no_longer_eligible')
                    launch()
            except ResourceWait as exc:
                learning_status.write(tag,event,'waiting_resources',fresh_for_s=900,reason=str(exc))
                print('[remote_learning] '+json.dumps({'tag':tag,'event':event,'waiting':str(exc)}),
                      file=sys.stderr,flush=True)
                time.sleep(300)
                ssh(worker,['systemctl','--user','reset-failed',unit])
                relaunch()
                continue
            except Interrupted as exc:
                return _conclude(tag,event,worker,unit,exc.info)
            except subprocess.SubprocessError:
                pass  # A transport failure proves neither completion nor nonexecution.
            time.sleep(10)
        else:raise TimeoutError('remote job deadline')
    finally:
        if flag:clear_learning_yield(worker,flag)
    received=root/'received';received.mkdir(exist_ok=True,mode=0o700)
    for name in ('result.json','result.json.candidate.json','qualification.json','cycle-result.json'):
        command(['rsync','-e',RSYNC_SSH,'-a','--ignore-existing',worker['host']+':'+str(remote/'result'/name),str(received/name)])
    result=p.read_verified(received/'result.json','vnext-dedicated-measurement/1')
    quality=p.read_verified(received/'qualification.json','dedicated-serving-qualification/1')
    cycle=p.read_verified(received/'cycle-result.json','dedicated-cycle-result/1')
    if (receipt['cycle_sha256']!=cycle['sha256'] or cycle['qualification_sha256']!=quality['sha256']
            or quality['measurement_sha256']!=result['sha256'] or result['snapshot_sha256']!=doc['sha256']
            or result.get('tag')!=tag or quality.get('tag')!=tag
            or quality.get('snapshot_sha256')!=doc['sha256']
            or quality.get('bundle_sha256')!=result['bundle_sha256']
            or quality.get('threshold')!=result['threshold']):
        raise p.ProtocolError('remote result binding mismatch')
    production = {}
    expected = cycle.get("production_scores_sha256")
    if (cycle["state"] == "awaiting_production_precision" or expected is not None) and (
            expected is not None or getattr(data, "includes_production", False)):
        if expected is None:
            raise p.ProtocolError("production scores missing from cycle")
        name = "production-scores.json"
        command(["rsync", "-e", RSYNC_SSH, "-a", "--ignore-existing",
                 worker["host"] + ":" + str(remote / "result" / name), str(received / name)])
        scores = p.read_verified(received / name, "dedicated-production-scores/1")
        if (scores["sha256"] != expected or scores["tag"] != tag
                or scores.get("scope") != p.production_score_scope(doc)
                or scores["snapshot_sha256"] != doc["sha256"]
                or scores["measurement_sha256"] != result["sha256"]
                or scores["dataset_sha256"] != data.doc["sha256"]
                or scores["model_sha256"] != result["bundle_sha256"]
                or scores["threshold"] != result["threshold"]):
            raise p.ProtocolError("remote production scores binding mismatch")
        ids, exclusions = p.independent_production_frame(doc)
        values = dict(scores["scores"])
        if len(values) != len(scores["scores"]) or scores["exclusions"] != exclusions:
            raise p.ProtocolError("remote production score population mismatch")
        p.validate_scores(ids, values)
        from .canonical_evaluation import PRODUCTION_SAMPLE, candidate_review_document, freeze_scored_frame

        from tagger.review_censor_variants import excluded_for_tag
        omitted = excluded_for_tag(tag, values)
        review_values = {pid: score for pid, score in values.items() if pid not in omitted}
        frame = freeze_scored_frame(
            scores["model_sha256"], review_values, threshold=scores["threshold"],
            per_stratum={k: min(v, doc["parameters"]["precision_n"]) for k, v in PRODUCTION_SAMPLE.items()},
            seed=doc["seed"] + 9001,
        )
        p.write_once(received / "review-frame.json", frame)
        predicted_positive = len(frame["sample"]["predicted_present"])
        minimum_predicted_positive = math.ceil(floor["min_pred_pos_support"])
        if predicted_positive < minimum_predicted_positive:
            extension_root = root / "catalog-extension"
            if extension_root.is_dir():
                from .catalog_extension import stage_registration_review

                review = stage_registration_review(
                    extension_root, received, doc, result, scores, minimum_predicted_positive,
                )
                if review is not None:
                    production["production_review"] = review
            if "production_review" not in production:
                production["production_review_insufficient_support"] = {
                    "predicted_positive": predicted_positive,
                    "required_predicted_positive": minimum_predicted_positive,
                    "frame_sha256": p.digest(frame),
                    "production_scores_sha256": expected,
                    "scope": scores["scope"],
                }
        else:
            trial = None
            if frame["sample"]["predicted_present"] and frame["sample"]["predicted_absent"]:
                from .dedicated_qualification import stage_worker_trial_images, worker_trial_inputs

                trial = p.write_once(received / "worker-trial-inputs.json", {
                    "schema": "tagger-worker-trial-inputs/1",
                    "snapshot_sha256": doc["sha256"],
                    "artifact_sha256": result["bundle_sha256"], "threshold": result["threshold"],
                    "examples": worker_trial_inputs(doc, values, threshold=result["threshold"]),
                })
                stage_worker_trial_images(data, trial, received / "worker-trial-images")
            production["production_review"] = {
                "frame_sha256": p.digest(frame),
                "frame": frame,
                "measurement_sha256": result["sha256"],
                "production_scores_sha256": expected,
                "scope": scores["scope"],
                "worker_trial_inputs_sha256": trial["sha256"] if trial else None,
                **({"worker_trial_inputs": {k: v for k, v in trial.items() if k != "sha256"}} if trial else {}),
                "request": candidate_review_document(
                    tag=tag, frame=frame,
                    display_hashes={row["id"]: row["blob_sha256"] for row in doc["media"]},
                    snapshot_sha256=doc["sha256"], measurement_sha256=result["sha256"],
                ),
            }
        if "production_review" in production:
            model_file = "result.json.bundle.pt"
            command(["rsync", "-e", RSYNC_SSH, "-a", "--ignore-existing", "--max-size=512M",
                     worker["host"] + ":" + str(remote / "result" / model_file),
                     str(received / model_file)], timeout=600)
            if not (received / model_file).is_file():
                raise p.ProtocolError("candidate artifact unavailable within transfer budget")
    # No artifact PUT and no promotion: this receipt either explains a quality
    # rejection or awaits production-domain/fleet qualification. Retain model
    # bytes on the training node, with their hash, for that next stage.
    learning_status.write(tag,event,'measured')
    return {'outcome':cycle['state'],'registration':{'tag':tag,'source_host':worker['host'],
        'artifact_ref':worker['host']+':'+str(remote/'result'/'result.json.bundle.pt'),
        'artifact_sha256':result['bundle_sha256'],'gt':gt,'lifecycle_event_id':event,
        'metrics':{'feature_contract':result['feature_contract'],'requires_preprocessing_review':True,
                   'serving_qualification':quality,'snapshot_sha256':doc['sha256'],
                   'job_sha256':job['sha256'],'threshold':result['threshold'],
                   # the lead 12-07 (#62): which rule chose the threshold, so a rejection is read against its own rule
                   'operating_rule':(result.get('operating_point') or {}).get('rule'), **production}}}


def unreachable(exc) -> bool:
    """ssh's own connection failure (exit 255) or a command that ran out of time."""
    return (isinstance(exc, subprocess.TimeoutExpired)
            or (isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 255
                and exc.cmd and str(exc.cmd[0]) in ('ssh', 'rsync')))


def main():
    from api.extension_hooks import ExtensionIntegrityError

    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tag',required=True);ap.add_argument('--event',type=int,required=True)
    ap.add_argument('--config',required=True);ap.add_argument('--timeout-s',type=int,required=True)
    a=ap.parse_args()
    try:
        result=dispatch(a.tag,a.event,a.config,a.timeout_s)
    except ExtensionIntegrityError as exc:
        reason = 'extension_integrity'
        print('[remote_learning] ' + json.dumps({'reason': reason, 'detail': str(exc)}),
              file=sys.stderr, flush=True)
        learning_status.write(a.tag, a.event, 'stopped', reason=reason)
        print(json.dumps({'outcome': 'failed', 'reason': reason, 'registration': None}))
        return 1
    except p.ProtocolError as exc:
        print('[remote_learning] ' + json.dumps({
            'tag': a.tag, 'event': a.event, 'reason': 'ProtocolError', 'detail': str(exc),
        }), file=sys.stderr, flush=True)
        learning_status.write(a.tag, a.event, 'stopped', reason='ProtocolError')
        print(json.dumps({'outcome': 'failed', 'reason': 'ProtocolError', 'detail': str(exc)[:300],
                          'registration': None}))
        return 1
    except NotForThisWorker as exc:
        # Not a failure and not counted: the event stays queued for a worker with more GPU memory.
        print('[remote_learning] ' + json.dumps({'tag': a.tag, 'event': a.event, 'not_this_worker': str(exc)}),
              file=sys.stderr, flush=True)
        print(json.dumps({'outcome': 'unreachable', 'reason': 'NotForThisWorker', 'detail': str(exc),
                          'registration': None}))
        return 1
    except Exception as exc:
        detail = f'{type(exc).__name__}: {exc}'[:300]
        if unreachable(exc):
            # The worker node did not answer (ssh could not connect, or a transfer timed out):
            # nothing is known to have failed, so the event is tried again on the next pass.
            print('[remote_learning] ' + json.dumps({'tag': a.tag, 'event': a.event, 'unreachable': detail}),
                  file=sys.stderr, flush=True)
            learning_status.write(a.tag, a.event, 'waiting_resources', fresh_for_s=900,
                                  reason='worker unreachable: ' + detail)
            print(json.dumps({'outcome': 'unreachable', 'reason': type(exc).__name__, 'detail': detail,
                              'registration': None}))
            return 1
        print('[remote_learning] ' + json.dumps({'tag': a.tag, 'event': a.event, 'reason': type(exc).__name__,
                                                 'detail': detail}), file=sys.stderr, flush=True)
        learning_status.write(a.tag,a.event,'stopped',reason=type(exc).__name__)
        print(json.dumps({'outcome':'failed','reason':type(exc).__name__,'detail':detail,'registration':None}))
        return 1
    print(json.dumps(result))
    return 0


if __name__=='__main__':raise SystemExit(main())
