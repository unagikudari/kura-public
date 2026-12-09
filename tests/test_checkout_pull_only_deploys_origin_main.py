"""`kura_checkout_pull.sh` は origin/main と一致するときだけ本番へ出す。

2026-09-05 の実害: ~/kura に checkout されたままだった未 merge branch が本番に出た。
経路は 2 つあり、**どちらも HEAD が何であるかを一度も見ていなかった**:

1. `git pull --ff-only` は branch 引数を取らないので、その時 checkout されている
   branch に追従する (unit の Description は "origin main へ" と言っている)。
2. より静かなのがこちら。feature branch 側に上流の新 commit が無ければ pull は
   no-op になり `->` 行も出ないが、「プロセスが HEAD より古い」節が HEAD を見ずに
   try-restart する。09-03 以降 190 回発火しており、実際に branch を本番へ載せて
   いたのは主にこの静かな方だった。

述語を「HEAD が main branch か」にすると足りない — main のまま origin より先行して
いる形 (未 push の merge / local commit / rebase 途中) が素通りし、その日の HEAD 移動
43 回はほぼ全部そちらだった。だから **commit で比べる**。この test はその 1 本の述語を
4 つの形すべてに対して固定する。

script を読む test ではなく **走らせる** test なのは、1 と 2 が両方とも「宣言では
そう書いてあるのに配線されていなかった」形だったから。文字列一致では同じ穴が開く。
"""
import os
import shutil
import json
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "kura_checkout_pull.sh"


def _git(cwd, *args, check=True):
    # a machine with no git identity (a fresh install) must still be able to commit here
    return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
                          cwd=cwd, check=check, capture_output=True, text=True)


@pytest.fixture
def clone(tmp_path):
    """`origin` を持つ本物の clone。worktree では branch 名 main を再利用できない。"""
    if not shutil.which("git"):
        pytest.skip("git がない")
    dst = tmp_path / "checkout"
    # `--branch main`: clone 元が feature branch に居ると (PR の worktree で preflight を
    # 走らせる形、2026-09-05 kura#89 で実測) `--depth 1` の clone はその branch しか
    # 持たず origin/main が存在しない → script は「origin/main= (空) より先行」と言って
    # 落ち、test は本物の defect と同じ顔で赤くなる。main を名指しで clone すれば
    # origin/main は常に在り、HEAD もそれに一致する。
    r = subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--depth", "1",
                        "--branch", "main", REPO.as_uri(), str(dst)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"clone できない: {r.stderr[:200]}")
    # clone 元が main 以外に居ても、この checkout は main を持つ
    _git(dst, "checkout", "-q", "-B", "main", "origin/main", check=False)
    return dst


TEST_HOST = json.loads((Path(__file__).resolve().parents[1] / "tagger/deploy/nodes.json").read_text())["canonical"]["host"]


