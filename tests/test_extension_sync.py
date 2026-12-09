"""kuralead 2026-12-04: the composed extensions follow release/extension_sources.json on every checkout-pull tick."""
import json

import pytest
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import extension_sync as x  # noqa: E402


def _repo(tmp_path, pins, composed=None):
    (tmp_path / "release").mkdir(parents=True)
    (tmp_path / "release" / "extension_sources.json").write_text(json.dumps(
        {"schema": 1, "extensions": {k: {"commit": c, "version": "v"} for k, c in pins.items()}}))
    if composed is not None:
        (tmp_path / ".kura-extensions.json").write_text(json.dumps(
            {"schema": 1, "extensions": [{"id": k, "commit": c} for k, c in composed.items()]}))
    return tmp_path


def test_nothing_to_do_when_the_composed_extensions_are_the_pins(tmp_path):
    repo = _repo(tmp_path, {"exta": "a" * 40, "lora": "b" * 40}, {"exta": "a" * 40, "lora": "b" * 40})
    assert not x.out_of_date(repo)


def test_an_older_or_missing_composition_is_out_of_date(tmp_path):
    assert x.out_of_date(_repo(tmp_path / "1", {"exta": "a" * 40}, {"exta": "c" * 40}))
    assert x.out_of_date(_repo(tmp_path / "2", {"exta": "a" * 40}))
    assert not x.out_of_date(_repo(tmp_path / "3", {}))


def test_a_pinned_commit_is_checked_out_beside_the_source_without_switching_it(tmp_path, monkeypatch):
    src = tmp_path / "kura-demo"
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    for i in (1, 2):
        (src / "f").write_text(str(i))
        subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam" if i > 1
                        else "-qm", str(i)] + ([] if i > 1 else []), check=False)
        if i == 1:
            subprocess.run(["git", "-C", str(src), "add", "f"], check=True)
            subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "1"],
                           check=True)
    first = subprocess.run(["git", "-C", str(src), "rev-list", "--max-parents=0", "HEAD"], capture_output=True,
                           text=True).stdout.strip()
    head = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    monkeypatch.setenv("KURA_EXTENSION_SOURCE_DEMO", str(src))
    monkeypatch.setattr(x, "CACHE", tmp_path / "cache")
    tree = x.checkout("demo", first)
    assert (tree / "f").read_text() == "1"
    assert subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() == head
    assert x.checkout("demo", first) == tree          # reused, not added twice
    x.prune(set())
    assert not tree.exists()


def test_a_stable_link_follows_the_pin_and_the_previous_tree_survives_one_round(tmp_path, monkeypatch):
    """primary-cc-2 2026-12-05: units run an extension's tools from ~/.cache/kura-extensions/<id>, which follows the pin;
    the tree it pointed at before is kept until the next change, so a running script keeps its files."""
    monkeypatch.setattr(x, "CACHE", tmp_path)
    old, new = tmp_path / "lora-aaaaaaaaaaaa", tmp_path / "lora-bbbbbbbbbbbb"
    old.mkdir(); new.mkdir()
    assert x.link_current([old]) == set()
    assert (tmp_path / "lora").resolve() == old.resolve()
    assert x.link_current([new]) == {old}
    assert (tmp_path / "lora").resolve() == new.resolve() and (tmp_path / "lora").is_symlink()
    removed = []
    monkeypatch.setattr(x, "git", lambda path, *a, **k: removed.append(a[-1]))
    monkeypatch.setattr(x, "source_repo", lambda ext_id: tmp_path)
    x.prune({new, old})
    assert removed == []                       # the link itself and both trees stay
    x.prune({new})
    assert removed == [str(old)]
    (tmp_path / "exta").mkdir()                # a real directory under the link's name is left alone
    x.link_current([tmp_path / "exta-cccccccccccc"])
    assert (tmp_path / "exta").is_dir() and not (tmp_path / "exta").is_symlink()


