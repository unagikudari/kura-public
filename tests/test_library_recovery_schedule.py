"""Scheduled orchestration publishes only verified snapshots and keeps history."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
from scripts import library_recovery_schedule as schedule


def artifacts(path,proof=True):
    path.mkdir()
    (path/'manifest.json').write_text(json.dumps({'database_sha256':'a'*64,'tables':[{}],'constraints':[{}],'media':[{}]}))
    if proof:
        (path/'restore-proof.json').write_text(json.dumps({'format':'kura-library-restore-proof-v1','database_restore_verified':True,
            'reopened_after_clean_shutdown':True,'database_sha256':'a'*64,'tables_verified':1,'constraints_verified':1,'media_files_verified':1}))


def publisher(remote):
    def publish(source,target):
        subprocess.run([sys.executable,'-c',schedule.PUBLISH,str(remote/source.name),str(remote/target.name)],check=True,capture_output=True)
    return publish


def test_success_is_published_after_verification_and_lock_blocks_overlap(tmp_path):
    remote=tmp_path/'remote';remote.mkdir();state=tmp_path/'state'
    seen=[]
    def backup(host,destination):
        receipt=json.loads((state/'job.json').read_text());assert receipt['state']=='running'
        assert not (remote/receipt['snapshot']).exists()
        with pytest.raises(BlockingIOError):
            schedule.run(host,Path('/data/kura-recovery'),state,backup=lambda *_:None,publish=lambda *_:None)
        artifacts(remote/destination.name)
        seen.append(destination)
    result=schedule.run('fixture',Path('/data/kura-recovery'),state,backup=backup,publish=publisher(remote))
    assert result['state']=='verified'
    assert (remote/result['snapshot']/'restore-proof.json').is_file()
    assert not (remote/seen[0].name).exists()
    assert (state/'job.json').stat().st_mode&0o777==0o600


def test_failure_preserves_previous_backup_and_redacts_exception(tmp_path,capsys):
    remote=tmp_path/'remote';remote.mkdir();artifacts(remote/'20261022T034600');state=tmp_path/'state'
    def failed(*_):raise RuntimeError('password=PRIVATE')
    with pytest.raises(RuntimeError,match='previous published snapshots retained'):
        schedule.run('fixture',Path('/data/kura-recovery'),state,backup=failed,publish=publisher(remote))
    receipt=(state/'job.json').read_text()
    assert json.loads(receipt)['state']=='failed'
    assert 'PRIVATE' not in receipt+capsys.readouterr().out
    assert (remote/'20261022T034600/restore-proof.json').is_file()


def test_missing_restore_proof_cannot_publish(tmp_path):
    remote=tmp_path/'remote';remote.mkdir();state=tmp_path/'state'
    def incomplete(host,destination):artifacts(remote/destination.name,proof=False)
    with pytest.raises(RuntimeError):
        schedule.run('fixture',Path('/data/kura-recovery'),state,backup=incomplete,publish=publisher(remote))
    assert json.loads((state/'job.json').read_text())['state']=='failed'
    assert all(p.name.startswith('.incomplete-') for p in remote.iterdir())


def prune_at(root):
    done=subprocess.run([sys.executable,'-c',schedule.PRUNE,str(root)],check=True,capture_output=True,text=True)
    return json.loads(done.stdout)


def test_a_failed_runs_leftover_is_archived_then_deleted_after_two_newer_verified_snapshots(tmp_path):
    root=tmp_path/'kura-recovery';root.mkdir();archive=tmp_path/'kura-recovery-archive'
    def verified(name):
        artifacts(root/name)
    verified('20261128T162723')
    (root/'.incomplete-20261205T161730').mkdir();(root/'.incomplete-20261205T161730'/'media').mkdir()
    verified('20261205T213228')
    said=prune_at(root)          # one verified snapshot is newer: moved to the archive, kept
    assert said['moved']==['.incomplete-20261205T161730'] and said['deleted']==[] and said['kept']==['.incomplete-20261205T161730']
    assert (archive/'.incomplete-20261205T161730'/'media').is_dir() and not (root/'.incomplete-20261205T161730').exists()
    (root/'20261212T162000').mkdir()           # published without a proof: not counted as verified
    assert prune_at(root)['deleted']==[]
    verified('20261219T162000')
    said=prune_at(root)          # the second verified snapshot after it: deleted
    assert said['deleted']==['.incomplete-20261205T161730'] and not (archive/'.incomplete-20261205T161730').exists()
    assert sorted(d.name for d in root.iterdir())==['20261128T162723','20261205T213228','20261212T162000','20261219T162000']


def test_prune_touches_only_a_recovery_root_and_only_leftovers(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        prune_at(tmp_path/'home')
    root=tmp_path/'kura-recovery';root.mkdir();archive=tmp_path/'kura-recovery-archive';archive.mkdir()
    (archive/'notes').mkdir();(archive/'20261001T000000').mkdir()
    for name in ('20261205T213228','20261212T162000'):
        artifacts(root/name)
    assert prune_at(root)['deleted']==[] and (archive/'notes').is_dir() and (archive/'20261001T000000').is_dir()


def test_a_failed_tidy_up_leaves_the_run_verified(tmp_path,capsys):
    remote=tmp_path/'remote';remote.mkdir();state=tmp_path/'state'
    def boom(root):
        raise RuntimeError('ssh: token=abc123 refused')
    result=schedule.run('fixture',Path('/data/kura-recovery'),state,backup=lambda h,d:artifacts(remote/d.name),
                        publish=publisher(remote),prune=boom)
    assert result['state']=='verified'
    out=capsys.readouterr().out
    assert 'leftovers not tidied' in out and 'abc123' not in out