def _run(checkout, sandbox, api_active=False):
    """script を **完全に隔離して** 走らせる。

    `KURA_REPO` を temp clone に向けるだけでは足りない — 実測でこの test 自身が
    本番を壊した (2026-09-05):

      * `UNITS` は実在の unit 名なので `systemctl --user try-restart` が **本物の
        kura-api / kura-tagger を再起動した**
      * unit 同期節の宛先は `$HOME/.config/systemd/user/` なので、branch が仕込んだ
        unit file が **本物の `kura-checkout-pull.service` を上書きした**
        (`Description=poisoned by an unmerged branch` / `ExecStart=/bin/true`)

    「対象を差し替えたつもりで、副作用の宛先だけ実環境に残っていた」形で、この
    script が deploy 経路である以上 test も deploy を起こしうる。だから
    `HOME` を temp に移して書き込み先を封じ、`systemctl` を PATH 上の stub に
    差し替えて呼び出しを記録するだけにする。
    """
    bin_dir = sandbox / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    calls = bin_dir / "systemctl.log"
    stub = bin_dir / "systemctl"
    # No API in the sandbox: kura-api is inactive unless a test says otherwise.
    api = "exit 0" if api_active else 'case "$*" in *is-active*kura-api*) exit 3;; esac'
    stub.write_text('#!/bin/sh\necho "$@" >> "%s"\n%s\nexit 0\n' % (calls, api))
    stub.chmod(0o755)
    # The script asks `hostname -s` whether this node takes deliveries; the sandbox is always the canonical node, so the
    # tests mean the same on every machine (kura-cc-web 2026-12-05: 6 failed on trainer, a push node).
    host = bin_dir / "hostname"
    host.write_text('#!/bin/sh\necho %s\n' % TEST_HOST)
    host.chmod(0o755)
    home = sandbox / "home"
    (home / ".config" / "systemd" / "user").mkdir(parents=True, exist_ok=True)
    decl = _declaration(sandbox)   # the delivered declaration (#192): the script reads it, never the repo's copy
    env = dict(os.environ, KURA_REPO=str(checkout), HOME=str(home), KURA_NODES_DECLARATION=str(decl),
               PATH=f"{bin_dir}:{os.environ.get('PATH','')}")
    out = subprocess.run(["bash", str(SCRIPT)], env=env,
                         capture_output=True, text=True, timeout=120)
    out.systemctl_calls = calls.read_text() if calls.exists() else ""  # type: ignore[attr-defined]
    out.home = home  # type: ignore[attr-defined]
    return out


def test_origin_main_is_deployed(clone, tmp_path):
    """一致しているときは通す — guard が全部止めては deploy が死ぬ。"""
    out = _run(clone, tmp_path)
    assert out.returncode == 0, f"stderr={out.stderr}"
    assert "追従しない" not in out.stderr


def test_a_feature_branch_is_refused(clone, tmp_path):
    """2026-09-05 の当該形。branch に居るまま timer が走っても本番に出さない。"""
    _git(clone, "checkout", "-q", "-b", "perf/some-unmerged-work")
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert "perf/some-unmerged-work" in out.stderr and "追従しない" in out.stderr
    assert "worktree" in out.stderr, "拒否は代わりの正しいやり方を示すこと"
    assert out.systemctl_calls == "", "拒否は systemctl を一度も呼ばないこと"


def test_a_detached_head_is_refused(clone, tmp_path):
    """`gh pr checkout` の一部や rebase 途中がこの形になる。"""
    head = _git(clone, "rev-parse", "HEAD").stdout.strip()
    _git(clone, "checkout", "-q", "--detach", head)
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert "追従しない" in out.stderr
    assert out.systemctl_calls == "", "拒否は systemctl を一度も呼ばないこと"


def test_main_ahead_of_origin_is_refused(clone, tmp_path):
    """branch 名だけを見る述語が素通りさせる形 — 未 push の commit/merge。

    その日の HEAD 移動 43 回はほぼ全部これで、`gh pr checkout` による branch 切替
    より数が多い。ここが落ちるなら guard は branch 名を見ている。"""
    _git(clone, "commit", "-q", "--allow-empty", "-m", "unpushed local commit")
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert "origin/main より先行している" in out.stderr
    assert "(1 commit)" in out.stderr, "何 commit 先行しているかを言うこと"
    assert out.systemctl_calls == "", "拒否は systemctl を一度も呼ばないこと"


def test_the_refusal_is_loud_not_silent(clone, tmp_path):
    """黙って何もしない guard は、壊れた guard と区別がつかない。

    2026-09-05 の静かな経路 (`->` 行を出さずに restart) がまさにその形だった。"""
    _git(clone, "checkout", "-q", "-b", "some-branch")
    out = _run(clone, tmp_path)
    assert out.returncode != 0, "exit code で timer unit を failed にすること"
    assert out.stderr.strip(), "理由を stderr に出すこと"


