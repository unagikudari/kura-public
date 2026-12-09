"""The product's fact registry (schema/facts.json) — one fact, one place, one writer, enforced (owner 2026-12-05:
『SoT が散っていることは重複・矛盾・無駄の温床となる』; 『設計の SoT は git であり、データの SoT はきちんと設計された DB にある』).

Fails from the start: the registry's shape, a place listed twice, a source that is not a database place, a legacy place
past its date, an SQL write to a source table from code that is not its declared writer, a known copy of a fact's
values outside its writer, and a product data file claimed as a source.
Coverage (every table at migration head, every product data file and every KURA_* setting the product reads is listed
somewhere) reports only until coverage_enforced_from, then fails: a commit that adds a table, a data file or a setting
does not pass until it says which fact that place holds — and if that fact is already listed, the new place is a second
place: derived from the source (with the code that makes it) or not made at all.
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_registry():
    """Core registry plus composed fragments (schema/facts.d/*.json, the same
    fragment pattern as registry/commands.d): extension fragments attach
    writer/readers to core sot entries by id; ops fragments extend sections.
    Absent fragments (public tree) leave the core view, whose extension
    entries carry a pointer writer instead."""
    reg = json.loads((ROOT / "schema/facts.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in reg["facts"]}
    frag_dir = ROOT / "schema/facts.d"
    if frag_dir.exists():
        for f in sorted(frag_dir.glob("*.json")):
            frag = json.loads(f.read_text(encoding="utf-8"))
            assert frag.get("schema") == reg["schema"], f"{f}: schema mismatch"
            seen = set()
            for entry in frag.get("facts", []):
                core = by_id.get(entry["id"])
                assert core is not None, f"{f}: unknown fact {entry['id']}"
                assert entry["id"] not in seen, f"{f}: fact {entry['id']} twice in one fragment"
                seen.add(entry["id"])
                if "writer" in entry:
                    have = core["writer"]["via"]
                    extra = [v for v in entry["writer"]["via"] if v not in have]
                    core["writer"]["via"] = have + extra
                if "moving_to" in entry:
                    core["moving_to"] = entry["moving_to"]
                if entry.get("readers"):
                    have = core.get("readers", [])
                    core["readers"] = have + [r for r in entry["readers"] if r not in have]
            for section in ("infra", "leaving", "design", "undecided"):
                reg.setdefault(section, []).extend(frag.get(section, []))
    return reg


REG = _load_registry()
TODAY = dt.date.today()

SOURCE_KINDS = {"table", "column", "rows"}          # the database (cross-project facts are not in this registry)
PLACE_KINDS = SOURCE_KINDS | {"file", "const", "env"}
ROLES = {"derived", "cache", "legacy"}
CODE = ("api", "tagger", "scripts", "database", "ontology")
DATA_FILE_GLOBS = ("api/**/*.json", "tagger/**/*.json", "database/**/*.json", "ontology/**/*.json", "release/*.json")
DATA_FILE_SKIP = re.compile(r"(^|/)(fixtures?|tests?)/|(^|/)package(-lock)?\.json$|^tagger/deploy/")


def _places():
    """(section, fact id or None, place) for every place the registry names."""
    for f in REG["facts"]:
        yield "sot", f["id"], f["sot"]
        for p in f.get("other_places", []):
            yield p["role"], f["id"], p
    for section in ("infra", "leaving", "design", "undecided"):
        for p in REG.get(section, []):
            yield section, None, p


def _key(p):
    return (p["kind"], p["ref"], p.get("where", ""))


def _tracked(*globs):
    out = subprocess.run(["git", "ls-files", "--", *globs], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f]


# --- 1. shape ------------------------------------------------------------------------------------------------------

def test_shape():
    assert REG["schema"] == "kura-fact-registry/1"
    dt.date.fromisoformat(REG["coverage_enforced_from"])
    ids = [f["id"] for f in REG["facts"]]
    assert len(ids) == len(set(ids)), "a fact id appears twice"
    for f in REG["facts"]:
        where = f"fact {f['id']}"
        assert re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_.]+", f["id"]), f"{where}: id is <area>.<name>"
        assert f.get("fact", "").strip(), f"{where}: say the fact in one sentence"
        assert f["sot"]["kind"] in SOURCE_KINDS, (
            f"{where}: the source is a database place ({sorted(SOURCE_KINDS)}), not {f['sot']['kind']!r} — "
            "data lives in the database; a file, constant or setting can only be derived from it (owner 2026-12-05)")
        assert f["writer"].get("who") and f["writer"].get("via"), f"{where}: name the one writer and the code it writes through"
        for p in f.get("other_places", []):
            assert p["kind"] in PLACE_KINDS, f"{where}: unknown place kind {p['kind']!r}"
            assert p.get("role") in ROLES, f"{where}: {p['ref']}: a second place is derived, cache or legacy — never another source"
            if p["role"] in ("derived", "cache"):
                assert p.get("from"), f"{where}: {p['ref']}: say what makes it from the source (from)"
            else:
                assert p.get("until") and p.get("why"), f"{where}: {p['ref']}: a legacy place needs until and why"
                dt.date.fromisoformat(p["until"])
    for section in ("infra", "leaving", "design", "undecided"):
        for p in REG.get(section, []):
            assert p["kind"] in PLACE_KINDS and p.get("why"), f"{section}: {p}"


# --- 1b. product places only -----------------------------------------------------------------------------------------

def _extension_repos():
    ext = json.loads((ROOT / "release/extension_sources.json").read_text(encoding="utf-8"))["extensions"]
    return {v["repository"].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") for v in ext.values()}


def _product_path(ref, tracked):
    """A repository path (file, glob or directory prefix) that exists, or <extension repository>:<path>."""
    head = ref.split(":", 1)
    if len(head) == 2 and head[0] in _extension_repos():
        return True
    path = ref.split(":", 1)[0]                     # a constant is <path>:<NAME>
    return any(t == path or fnmatch.fnmatch(t, path) or (path.endswith("/") and t.startswith(path)) for t in tracked)


def test_refs_name_product_places_only():
    """This house's places of a fact (its machines, home directories, its other repositories) are kept in the
    operations registry under the same fact id — the product's registry names only what a public install has."""
    tracked = _tracked()
    bad = []
    for section, fid, p in _places():
        if p["kind"] in ("file", "const") and not _product_path(p["ref"], tracked):
            bad.append((section, fid, p["ref"]))
    for f in REG["facts"]:
        for v in f["writer"]["via"]:
            if not _product_path(v, tracked):
                bad.append(("writer", f["id"], v))
        for r in f.get("readers", []):
            if " " not in r and ("/" in r or r.endswith(".py")) and not _product_path(r, tracked):
                bad.append(("reader", f["id"], r))
    assert not bad, ("not a product place (a path in this repository or <extension repository>:<path>) — keep this "
                     f"house's places in the operations registry under the same fact id: {bad}")


# --- 2. one place, one fact -----------------------------------------------------------------------------------------

def test_a_place_holds_one_fact():
    seen = {}
    for section, fid, p in _places():
        k = _key(p)
        assert k not in seen, f"{k} is listed twice ({seen[k]} and {section} {fid}) — one place holds one fact"
        seen[k] = f"{section} {fid}"


# --- 4. a move does not stall unseen --------------------------------------------------------------------------------

def test_no_legacy_place_is_past_its_date():
    late = [(fid, p["ref"], p["until"]) for role, fid, p in _places()
            if role == "legacy" and dt.date.fromisoformat(p["until"]) < TODAY]
    assert not late, ("legacy places past their date — finish the move, or extend `until` in schema/facts.json with "
                      f"the reason in the commit: {late}")


# --- 5. one writer --------------------------------------------------------------------------------------------------

def test_only_the_writer_writes_the_source_table():
    files = _tracked(*(f"{d}/**/*.py" for d in CODE), *(f"{d}/*.py" for d in CODE))
    bad = []
    for f in REG["facts"]:
        if f["sot"]["kind"] not in ("table", "rows"):
            continue
        schema, _, table = f["sot"]["ref"].rpartition(".")
        # a table in another schema (collector_next.tag) is not public's table of the same name (tag)
        qualifier = rf"{re.escape(schema)}\." if schema else r"(\w+\.)?"
        write = re.compile(rf"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+{qualifier}{re.escape(table)}\b", re.I)
        for path in files:
            if any(path.startswith(v) for v in f["writer"]["via"]):
                continue
            if write.search((ROOT / path).read_text(encoding="utf-8", errors="replace")):
                bad.append((f["id"], path))
    assert not bad, f"code that is not the declared writer writes a source table (add it to writer.via only if it is the writer): {bad}"


def test_known_copies_of_a_fact_stay_with_their_writer():
    files = _tracked(*(f"{d}/**/*.py" for d in CODE), *(f"{d}/*.py" for d in CODE))
    bad = []
    for f in REG["facts"]:
        allowed = set(f["writer"]["via"]) | {p["ref"].split(":")[0] for p in f.get("other_places", [])}
        for pattern in f.get("copy_patterns", []):
            rx = re.compile(pattern, re.S)
            for path in files:
                if path in allowed or any(path.startswith(v) for v in f["writer"]["via"]):
                    continue
                code = "\n".join(line for line in (ROOT / path).read_text(encoding="utf-8", errors="replace").splitlines()
                                  if not line.lstrip().startswith("#"))      # a comment naming the values is not a copy
                if rx.search(code):
                    bad.append((f["id"], path))
    assert not bad, f"a copy of a fact's values outside its places — read the source instead: {bad}"


# --- 7. a data file is never a source -------------------------------------------------------------------------------

def test_no_file_is_a_source():
    assert not [f["id"] for f in REG["facts"] if f["sot"]["kind"] in ("file", "const", "env")]


# --- 3. coverage ----------------------------------------------------------------------------------------------------

def _table_of(p):
    """The table a database place is in: `t`, `schema.t`; a column `t.c` / `schema.t.c` is in its table."""
    return p["ref"].rsplit(".", 1)[0] if p["kind"] == "column" else p["ref"]


def _listed(kind, name):
    for _, _, p in _places():
        if kind == "table" and p["kind"] in SOURCE_KINDS and _table_of(p) == name:
            return True
        if kind != "table" and p["kind"] == kind and (p["ref"] == name or (kind == "file" and fnmatch.fnmatch(name, p["ref"]))):
            return True
    return False


def _report_or_fail(what, missing):
    if not missing:
        return
    msg = (f"{len(missing)} {what} not in schema/facts.json — say which fact each holds (sot, or derived/legacy of a "
           f"listed fact, or infra/design/leaving):\n  " + "\n  ".join(sorted(missing)))
    if TODAY >= dt.date.fromisoformat(REG["coverage_enforced_from"]):
        pytest.fail(msg)
    print(f"\n[fact-registry] report only until {REG['coverage_enforced_from']}: {msg}")


def test_every_data_file_is_listed():
    files = [f for f in _tracked(*DATA_FILE_GLOBS) if not DATA_FILE_SKIP.search(f)]
    _report_or_fail("product data files", [f for f in files if not _listed("file", f)])


def test_every_setting_the_product_reads_is_listed():
    found = set()
    for path in _tracked(*(f"{d}/**/*.py" for d in ("api", "tagger")), "web/src/**/*.ts", "web/src/**/*.svelte"):
        found |= set(re.findall(r"\bKURA_[A-Z0-9_]+\b", (ROOT / path).read_text(encoding="utf-8", errors="replace")))
    _report_or_fail("KURA_* settings", [k for k in found if not _listed("env", k)])


INTO_KINDS = {"table", "planned", "outside"}
MERGE_KINDS = {"table", "column", "env", "proposed"}


def test_decided_consolidations_are_well_formed():
    """The lead's rulings on concepts proposed under several names (kura-design-map §0): one place each goes into."""
    ids = [c["id"] for c in REG.get("decided", [])]
    assert len(ids) == len(set(ids)), "a decided id appears twice"
    for c in REG.get("decided", []):
        where = f"decided {c['id']}"
        assert re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_.]+", c["id"]), f"{where}: id is <area>.<name>"
        assert c.get("decision", "").strip(), f"{where}: say the decision in one sentence"
        assert c["into"]["kind"] in INTO_KINDS and c["into"]["ref"], f"{where}: into is one of {sorted(INTO_KINDS)}"
        assert c["merges"], f"{where}: name what merges into it"
        for m in c["merges"]:
            assert m["kind"] in MERGE_KINDS and m["ref"], f"{where}: {m}: merges are {sorted(MERGE_KINDS)}"
            if m["kind"] == "proposed":
                assert m.get("proposed_in"), f"{where}: {m['ref']}: say which survey proposed it"
        d = c["decided"]
        assert d.get("by") and d.get("task") and d.get("ref"), f"{where}: who decided, the task and where it is written"
        dt.date.fromisoformat(d["on"])