def _pinned_tree(tmp_path, monkeypatch):
    """A source repo with two commits and the first one's pin tree under the cache, as checkout() leaves it."""
    src = tmp_path / "kura-demo"
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    commits = []
    for i in (1, 2):
        (src / "f").write_text(str(i))
        subprocess.run(["git", "-C", str(src), "add", "f"], check=True)
        subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", str(i)],
                       check=True)
        commits.append(subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True,
                                      text=True).stdout.strip())
    monkeypatch.setenv("KURA_EXTENSION_SOURCE_DEMO", str(src))
    monkeypatch.setattr(x, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(x, "STATUS", tmp_path / "state" / "kura-extension-trees.json")
    told = tmp_path / "told"
    notify = tmp_path / "deploy-notify"
    notify.write_text(f'#!/bin/sh\necho "$1" >> {told}\n')
    notify.chmod(0o755)
    monkeypatch.setattr(x, "NOTIFY", notify)
    return x.checkout("demo", commits[0]), commits, told


def test_a_pin_tree_moved_to_another_commit_is_red_told_once_and_left_alone(tmp_path, monkeypatch):
    """The lead 12-06: a pin test checked other commits out inside the live tree; the units ran unpinned code."""
    tree, (first, second), told = _pinned_tree(tmp_path, monkeypatch)
    want = {"demo": {"commit": first, "version": "v"}}
    assert x.tree_drift(want) == []
    subprocess.run(["git", "-C", str(tree), "checkout", "-q", "--detach", second], check=True)
    rows = x.tree_drift(want)
    assert [(r["name"], r["state"], r["observed"]) for r in rows] == [("demo", "moved", second)]
    assert "checkout" in rows[0]["last_move"]
    x.report(rows)
    x.report(rows)                                   # the same drift on the next tick is not told again
    assert told.read_text().count("demo moved") == 1
    status = json.loads(x.STATUS.read_text())
    assert status["schema"] == "kura-status/1" and status["state"] == "red" and status["rows"][0]["name"] == "demo"
    assert subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip() == second        # not put back by the check
    x.report([])
    assert json.loads(x.STATUS.read_text())["state"] == "ok"


def test_uncommitted_changes_in_a_pin_tree_are_red(tmp_path, monkeypatch):
    tree, (first, _), _ = _pinned_tree(tmp_path, monkeypatch)
    (tree / "f").write_text("edited in place")
    (tree / "__pycache__").mkdir()                   # untracked files (a run's caches) are not a change
    rows = x.tree_drift({"demo": {"commit": first, "version": "v"}})
    assert [(r["state"], r["changed_files"]) for r in rows] == [("dirty", 1)]


def test_the_tick_composes_nothing_from_a_moved_tree(tmp_path, monkeypatch):
    tree, (first, second), _ = _pinned_tree(tmp_path, monkeypatch)
    subprocess.run(["git", "-C", str(tree), "checkout", "-q", "--detach", second], check=True)
    monkeypatch.setattr(x, "pins", lambda repo=x.REPO: {"demo": {"commit": first, "version": "v"}})
    monkeypatch.setattr(x, "out_of_date", lambda repo=x.REPO: (_ for _ in ()).throw(AssertionError("composed")))
    assert x.main() == 3


def test_the_lifecycle_dashboard_shows_the_drift(tmp_path):
    from api.services import lifecycle_health as lh
    f = tmp_path / "s.json"
    assert lh.extension_trees(f)["state"] == "unmeasured"
    f.write_text(json.dumps({"schema": "kura-status/1", "rows": [{"name": "demo", "state": "moved"}]}))
    assert lh.extension_trees(f)["state"] == "red"
    f.write_text(json.dumps({"schema": "kura-status/1", "rows": []}))
    assert lh.extension_trees(f)["state"] == "ok"


def test_compose_only_composes_the_trees_own_pins_and_never_moves_the_units_links(tmp_path, monkeypatch):
    """kura #452: the merge queue's staged tree carries a pin branch's pins before main does. Its suite must run on
    what the pin brings, while ~/.cache/kura-extensions/<id> (the units' path) stays on main's pins."""
    repo = _repo(tmp_path / "wt", {"exta": "a" * 40}, {"exta": "c" * 40})
    (repo / "scripts").mkdir()
    (repo / "scripts" / "compose_extensions.py").write_text(
        "import json,sys\nr=sys.argv[sys.argv.index('--runtime')+1]\n"
        "open(r+'/.kura-extensions.json','w').write(json.dumps({'extensions':[{'id':'exta','commit':'a'*40}]}))\n")
    tree = tmp_path / "exta-aaaaaaaaaaaa"; tree.mkdir()
    checked = []
    monkeypatch.setattr(x, "checkout", lambda ext, commit: checked.append((ext, commit)) or tree)
    monkeypatch.setattr(x, "link_current", lambda *a: pytest.fail("compose-only moved the units' links"))
    monkeypatch.setattr(x, "prune", lambda *a: pytest.fail("compose-only pruned trees"))
    assert x.compose_only(repo) == 0
    assert checked == [("exta", "a" * 40)] and not x.out_of_date(repo)
    assert x.compose_only(repo) == 0 and len(checked) == 1          # at its pins already: nothing done


def test_compose_only_says_why_when_a_pin_has_no_source(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"exta": "a" * 40}, {"exta": "c" * 40})
    def none(ext, commit):
        raise LookupError("no source repo for exta")
    monkeypatch.setattr(x, "checkout", none)
    assert x.compose_only(repo) == 2