def test_the_guard_runs_before_units_are_installed(clone, tmp_path):
    """unit 同期も branch の内容を配る経路。述語より後ろにあってはいけない。

    `systemd/user/*` は tracked file なので、branch がそれを変更していれば
    同期節がそのまま node に install する — restart を止めても漏れる。"""
    unit_dir = clone / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "kura-checkout-pull.service").write_text(
        textwrap.dedent("""\
        [Unit]
        Description=poisoned by an unmerged branch
        [Service]
        ExecStart=/bin/true
        """))
    _git(clone, "checkout", "-q", "-b", "branch-that-edits-units")
    _git(clone, "add", "-A")
    _git(clone, "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-q", "-m", "edit a unit on a branch")
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert "追従しない" in out.stderr
    installed = out.home / ".config" / "systemd" / "user" / "kura-checkout-pull.service"
    assert not installed.exists(), "拒否したのに unit が install されている"
    assert out.systemctl_calls == "", "拒否は systemctl を一度も呼ばないこと"


def test_a_lost_tracking_ref_is_restored_by_the_explicit_fetch(clone, tmp_path):
    """2026-09-05 this shape (remote reachable, the remote-TRACKING ref gone: a shallow
    clone whose HEAD was a feature branch) reached the comparison below with no
    origin/main and was misreported as "ahead by ? commits". Since 2026-11-29 the
    script fetches with an explicit refspec (refs/heads/main:refs/remotes/origin/main),
    so the tracking ref is re-created and the tree follows origin/main as it should.
    The "cannot resolve" diagnosis stays for a fetch that delivers nothing; the
    fetch that fails outright is the next test."""
    _git(clone, "config", "--unset", "remote.origin.fetch", check=False)
    _git(clone, "update-ref", "-d", "refs/remotes/origin/main", check=False)
    out = _run(clone, tmp_path)
    assert "? commit" not in out.stderr, "解決できない ref を commit 数で語らないこと"
    assert "先行している" not in out.stderr
    assert _git(clone, "rev-parse", "--verify", "refs/remotes/origin/main").returncode == 0


def test_an_unreachable_origin_without_a_canonical_refuses_quietly(clone, tmp_path):
    """Fetch fails and the canonical bundle fallback cannot run (no canonical node here):
    refuse before any restart, and say it is the fetch, not the tree."""
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert "fetch に失敗" in out.stderr and "先行" not in out.stderr
    assert out.systemctl_calls == "", "拒否は systemctl を一度も呼ばないこと"


def _pushed(clone, tmp_path, *, declare=None):
    """A newer origin/main the canonical node pushed (p52, 2026-11-29): a bundle of what the
    checkout lacks plus the declaration naming its tip, in the sandbox home."""
    up = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(clone), str(up)], check=True)
    _git(up, "commit", "-q", "--allow-empty", "-m", "newer main")
    new = _git(up, "rev-parse", "HEAD").stdout.strip()
    _git(up, "update-ref", "refs/remotes/origin/main", new)
    old = _git(clone, "rev-parse", "HEAD").stdout.strip()
    push = tmp_path / "home" / ".local/state/kura/canonical-push"
    push.mkdir(parents=True, exist_ok=True)
    _git(up, "bundle", "create", str(push / "origin-main.bundle"), "refs/remotes/origin/main", "--not", old)
    (push / "origin-main.json").write_text(json.dumps({"commit": declare or new}))
    return new


def test_a_node_without_a_fetch_takes_the_bundle_the_canonical_pushed(clone, tmp_path):
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    new = _pushed(clone, tmp_path)
    out = _run(clone, tmp_path)
    assert "canonical が届けた bundle" in out.stdout + out.stderr, out.stderr
    assert _git(clone, "rev-parse", "refs/remotes/origin/main").stdout.strip() == new
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == new


def test_a_pushed_bundle_whose_tip_differs_from_the_declaration_is_refused(clone, tmp_path):
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    old = _git(clone, "rev-parse", "HEAD").stdout.strip()
    _pushed(clone, tmp_path, declare="f" * 40)
    out = _run(clone, tmp_path)
    assert out.returncode == 1 and "宣言" in out.stderr
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == old
    assert out.systemctl_calls == ""


