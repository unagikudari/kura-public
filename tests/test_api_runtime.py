"""kura #441: kura-api's runtime follows api/requirements.lock — built beside, the link flipped, the reload moves workers."""
import json
from types import SimpleNamespace

import pytest

from scripts import api_runtime as m


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = tmp_path / "repo"; (repo / "api").mkdir(parents=True)
    (repo / "api/requirements.lock").write_text("uvicorn==0.54.0\n")
    rt = tmp_path / "runtimes"; old = rt / "legacy-1"; old.mkdir(parents=True)
    link = rt / "1.247.0"; link.symlink_to("legacy-1")
    monkeypatch.setattr(m, "STATE", tmp_path / "state.json")
    calls = []
    def run(args, **k):
        calls.append(args)
        out = f"{{ path={link}/bin/python ; argv[]=… }}" if args[:3] == ["systemctl", "--user", "show"] else ""
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    def build(mark, repo_, run_, runtimes):
        t = runtimes / f"lock-{mark}"; t.mkdir(exist_ok=True); (t / m.MARK_FILE).write_text(mark); return t
    monkeypatch.setattr(m, "build", build)
    versions = {"legacy-1": "0.54.0"}
    monkeypatch.setattr(m, "version_of", lambda py, mod, run=None: versions.get(py.parent.parent.name, "0.54.0"))
    told = []
    monkeypatch.setattr(m, "notify", lambda text, run=None: told.append(text))
    return SimpleNamespace(repo=repo, rt=rt, old=old, link=link, run=run, calls=calls, versions=versions, told=told)


def test_a_new_lock_is_built_beside_and_the_link_flipped(world):
    out = m.ensure(world.repo, world.run, world.rt, is_canonical=True)
    mark = m.lock_mark(world.repo)
    assert out["state"] == "switched" and world.link.resolve().name == f"lock-{mark}"
    assert (world.rt / "current").resolve().name == f"lock-{mark}"
    assert not any(c[:3] == ["systemctl", "--user", "restart"] for c in world.calls)
    assert m.rollback()["state"] == "rolled_back" and world.link.resolve() == world.old


def test_the_same_lock_changes_nothing(world):
    (world.old / m.MARK_FILE).write_text(m.lock_mark(world.repo))
    assert m.ensure(world.repo, world.run, world.rt, is_canonical=True)["state"] == "ok"
    assert world.link.resolve() == world.old


def test_a_new_uvicorn_on_the_canonical_node_is_red_and_left_for_the_owner(world):
    world.versions["legacy-1"] = "0.53.0"
    out = m.ensure(world.repo, world.run, world.rt, is_canonical=True)
    assert out["state"] == "uvicorn_changed_needs_restart" and world.link.resolve() == world.old
    assert world.told and "0.53.0 -> 0.54.0" in world.told[0] and "owner" in world.told[0]


def test_a_new_uvicorn_on_a_replica_restarts_it(world):
    world.versions["legacy-1"] = "0.53.0"
    assert m.ensure(world.repo, world.run, world.rt, is_canonical=False)["state"] == "restarted_replica"
    assert ["systemctl", "--user", "restart", "kura-api.service"] in world.calls


def test_a_link_the_unit_names_but_that_is_not_there_is_made(world):
    world.link.unlink()
    out = m.ensure(world.repo, world.run, world.rt, is_canonical=False)
    assert out["state"] == "linked" and world.link.resolve().name.startswith("lock-")


def test_a_plain_directory_is_left_alone(world):
    world.link.unlink(); world.link.mkdir()
    assert m.ensure(world.repo, world.run, world.rt, is_canonical=False)["state"] == "not_linked"


def test_deps_warnings_are_counted(monkeypatch):
    lines = "\n".join(["[deps] venv が … 3 件"] * 5 + ["[deps]   - mcp", "other"])
    assert m.deps_warnings(run=lambda *a, **k: SimpleNamespace(stdout=lines)) == 5