def _decided_tables():
    for c in REG.get("decided", []):
        for p in [c["into"], *c["merges"]]:
            if p["kind"] == "table":
                yield p["ref"]


def test_every_table_is_listed_and_every_source_exists():
    """Against the schema a fresh install has: the baseline and every migration (tests/full_schema.py)."""
    import full_schema
    from urllib.parse import parse_qs, urlsplit
    with full_schema.cluster() as (home, port):
        url = full_schema.load(home, port, head=True)
        u = urlsplit(url); q = parse_qs(u.query)
        out = subprocess.run([str(full_schema.BIN / "psql"), "-h", q["host"][0], "-p", q["port"][0], "-U", "postgres",
                              "-d", u.path.lstrip("/"), "-Atc",
                              "SELECT CASE schemaname WHEN 'public' THEN '' ELSE schemaname||'.' END||tablename "
                              "FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"],
                             capture_output=True, text=True, check=True).stdout
    tables = {t for t in out.split("\n") if t}
    gone = sorted(({_table_of(p) for _, _, p in _places() if p["kind"] in SOURCE_KINDS} | set(_decided_tables())) - tables)
    assert not gone, f"schema/facts.json names tables a fresh install does not have: {gone}"
    _report_or_fail("tables", [t for t in tables if not _listed("table", t)])
