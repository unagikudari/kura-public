"""2026-12-04: smegma (event 9083) was refused 7 times in preflight (JSONDecodeError) — nodeb held snapshot.json and
baseline.pt cut at 104 MiB, and the transfer's --ignore-existing never sent them again. The job's files are written once
and named by content, so a copy of another size is broken: the transfer compares sizes and checks nothing is left."""
import inspect
import subprocess

from tagger import remote_learning as r


def test_the_transfer_resends_a_copy_of_another_size():
    src = inspect.getsource(r._dispatch_locked)
    assert "'--size-only'" in src and "transfer incomplete" in src
    upload = src[src.index("if not marker.exists():"):src.index("p.write_once(marker")]
    assert "'--ignore-existing'" not in upload


def test_size_only_rsync_repairs_a_truncated_copy(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(); dst.mkdir()
    (src / "snapshot.json").write_text('{"a": ' + "1" * 5000 + "}")
    (dst / "snapshot.json").write_text('{"a": 111')                     # cut short by an earlier transfer
    sync = ["rsync", "-a", "--size-only", str(src) + "/", str(dst) + "/"]
    subprocess.run(sync, check=True)
    assert (dst / "snapshot.json").read_text() == (src / "snapshot.json").read_text()
    left = subprocess.run([*sync[:-2], "--dry-run", "--itemize-changes", *sync[-2:]], check=True,
                          capture_output=True, text=True).stdout
    assert not any(line.startswith("<f") for line in left.splitlines())
