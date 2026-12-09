"""Only a registered file is an entry point (kura-ops #181, design kura-ops:docs/flow-design.md §4.3).

registry/commands.json declares the commands `kura <area> <verb>` runs. registry/commands-unregistered.txt lists the
entry points that existed unregistered when the registry began (12-05); it only shrinks — a new script with `__main__`
or an executable bit is registered, or this test fails. Walks the checkout as composed (cause composed_blind, #259).
"""
import json
import re
import pytest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import commands_registry as cr  # noqa: E402

ENTRIES = cr.entry_points()

#: the size of commands-unregistered.txt; lower it when lines go (register or archive), never raise it
UNREGISTERED_MAX = 0
LANES = {"primary-cc-kura-ops", "primary-cc-kura-tagger", "primary-cc-2", "trainer-cc-kura-comfy", "trainer-cc-kura-web",
         "trainer-cc-kura-comfy-lab", "nodeb-cc-kuralead"}


def test_every_entry_point_is_registered_or_on_the_shrinking_list():
    reg = {r["entry"] for r in cr.load()["entries"].values()}
    old = set(cr.unregistered())
    new = sorted(ENTRIES - reg - old)
    assert not new, (f"entry points nobody registered: {new} — add a row to {cr.REGISTRY} "
                     "(area verb → entry, does, owner_lane, mode, runs_as), or make it a module without __main__")


def test_the_unregistered_list_only_shrinks():
    old = cr.unregistered()
    assert old == sorted(set(old)), "sorted, one line each"
    assert len(old) <= UNREGISTERED_MAX, f"{cr.UNREGISTERED} grew to {len(old)}: register the new entry instead"
    reg = {r["entry"] for r in cr.load()["entries"].values()}
    gone = [e for e in old if e not in ENTRIES or e in reg]
    assert not gone, f"remove from {cr.UNREGISTERED} (archived, removed or registered): {gone}"


def test_rows_have_the_declared_shape():
    doc = cr.load()
    assert doc["schema"] == "commands/1"
    seen = set()
    for key, r in doc["entries"].items():
        assert re.fullmatch(r"[a-z][a-z0-9-]* [a-z][a-z0-9-]*", key), key
        assert (ROOT / r["entry"]).is_file(), f"{key}: no {r['entry']}"
        assert r["entry"] not in seen, f"{r['entry']} registered twice"
        seen.add(r["entry"])
        assert r["does"].strip() and r["owner_lane"] in LANES, key
        assert r["mode"] in ("read", "write", "confirm_then_write") and r["status"] in ("active", "deprecated", "archived")
        assert r["runs_as"] in ("manual", "unit", "work", "hook"), key
        assert (r["runs_as"] in ("unit", "work")) == bool(r.get("unit_ref")), f"{key}: unit_ref iff runs_as unit/work"


def test_what_a_repo_unit_runs_is_registered_as_run_by_it():
    rows = {r["entry"]: r for r in cr.load()["entries"].values()}
    missing = [f"{e} ({', '.join(u)})" for e, u in cr.unit_entries().items()
               if e in ENTRIES and (e not in rows or rows[e]["runs_as"] != "unit")]
    assert not missing, f"run by a repo unit but not registered as runs_as unit: {missing}"


def test_an_extension_registers_its_own_entry_points(tmp_path):
    (tmp_path / "registry/commands.d").mkdir(parents=True)
    (tmp_path / "registry/commands.json").write_text(json.dumps({"schema": "commands/1", "entries": {"a b": {"entry": "x"}}}))
    (tmp_path / "registry/commands.d/ext.json").write_text(json.dumps({"schema": "commands/1", "entries": {"c d": {"entry": "y"}}}))
    assert set(cr.load(tmp_path)["entries"]) == {"a b", "c d"}
    (tmp_path / "registry/commands.d/dup.json").write_text(json.dumps({"schema": "commands/1", "entries": {"a b": {"entry": "z"}}}))
    with pytest.raises(ValueError, match="already a row"):
        cr.load(tmp_path)


def test_a_kind_marks_what_is_rarely_run_but_needed():   # the lead 12-06 (#181): "no run in 30 days" is not death for these
    rows = cr.load()["entries"]
    for key, r in rows.items():
        assert r.get("kind") in (None, *cr.KINDS), f"{key}: kind {r.get('kind')!r} is not one of {sorted(cr.KINDS)}"
    assert rows["collector exchange-restore"]["kind"] == "restore"
    assert rows["library lanraragi-migrate"]["kind"] == "importer"
    assert rows["claim storage-backup"]["kind"] == "backup"
    assert not cr.may_archive_for_disuse(rows["collector exchange-restore"])
    assert cr.may_archive_for_disuse({"entry": "scripts/x.py"})
