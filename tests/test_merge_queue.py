"""scripts/merge_queue.py — the merge queue (#392, docs/notes/merge-queue.md): requests in order, one suite run per batch,
a red bisected, a refused branch told to whoever queued it. Runs against a throwaway origin with a fake suite."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / "scripts" / "merge_queue.py"
MERGE_LOCAL = ROOT / "scripts" / "merge_local.sh"

# the fake suite: every red-*.txt in the tree is a failing test; each run appends a line to the counter
GATE = '''import json, os, sys
from pathlib import Path
cmd, *rest = sys.argv[1:]
if cmd == "run":
    tree, out = Path(rest[0]), Path(rest[1])
    with open(os.environ["FAKE_GATE_RUNS"], "a") as f:
        f.write("run\\n")
    out.write_text(json.dumps({"failed": sorted(p.name for p in tree.glob("red-*.txt")), "passed": 1}))
    sys.exit(0)
before, after = (json.loads(Path(p).read_text()) for p in rest[:2])
new = sorted(set(after["failed"]) - set(before["failed"]))
if new:
    print("adds red: " + " ".join(new), file=sys.stderr)
    sys.exit(1)
print("green")
'''


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo = tmp_path / "kura"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    git(repo, "checkout", "-q", "-b", "main")
    (repo / "VERSION").write_text("1.2.3\n")
    (repo / "CHANGELOG.md").write_text("## 1.2.3 — 2026-12-01\nchore: start\n")
    (repo / "a.txt").write_text("a\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "merge_test_gate.py").write_text(GATE)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "push", "-q", "origin", "main")
    runs = tmp_path / "runs"
    env = dict(os.environ, KURA_MERGE_REPO=str(repo), KURA_MERGE_WORKTREE=str(tmp_path / "wt" / "merge"),
               KURA_MERGE_CANONICAL=str(origin), KURA_MERGE_QUEUE=str(tmp_path / "wt" / "merge-queue"),
               XDG_STATE_HOME=str(tmp_path / "state"), FAKE_GATE_RUNS=str(runs),
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    env.pop("KURA_MERGE_TASK_ENV", None)
    env.pop("KURA_MERGE_DIRECT", None)
    for k in ("REVIEW_LANE_ID", "HERDR_PANE_ID"):     # the requester is what each test names, never this shell's pane
        env.pop(k, None)
    env["KURA_AGENT_USER"] = "lane-a"
    return repo, origin, env, tmp_path


def branch(repo, name, files):
    git(repo, "checkout", "-q", "-b", name, "origin/main")
    for path, body in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(body)
        git(repo, "add", path)
    git(repo, "commit", "-q", "-m", f"feat: {name}")
    git(repo, "checkout", "-q", "main")


def submit(env, br, owner="lane-a"):
    out = subprocess.run([sys.executable, str(QUEUE), "submit", br, "patch", br, "--no-wait", "--owner", owner], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr


def run(env):
    out = subprocess.run([sys.executable, str(QUEUE), "run"], env=env, capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stderr
    return out


def results(tmp):
    return {json.loads(f.read_text())["branch"]: json.loads(f.read_text())
            for f in (tmp / "wt" / "merge-queue" / "done").glob("*.json")}


def suite_runs(tmp):
    p = tmp / "runs"
    return len(p.read_text().splitlines()) if p.exists() else 0


def test_a_batch_is_merged_in_order_with_one_suite_run(world):
    repo, origin, env, tmp = world
    branch(repo, "f1", {"b.txt": "b\n"})
    branch(repo, "f2", {"c.txt": "c\n"})
    submit(env, "f1")
    submit(env, "f2")
    run(env)
    r = results(tmp)
    assert (r["f1"]["state"], r["f1"]["version"]) == ("merged", "1.2.4")
    assert (r["f2"]["state"], r["f2"]["version"]) == ("merged", "1.2.5")
    assert git(origin, "show", "main:VERSION") == "1.2.5"
    assert git(origin, "rev-parse", "v1.2.4^{commit}") == git(origin, "rev-parse", "main^")
    assert suite_runs(tmp) == 2           # main once (no kept result), the batch once


def test_a_branch_that_conflicts_with_one_ahead_is_refused_and_the_rest_lands(world):
    repo, origin, env, tmp = world
    branch(repo, "f1", {"a.txt": "one\n"})
    branch(repo, "f2", {"a.txt": "two\n"})
    submit(env, "f1")
    submit(env, "f2")
    run(env)
    r = results(tmp)
    assert r["f1"]["state"] == "merged" and r["f2"]["state"] == "refused"
    assert "a.txt" in r["f2"]["log"]
    assert git(origin, "show", "main:a.txt") == "one"


def test_a_red_is_bisected_to_its_branch_and_the_others_land(world):
    repo, origin, env, tmp = world
    branch(repo, "f1", {"b.txt": "b\n"})
    branch(repo, "f2", {"red-f2.txt": "x\n"})
    branch(repo, "f3", {"c.txt": "c\n"})
    branch(repo, "f4", {"d.txt": "d\n"})
    for b in ("f1", "f2", "f3", "f4"):
        submit(env, b)
    run(env)
    r = results(tmp)
    assert r["f2"]["state"] == "refused" and "red-f2.txt" in r["f2"]["log"]
    assert all(r[b]["state"] == "merged" for b in ("f1", "f3", "f4"))
    assert not git(origin, "ls-tree", "--name-only", "main", "red-f2.txt")
    # main, the batch of 4, halves 2 then 1, then f3+f4 next round: 5 runs, not one per branch twice over
    assert suite_runs(tmp) <= 5
    s = json.loads((tmp / "state" / "kura" / "status" / "kura-merge-queue.json").read_text())
    assert s["pending"] == [] and [x["branch"] for x in s["recent"] if x["state"] == "refused"] == ["f2"]


def test_a_documentation_branch_runs_no_suite(world):
    repo, origin, env, tmp = world
    branch(repo, "d1", {"docs/notes/x.md": "# x\n"})
    submit(env, "d1")
    run(env)
    assert results(tmp)["d1"]["state"] == "merged"
    assert suite_runs(tmp) == 1           # main's result only (kept for the next batch as the new main's)
    head = git(origin, "rev-parse", "main")
    assert (tmp / "wt" / "test-gate" / "main" / f"{head}.json").exists()


def test_merge_local_queues_instead_of_waiting_on_the_lock(world):
    repo, origin, env, tmp = world
    branch(repo, "f1", {"b.txt": "b\n"})
    p = subprocess.Popen(["bash", str(MERGE_LOCAL), "f1", "patch", "x"], env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    pending = tmp / "wt" / "merge-queue" / "pending"
    try:
        for _ in range(100):
            if list(pending.glob("*.json")):
                break
            subprocess.run(["sleep", "0.1"])
        assert [json.loads(f.read_text())["branch"] for f in pending.glob("*.json")] == ["f1"]
        run(env)
        out, _ = p.communicate(timeout=60)
    finally:
        p.kill()
    assert p.returncode == 0 and "merged and pushed as 1.2.4" in out


def _module():
    spec = importlib.util.spec_from_file_location("merge_queue", QUEUE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_a_refused_branch_becomes_a_task_for_whoever_queued_it(monkeypatch, tmp_path):
    m = _module()
    calls = []
    monkeypatch.setattr(m, "sh", lambda args, **k: calls.append(args) or subprocess.CompletedProcess(args, 1 if "lane-x" in args else 0))
    env = tmp_path / "a.env"
    env.write_text("KURA_AGENT_USER=runner\n")
    monkeypatch.setenv("KURA_MERGE_TASK_ENV", str(env))
    m.tell({"branch": "f2", "owner": "lane-a"}, "refused", "x\nadds red: red-f2.txt\n")
    m.tell({"branch": "f3", "owner": ""}, "refused", "conflict\n")
    m.tell({"branch": "f4", "owner": "lane-x"}, "refused", "conflict\n")      # unknown to the table: the runner's
    owners = [c[c.index("--owner") + 1] for c in calls]
    assert owners == ["lane-a", "runner", "lane-x", "runner"]
    assert "merge の列から外された: f2" in calls[0] and any("red-f2.txt" in a for a in calls[0])


def test_task_watch_shows_refusals_and_long_waits():
    sys.path.insert(0, str(ROOT / "scripts"))
    import task_watch
    rules = {"watch": {"idle_hold_min": 5, "unmoved_hours": 99, "requested_unmoved_hours": 99}}
    tasks = [{"id": 7, "state": "requested", "owner": "lane-a", "requested_by": "merge-queue",
              "title": "merge の列から外された: f2", "note": "refused: adds red", "updated_at": None}]
    queue = {"active": ["f5"], "pending": [{"branch": "f6", "owner": "lane-b", "waiting_s": 3700},
                                          {"branch": "f7", "owner": "lane-b", "waiting_s": 60}]}
    found = task_watch.reds(tasks, {}, {}, rules, 0, queue)
    assert [(r["check"], r.get("agent")) for r in found] == [("merge_refused", "lane-a"), ("merge_queue_slow", "lane-b")]


def _queued(tmp):
    return [json.loads(f.read_text()) for f in (tmp / "wt" / "merge-queue" / "pending").glob("*.json")]


def test_a_merge_nobody_owns_is_not_queued(world):
    repo, origin, env, tmp = world
    branch(repo, "f1", {"b.txt": "b\n"})
    env.pop("KURA_AGENT_USER")
    r = subprocess.run(["bash", str(MERGE_LOCAL), "f1", "patch", "x"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "nobody is named" in r.stderr and not _queued(tmp)


def test_the_requester_is_found_in_order(world):
    repo, origin, env, tmp = world
    env.pop("KURA_AGENT_USER")
    git(repo, "checkout", "-q", "-b", "f1", "origin/main")
    (repo / "b.txt").write_text("b\n")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-q", "-m", "feat: f1\n\nLane: lane-trailer")
    git(repo, "checkout", "-q", "main")
    out = subprocess.run([sys.executable, str(QUEUE), "submit", "f1", "patch", "x", "--no-wait"], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    out = subprocess.run([sys.executable, str(QUEUE), "submit", "f1", "patch", "x", "--no-wait"],
                         env=dict(env, REVIEW_LANE_ID="lane-review"), capture_output=True, text=True, timeout=60)
    out = subprocess.run([sys.executable, str(QUEUE), "submit", "f1", "patch", "x", "--no-wait"],
                         env=dict(env, REVIEW_LANE_ID="lane-review", KURA_AGENT_USER="lane-user"), capture_output=True,
                         text=True, timeout=60)
    got = sorted((r["owner"], r["owner_from"]) for r in _queued(tmp))
    assert got == [("lane-review", "REVIEW_LANE_ID"), ("lane-trailer", "Lane: trailer"), ("lane-user", "KURA_AGENT_USER")]


def test_the_herdr_pane_names_the_requester(world):
    repo, origin, env, tmp = world
    env.pop("KURA_AGENT_USER")
    branch(repo, "f1", {"b.txt": "b\n"})
    fake = tmp / "herdr"
    fake.write_text('#!/bin/sh\necho \'{"result": {"agents": [{"pane_id": "w1:p2", "name": "lane-pane"}]}}\'\n')
    fake.chmod(0o755)
    out = subprocess.run([sys.executable, str(QUEUE), "submit", "f1", "patch", "x", "--no-wait"],
                         env=dict(env, HERDR_PANE_ID="w1:p2", HERDR_BIN_PATH=str(fake)), capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    assert [(r["owner"], r["owner_from"]) for r in _queued(tmp)] == [("lane-pane", "herdr pane")]


def _mig(rev, down):
    return {f"api/alembic/versions/{rev}_x.py": f'revision = "{rev}"\ndown_revision = {repr(down)}\n'}


def test_a_migration_number_main_or_the_queue_holds_is_refused(world):
    repo, origin, env, tmp = world
    branch(repo, "m1", _mig("0001", None))
    assert subprocess.run([sys.executable, str(QUEUE), "submit", "m1", "patch", "x", "--no-wait"], env=env,
                          capture_output=True, text=True, timeout=60).returncode == 0
    branch(repo, "m2", _mig("0001", None))                      # the same number as a queued request
    r = subprocess.run([sys.executable, str(QUEUE), "submit", "m2", "patch", "x", "--no-wait"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "revision 0001 is already m1, queued by lane-a" in r.stderr
    branch(repo, "m3", _mig("0002", "0001"))                    # next on top of the queued one: fine
    assert subprocess.run([sys.executable, str(QUEUE), "submit", "m3", "patch", "x", "--no-wait"], env=env,
                          capture_output=True, text=True, timeout=60).returncode == 0
    branch(repo, "m4", _mig("0003", "0001"))                    # a second child of 0001: two heads
    r = subprocess.run([sys.executable, str(QUEUE), "submit", "m4", "patch", "x", "--no-wait"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "two heads" in r.stderr and "after 0002" in r.stderr
    assert sorted(q["branch"] for q in _queued(tmp)) == ["m1", "m3"]


def test_no_suite_starts_while_the_thermal_guard_is_paused(tmp_path, monkeypatch):   # #417
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import merge_queue as mq
    st = tmp_path / "guard.json"
    assert mq.thermal_paused(st) is False                                           # no guard: not hot
    st.write_text(json.dumps({"paused": True, "observed_at": 1000}))
    assert mq.thermal_paused(st, now=1100) is True
    assert mq.thermal_paused(st, now=1000 + mq.THERMAL_FRESH_S + 1) is False         # a dead guard holds nothing
    st.write_text(json.dumps({"paused": False, "observed_at": 1000}))
    assert mq.thermal_paused(st, now=1100) is False
    st.write_text(json.dumps({"paused": True, "observed_at": time.time()}))
    monkeypatch.setattr(mq, "THERMAL_STATE", st)
    notes, slept = [], []
    monkeypatch.setattr(mq, "write_status", lambda p, active=None, note=None: notes.append(note))

    def sleep(s):
        slept.append(s)
        if len(slept) == 2:
            st.write_text(json.dumps({"paused": False, "observed_at": time.time()}))
    assert mq.wait_cool({}, sleep=sleep) == 2 * mq.THERMAL_POLL_S
    assert notes and "thermal guard is paused" in notes[0]


def test_a_pin_branch_is_tested_with_the_extension_it_pins(tmp_path, monkeypatch):   # kura #452
    """prepare() composes main's pins; staging a pin branch moves release/extension_sources.json. The suite runs only
    after the staged tree is composed at its own pins (no links: the units stay on main's) — 12-06 an extension pin
    passed on main's tree and brought an unregistered entry point into main."""
    m = _module()
    wt = tmp_path / "wt"; (wt / "scripts").mkdir(parents=True)
    (wt / "scripts" / "extension_sync.py").write_text("# --compose-only\n")
    calls = []
    def sh(args, **k):
        calls.append(args[1:3])
        rc = 1 if ("--compose-only" in args and (tmp_path / "fail").exists()) else 0
        return subprocess.CompletedProcess(args, rc, "", "no source repo for the extension" if rc else "")
    monkeypatch.setattr(m, "sh", sh); monkeypatch.setattr(m, "docs_only", lambda p: False)
    p = {"wt": wt, "tdir": tmp_path / "gate"}
    green, _, _ = m.suite(p, tmp_path / "main.json")
    assert green and calls[0] == ["scripts/extension_sync.py", "--compose-only"]
    assert calls[1][1] == "run"                                         # the suite ran after the compose
    (tmp_path / "fail").touch(); calls.clear()
    green, log, _ = m.suite(p, tmp_path / "main.json")
    assert not green and "could not be composed" in log and "no source repo" in log
    assert len(calls) == 1                                              # no suite on a tree that is not what it pins


def test_a_batch_that_changes_how_the_suite_runs_is_not_main_s_result(tmp_path):   # kura #538 (the lead 12-07)
    """It was judged by the gate copied before it; the next batch measures the new main itself."""
    m = _module()
    r = tmp_path / "r"
    r.mkdir()
    g = lambda *a: subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                                  capture_output=True, text=True).stdout.strip()
    g("init", "-q", "-b", "main")
    (r / "README").write_text("x")
    g("add", "-A"); g("commit", "-q", "-m", "base")
    base = g("rev-parse", "HEAD")
    (r / "docs.md").write_text("y")
    g("add", "-A"); g("commit", "-q", "-m", "docs")
    assert m.touches_test_env(r, base) == []
    (r / "scripts").mkdir()
    (r / "scripts" / "merge_test_gate.py").write_text("# moved the tree")
    g("add", "-A"); g("commit", "-q", "-m", "gate")
    assert m.touches_test_env(r, base) == ["scripts/merge_test_gate.py"]


