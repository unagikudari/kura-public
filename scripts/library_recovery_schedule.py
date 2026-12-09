#!/usr/bin/env python3
"""Publish a scheduled recovery snapshot only after independent restoration."""
import argparse
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys


def stamp():
    return datetime.now(timezone.utc).isoformat()


def write_receipt(path,value):
    from importlib.util import module_from_spec,spec_from_file_location
    spec=spec_from_file_location('backup_status',Path(__file__).parents[1]/'web/scripts/library-backup-status.py')
    module=module_from_spec(spec);spec.loader.exec_module(module)
    module.write_report(path,value)


PUBLISH='''import json,sys
from pathlib import Path
source,target=map(Path,sys.argv[1:])
if source.parent!=target.parent or not source.name.startswith('.incomplete-') or target.exists():raise ValueError('Invalid publication target')
manifest=json.loads((source/'manifest.json').read_text());proof=json.loads((source/'restore-proof.json').read_text())
if (proof.get('format')!='kura-library-restore-proof-v1' or proof.get('database_restore_verified') is not True
 or proof.get('reopened_after_clean_shutdown') is not True or proof.get('database_sha256')!=manifest.get('database_sha256')
 or proof.get('tables_verified')!=len(manifest['tables']) or proof.get('constraints_verified')!=len(manifest['constraints'])
 or proof.get('media_files_verified')!=len(manifest['media'])):raise ValueError('Matching restore proof required')
source.rename(target)
import os
fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
print('verified snapshot published')
'''


# After a verified run (the lead 12-06): a failed run's leftover (.incomplete-*) is moved to <root>-archive (same disk,
# can be put back), and an archived leftover is deleted only once two verified snapshots are newer than it — never by
# age, and never by a person remembering to.
PRUNE='''import json,re,shutil,sys
from pathlib import Path
root=Path(sys.argv[1]);archive=root.parent/(root.name+'-archive')
if not root.is_absolute() or '..' in root.parts or not root.name.startswith('kura-recovery'):raise ValueError('Not a recovery root')
snap=re.compile(r'^[0-9]{8}T[0-9]{6}$');left=re.compile(r'^[.]incomplete-([0-9]{8}T[0-9]{6})$')
verified=sorted(d.name for d in root.iterdir() if d.is_dir() and snap.match(d.name) and (d/'restore-proof.json').is_file())
moved,deleted,kept=[],[],[]
archive.mkdir(mode=0o700,exist_ok=True)
for d in sorted(root.iterdir()):
    m=left.match(d.name)
    if m and d.is_dir() and not (archive/d.name).exists():
        d.rename(archive/d.name);moved.append(d.name)
for d in sorted(archive.iterdir()):
    m=left.match(d.name)
    if not (m and d.is_dir()):continue
    newer=[v for v in verified if v>m.group(1)]
    if len(newer)>=2:
        shutil.rmtree(d);deleted.append(d.name)
    else:kept.append(d.name)
print(json.dumps({'stage':'leftovers','moved':moved,'deleted':deleted,'kept':kept,'verified':verified[-3:]}))
'''


def run(host,root,state,*,backup=None,publish=None,prune=None):
    if not root.is_absolute() or root==Path('/data') or not root.is_relative_to('/data') or '..' in root.parts:
        raise ValueError('Recovery root must be beneath /data')
    state.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (state/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        snapshot=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
        pending=root/('.incomplete-'+snapshot)
        value={'format':'kura-library-backup-job-v1','state':'running','snapshot':snapshot,
               'started_at':stamp(),'finished_at':None}
        receipt=state/'job.json';write_receipt(receipt,value)
        try:
            if backup is None:
                from scripts.library_recovery_backup import backup as perform_backup
                backup=lambda h,d:perform_backup(h,d,scratch=root.parent/'.kura-recovery-work')
            if publish is None:
                from scripts.library_recovery_backup import remote
                publish=lambda source,target:remote(host,PUBLISH,source,target)
            backup(host,pending)
            publish(pending,root/snapshot)
        except BaseException as error:
            # Exceptions from DB/SSH can embed credentials: the message is kept masked (#273, 12-06: the type alone hid
            # a missing grant for five hours).
            from scripts.library_recovery_backup import mask
            said=mask(str(error))
            write_receipt(receipt,value|{'state':'failed','finished_at':stamp(),'error_type':type(error).__name__,'error':said})
            print(json.dumps({'stage':'scheduled recovery failed','error_type':type(error).__name__,'error':said},
                             ensure_ascii=False),flush=True)
            raise RuntimeError('Scheduled recovery failed; previous published snapshots retained') from None
        try:            # a failed tidy-up never makes the verified run a failure; the next run tries again
            if prune is None:
                from scripts.library_recovery_backup import remote
                prune=lambda r:print(remote(host,PRUNE,r).stdout.decode().strip(),flush=True)
            prune(root)
        except Exception as error:
            from scripts.library_recovery_backup import mask
            print(json.dumps({'stage':'leftovers not tidied','error':mask(str(error))},ensure_ascii=False),flush=True)
        write_receipt(receipt,value|{'state':'verified','finished_at':stamp()})
        return value|{'state':'verified','finished_at':stamp()}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',default='trainer');parser.add_argument('--root',type=Path,default=Path('/data/kura-recovery'))
    parser.add_argument('--state',type=Path,default=Path.home()/'.local/state/kura-library-backup')
    args=parser.parse_args()
    from dotenv import dotenv_values
    os.environ.update({k:v for k,v in dotenv_values(str(Path.home()/'kura/api/env'),interpolate=False).items() if v is not None})
    try:
        run(args.host,args.root,args.state)
    finally:
        # Refresh the small UI receipt after either outcome. A failed collector
        # does not erase the job receipt; its regular timer will retry.
        subprocess.run([sys.executable,str(Path(__file__).parents[1]/'web/scripts/library-backup-status.py')],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=40,check=False)