def _incomplete_commit(clone, tmp_path):
    """A newer commit whose object is here but whose tree is not — what a killed fetch leaves
    (desk 2026-11-29: `unable to read tree b14d1bab`). Returns (upstream, commit)."""
    up = tmp_path / "upstream-incomplete"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(clone), str(up)], check=True)
    (up / "new-file.txt").write_text("a tree the checkout does not have\n")
    _git(up, "add", "new-file.txt")
    _git(up, "commit", "-q", "-m", "newer main with a new tree")
    new = _git(up, "rev-parse", "HEAD").stdout.strip()
    raw = subprocess.run(["git", "-C", str(up), "cat-file", "commit", new], capture_output=True, check=True).stdout
    written = subprocess.run(["git", "-C", str(clone), "hash-object", "-t", "commit", "-w", "--stdin"],
                             input=raw, capture_output=True, check=True).stdout.decode().strip()
    assert written == new
    assert _git(clone, "cat-file", "-e", f"{new}^{{tree}}", check=False).returncode != 0
    return up, new


def test_a_pushed_commit_present_but_incomplete_is_taken_from_the_bundle(clone, tmp_path):
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    up, new = _incomplete_commit(clone, tmp_path)
    _git(up, "update-ref", "refs/remotes/origin/main", new)
    old = _git(clone, "rev-parse", "HEAD").stdout.strip()
    push = tmp_path / "home" / ".local/state/kura/canonical-push"
    push.mkdir(parents=True, exist_ok=True)
    _git(up, "bundle", "create", str(push / "origin-main.bundle"), "refs/remotes/origin/main", "--not", old)
    (push / "origin-main.json").write_text(json.dumps({"commit": new}))
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == new
    assert (clone / "new-file.txt").exists()


def test_an_incomplete_origin_main_is_refetched_before_it_is_deployed(clone, tmp_path):
    up, new = _incomplete_commit(clone, tmp_path)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(up), str(bare)], check=True)
    _git(clone, "remote", "set-url", "origin", str(bare))
    _git(clone, "update-ref", "refs/remotes/origin/main", new)   # pointed at the incomplete commit
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == new
    assert (clone / "new-file.txt").exists()


def test_an_incomplete_origin_main_without_origin_is_refused_before_any_restart(clone, tmp_path):
    _, new = _incomplete_commit(clone, tmp_path)
    old = _git(clone, "rev-parse", "HEAD").stdout.strip()
    _git(clone, "update-ref", "refs/remotes/origin/main", new)
    push = tmp_path / "home" / ".local/state/kura/canonical-push"
    push.mkdir(parents=True, exist_ok=True)
    (push / "origin-main.bundle").write_text("not a bundle")
    (push / "origin-main.json").write_text(json.dumps({"commit": new}))
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    out = _run(clone, tmp_path)
    assert out.returncode == 1
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == old
    assert out.systemctl_calls == ""


def _declaration(sandbox):
    """The sandbox's node declaration, started from the repository's copy the first time."""
    path = sandbox / "nodes-declaration.json"
    if not path.exists():
        path.write_text((Path(__file__).resolve().parents[1] / "tagger/deploy/nodes.json").read_text())
    return path


def _declare_push(clone, sandbox):
    """This host as a delivery: push node in the sandbox's delivered declaration."""
    path = _declaration(sandbox)
    doc = json.loads(path.read_text())
    host = TEST_HOST
    node = doc["nodes"].setdefault(host, {"home": "/x", "profiles": [], "checkout": str(clone),
                                          "venv": "/x", "models_dir": "/x"})
    node["delivery"] = "push"
    path.write_text(json.dumps(doc, indent=2) + "\n")


def test_a_push_node_never_uses_origin_and_takes_only_the_delivery(clone, tmp_path):
    """kuralead 2026-11-29: one deploy source. A reachable origin with a newer commit is ignored."""
    _declare_push(clone, tmp_path)
    other = tmp_path / "origin-elsewhere"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(clone), str(other)], check=True)
    _git(other, "commit", "-q", "--allow-empty", "-m", "a commit only GitHub has")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(other), str(bare)], check=True)
    _git(clone, "remote", "set-url", "origin", str(bare))
    out = _run(clone, tmp_path)
    assert out.returncode == 1 and "配布がまだ届いていない" in out.stderr
    new = _pushed(clone, tmp_path)
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == new
    assert _git(other, "rev-parse", "HEAD").stdout.strip() != new