def test_every_test_environment_file_named_exists():   # kura #538: the list must not rot
    m = _module()
    assert [f for f in m.TEST_ENV if not (ROOT / f).exists()] == []


def _q(env, *args, owner=None):
    e = dict(env, KURA_AGENT_USER=owner) if owner else env
    return subprocess.run([sys.executable, str(QUEUE), *args], env=e, capture_output=True, text=True, timeout=60)


def test_a_reserved_number_is_held_for_its_lane(world):   # #562: two lanes wrote 0288
    repo, origin, env, tmp = world
    branch(repo, "m1", _mig("0001", None))
    assert _q(env, "submit", "m1", "patch", "x", "--no-wait").returncode == 0
    assert _q(env, "next").stdout.strip() == "0002"
    r = _q(env, "reserve", "0002", "--name", "owner_actions", "--task", "490", owner="lane-b")
    assert r.returncode == 0 and "reserved for lane-b" in r.stdout
    assert _q(env, "next").stdout.strip() == "0003"
    r = _q(env, "reserve", "0002", "--name", "other", "--task", "1", owner="lane-c")      # held by another lane
    assert r.returncode == 2 and "reserved by lane-b" in r.stderr and "next free: 0003" in r.stderr
    r = _q(env, "reserve", "0003", "--down", "0001", "--name", "x", "--task", "1", owner="lane-c")   # 0001's second child
    assert r.returncode == 2 and "two heads" in r.stderr
    assert _q(env, "reserve", "0003", "--name", "teacher_keys", "--task", "565", owner="lane-c").returncode == 0
    branch(repo, "m2", _mig("0002", "0001"))                     # lane-c writes 0002 anyway: not queued
    r = _q(env, "submit", "m2", "patch", "x", "--no-wait", "--owner", "lane-c")
    assert r.returncode == 2 and "reserved by lane-b (#490, owner_actions)" in r.stderr
    assert _q(env, "submit", "m2", "patch", "x", "--no-wait", "--owner", "lane-b").returncode == 0   # its holder: fine
    r = _q(env, "release", "0003", owner="lane-b")
    assert r.returncode == 2 and "lane-c's" in r.stderr
    assert _q(env, "release", "0003", owner="lane-c").returncode == 0
    out = _q(env, "reservations").stdout
    assert "0002" in out and "0003" not in out.split("next free")[0]


def test_a_reservation_ends_when_its_number_is_on_main(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import merge_queue as mq
    p = {"reservations": tmp_path / "r.json"}
    mq.save_reservations(p, [{"revision": "0005", "down": "0004", "name": "a", "lane": "x", "task": 1},
                             {"revision": "0006", "down": "0005", "name": "b", "lane": "y", "task": 2}])
    left = mq.reservations(p, [{"revision": "0005", "down_revision": "0004", "file": "f"}])
    assert [r["revision"] for r in left] == ["0006"]
    assert mq.next_free([{"revision": "0005"}], [], left) == "0007"