def test_a_push_node_at_main_is_quiet_with_the_declaration_alone(clone, tmp_path):
    _declare_push(clone, tmp_path)
    head = _git(clone, "rev-parse", "HEAD").stdout.strip()
    push = tmp_path / "home" / ".local/state/kura/canonical-push"
    push.mkdir(parents=True, exist_ok=True)
    (push / "origin-main.json").write_text(json.dumps({"commit": head}))
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == head


def test_a_reload_that_does_not_deploy_fails_the_tick(clone, tmp_path):
    """2026-11-29: trainer's refused reload was swallowed for two days. A running API that
    cannot be shown to serve HEAD after a deploy fails the tick."""
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    up = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(clone), str(up)], check=True)
    (up / "api" / "touched_by_test.py").write_text("X = 1\n")
    _git(up, "add", "api/touched_by_test.py"); _git(up, "commit", "-q", "-m", "api change")
    new = _git(up, "rev-parse", "HEAD").stdout.strip()
    _git(up, "update-ref", "refs/remotes/origin/main", new)
    old = _git(clone, "rev-parse", "HEAD").stdout.strip()
    push = tmp_path / "home" / ".local/state/kura/canonical-push"
    push.mkdir(parents=True, exist_ok=True)
    _git(up, "bundle", "create", str(push / "origin-main.bundle"), "refs/remotes/origin/main", "--not", old)
    (push / "origin-main.json").write_text(json.dumps({"commit": new}))
    out = _run(clone, tmp_path, api_active=True)
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == new
    assert out.returncode == 1 and "HEAD を配っていない" in out.stderr, out.stdout + out.stderr


def test_api_dropins_in_git_reach_a_node_that_runs_the_api(clone, tmp_path):
    """kuralead 2026-11-29: kura-api settings live in git and reach primary and trainer alike;
    a node's own drop-ins are not touched, and one of ours that left git is removed."""
    home = tmp_path / "home"
    unit_dir = home / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "kura-api.service").write_text("[Service]\n")
    dropins = unit_dir / "kura-api.service.d"; dropins.mkdir()
    (dropins / "30-node-own.conf").write_text("[Service]\nEnvironment=X=1\n")
    (dropins / "51-gone.conf").write_text("# managed-by-git: systemd/user/kura-api.service.d\n[Service]\n")
    ours = clone / "systemd/user/kura-api.service.d"; ours.mkdir(parents=True, exist_ok=True)
    (ours / "50-graceful-shutdown.conf").write_text(
        "# managed-by-git: systemd/user/kura-api.service.d\n[Service]\nEnvironment=UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=20\n")
    _git(clone, "add", "systemd/user/kura-api.service.d"); _git(clone, "commit", "-qm", "drop-in")
    _declare_push(clone, tmp_path)
    push = home / ".local/state/kura/canonical-push"; push.mkdir(parents=True, exist_ok=True)
    (push / "origin-main.json").write_text(json.dumps({"commit": _git(clone, "rev-parse", "HEAD").stdout.strip()}))
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    placed = dropins / "50-graceful-shutdown.conf"
    assert placed.read_text() == (clone / "systemd/user/kura-api.service.d/50-graceful-shutdown.conf").read_text()
    assert (dropins / "30-node-own.conf").exists() and not (dropins / "51-gone.conf").exists()
    assert "daemon-reload" in out.systemctl_calls and "restart kura-api" not in out.systemctl_calls


def test_a_node_without_the_api_gets_no_api_dropins(clone, tmp_path):
    _declare_push(clone, tmp_path)
    push = tmp_path / "home/.local/state/kura/canonical-push"; push.mkdir(parents=True, exist_ok=True)
    (push / "origin-main.json").write_text(json.dumps({"commit": _git(clone, "rev-parse", "HEAD").stdout.strip()}))
    out = _run(clone, tmp_path)
    assert out.returncode == 0, out.stderr
    assert not (tmp_path / "home/.config/systemd/user/kura-api.service.d").exists()
