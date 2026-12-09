import json

from api.tagger_core import review_refill as refill


def test_shortfall_reasons_distinguish_training_and_prediction():
    assert refill.support_trigger("serving_quality_failed:prediction_support") == (False, True)
    assert refill.support_trigger("hold: insufficient_human_split_support") == (True, False)
    assert refill.support_trigger("serving_quality_failed:precision") == (False, False)


def test_support_candidates_follow_required_polarities():
    rows = [{"post_id": i, "tagged": yes} for i, yes in enumerate((False, True, False, True))]
    def picked(positive, negative):
        return [r["post_id"] for r in refill.support_order(rows, dict(positive=positive, negative=negative))]
    assert picked(3, 0) == [1, 3]
    assert picked(0, 3) == [0, 2]
    assert picked(3, 1) == [1, 0, 3, 2]
    assert picked(1, 3) == [0, 1, 2, 3]


def test_support_documents_bind_images_and_retire_legacy_predecessor():
    documents = refill.support_documents("no_humans", "f" * 64, [(4, "a" * 64, True)], "e" * 64)
    blobs = {
        refill.digest(item) + ".json": json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
        for item in documents
    }
    old, current = sorted(refill.parse_queues(blobs, canonical=True), key=lambda q: q["schema"])
    assert old["superseded_by"] == current["queue_sha256"]
    assert current["purpose"] == "training_support"
    assert current["media_sha256"] == {"4": "a" * 64}
    refill.review_lanes([current], set())
    assert current["review_lane"] == "lifecycle"


def test_needed_sets_come_before_routine_ones_and_a_just_answered_tag_waits():
    """owner 2026-11-29: once the needed part is done, other tags should be suggested — the stopped
    and over-assigned tags first, and the tag just answered does not come straight back."""
    sql = refill.CANDIDATES
    assert sql.index("ORDER BY candidates.priority") < sql.index("CASE c.name WHEN 'sex_act' THEN 0 WHEN 'general' THEN 1 WHEN 'character' THEN 3")
    assert "1 AS priority" in sql and "'open_candidate', n.tag_id, n.tag_id, n.name, 2" in sql
    assert refill.COOLDOWN_S >= 3600 and set(refill.NEEDED_SOURCES) == {"registration", "overassigned", "need"}
    assert "context_posts" in refill.EXAMPLES


def test_an_overassigned_recheck_counts_as_needed():
    from api.services.dashboard_review_catalog import classify, goal, NEEDED_LABELS
    row = {"tag": "t", "purpose": "historical_label_recheck", "cohort_kind": None, "review_kind": "recheck",
           "schema_version": 2, "lane": None, "provenance_kind": "overassigned_recheck"}
    _, _, label = classify(row)
    assert label in NEEDED_LABELS
    assert goal([{"label": label, "remaining": 12}, {"label": "再確認", "remaining": 5}]) == {
        "needed_images": 12, "optional_images": 5}


def test_boundary_images_alternate_sides_closest_first():
    scores = [(1, 0.95), (2, 0.61), (3, 0.58), (4, 0.10), (5, 0.66), (6, 0.52)]
    assert refill.boundary_order(scores, 0.6, 4) == [2, 3, 5, 6]


def test_a_priority_boundary_set_counts_as_needed():
    from api.services.dashboard_review_catalog import classify, NEEDED_LABELS
    row = {"tag": "no_humans", "purpose": "historical_label_recheck", "cohort_kind": None, "review_kind": "recheck",
           "schema_version": 2, "lane": None, "provenance_kind": "priority_boundary"}
    assert classify(row)[2] in NEEDED_LABELS


def test_declared_overassignment_checks_mix_strata_and_count_as_needed():
    """kuralead 2026-11-30: bestiality (all machine-assigned) is checked against the partners that should not
    carry it, mixed across strata, as needed sets."""
    checks = refill.read_checks()
    names = [s["name"] for s in checks["bestiality"]["strata"]]
    assert names == ["monster", "tentacles", "goblin_orc_slime", "anthro", "1boy_only"]
    assert all(s["any"] for s in checks["bestiality"]["strata"])
    assert [s["name"] for s in checks["ass-to-ass"]["strata"]] == [
        "animal_partner", "from_behind", "on_back", "on_side", "prone", "all_fours", "double_dildo", "humans_other"]
    assert refill.interleave([[1, 2, 3], [4], [5, 6]]) == [1, 4, 5, 2, 6, 3]
    assert checks["ass-to-ass"]["examples"] == [1697166] and "ORDER BY v.ord" in refill.EXAMPLES_UNASKED
    assert refill.read_checks("/nonexistent.json") == {}
    assert "NOT EXISTS" in refill.STRATUM and "asked" in refill.STRATUM


def test_child_age_checks_keep_learning_excluded_and_hidden_images():
    """kuralead 2026-11-30: the 500-image child set showed 34 — the learning exclusion dropped pool 11439, the very
    images the owner checks. Age checks drop deleted posts only; training sets keep every exclusion."""
    from api.services.human_review import is_age_check
    assert is_age_check({"purpose": "historical_label_recheck", "tag": "child"})
    assert not is_age_check({"purpose": "historical_label_recheck", "tag": "bestiality"})
    assert not is_age_check({"purpose": "training_support", "tag": "child"})


def test_many_absent_labels_do_not_hold_a_tag_short_of_positives():
    """kuralead 2026-12-01: condom_on_penis has 2,240 human negatives and 11 positives; the >=500-absent hold
    kept its positive-side support set from ever being made."""
    import asyncio
    from api.tagger_core import review_refill as rr

    class Result:
        def __init__(self, row): self.row = row
        def mappings(self): return self
        def one_or_none(self): return self.row
        def all(self): return []                       # the evaluation-audit ids (read once a minute, ac60e98d)

    class DB:
        def __init__(self, row): self.row = row
        async def execute(self, *a, **k): return Result(self.row)

    row = {"tag_id": 1, "rejected_reason": "insufficient_human_split_support"}
    assert asyncio.run(rr.short_of_positives(DB({"positive": 29, "negative": 0}), row)) is True
    assert asyncio.run(rr.short_of_positives(DB({"positive": 0, "negative": 69}), row)) is False
    assert asyncio.run(rr.short_of_positives(DB({"positive": 29, "negative": 0}),
                                             dict(row, rejected_reason="floor_rejected"))) is False


def test_refill_yields_only_its_own_unanswered_optional_sets(tmp_path, monkeypatch):
    """kuralead 2026-12-01: optional rechecks filled the 20 slots while sets that unblock learning waited. Needed
    and optional are what the owner's review screen says (NEEDED_LABELS)."""
    import asyncio
    from datetime import datetime, timezone
    from api.tagger_core import review_refill as rr

    path = tmp_path / "made.json"
    rr.record_made({"a" * 64: {"tag": "food"}, "c" * 64: {"tag": "bestiality"}, "d" * 64: {"tag": "pig"}}, path)
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def row(ref, tag, answered=0, **kw):
        return dict({"queue_sha256": ref, "tag": tag, "purpose": "historical_label_recheck", "total": 12,
                     "answered": answered, "schema_version": 2, "lane": "lifecycle", "review_kind": "recheck",
                     "cohort_kind": None, "provenance_kind": "historical_human_training", "created_at": t}, **kw)

    population = [row("a" * 64, "food"),                                         # optional, unanswered: yields
                  row("c" * 64, "bestiality", provenance_kind="overassigned_recheck"),   # needed: stays
                  row("d" * 64, "pig", answered=3),                                # answered: stays
                  row("e" * 64, "child", review_kind="age_check"),                # not ours / age check: stays
                  row("f" * 64, "bar_censor")]                                     # hand-registered: stays
    executed = []

    class Result:
        def scalar_one_or_none(self): return 7

    class DB:
        async def execute(self, sql, params=None):
            executed.append(params)
            return Result()

    async def needed_waits(db, ordinary_limit=None):
        return {}, [{"tag": "bar", "purpose": "training_support", "deficits": {"positive": 3}}]

    monkeypatch.setattr(rr, "prepare", needed_waits)
    retired = asyncio.run(rr.yield_optional_to_needed(DB(), made=rr.load_made(path), blocked={"bar"},
                                                      population=population))
    assert retired == ["a" * 64]

    async def only_optional_waits(db, ordinary_limit=None):
        return {}, [{"tag": "food"}]

    monkeypatch.setattr(rr, "prepare", only_optional_waits)
    assert asyncio.run(rr.yield_optional_to_needed(DB(), made=rr.load_made(path), blocked=set(),
                                                   population=population)) == []


def test_a_tag_whose_class_sits_in_one_group_gets_no_more_sets(tmp_path, monkeypatch):
    # kuralead 2026-12-02: dildo_riding held 179 of 198 negatives in one group; more answers cannot split it.
    import json as _json
    from api.tagger_core import review_refill as rr
    from api.tagger_core import learning_artifacts as la
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    root = la.job_root("t", 1); root.mkdir(parents=True)
    gt = ([{"id": i, "verdict": "negative", "derived_from": "human_correction"} for i in range(60)]
          + [{"id": 100 + i, "verdict": "positive", "derived_from": "human_correction"} for i in range(25)])
    nodes = list(range(60)) + [100 + i for i in range(25)]
    edges = [[i, i + 1] for i in range(54)]          # 55 negatives in one connected group
    (root / "snapshot.json").write_text(_json.dumps({"status": "blocked", "gt": gt, "graph_nodes": nodes, "graph_edges": edges}))
    found = rr.one_group_dominates("t", 1)
    assert found == {"negative": (55, 60)}
    (root / "snapshot.json").write_text(_json.dumps({"status": "blocked", "gt": gt, "graph_nodes": nodes, "graph_edges": []}))
    assert rr.one_group_dominates("t", 1) is None
    assert rr.one_group_dominates("absent", 9) is None


def test_acts_and_situations_come_before_characters_which_are_capped():
    """kuralead 2026-12-04 (owner 「キャラクター判定ばっかり来ている」「重要なのはシチュエーション」)."""
    assert "CASE c.name WHEN 'sex_act' THEN 0 WHEN 'general' THEN 1 WHEN 'character' THEN 3 ELSE 2 END" in refill.CANDIDATES
    assert int(refill.REGISTRY_CAPACITY * refill.CHARACTER_SHARE) == 4
    import inspect
    src = inspect.getsource(refill.prepare)
    assert 'row.get("category") == "character" and open_characters >= character_cap' in src


def test_the_suspect_list_is_read_and_each_entry_says_why(tmp_path):
    suspects = refill.read_suspects()
    assert "golden_shower" in suspects and "hetero" in suspects
    assert all(entry.get("reason") and entry.get("source") and entry.get("since") for entry in suspects.values())
    (tmp_path / "s.json").write_text("not json")
    assert refill.read_suspects(tmp_path / "s.json") == {}


def test_untagged_room_is_small_and_shrinks_when_a_route_is_mostly_absent():
    """kuralead 2026-12-04 (owner 「notを積むだけの作業になっていた」): neighbour/cue-only images at most 2 per set, a
    score-boundary set at most half untagged, and half that again for a route whose answers are under 30 % present."""
    assert refill.UNTAGGED_EXAMPLE_CAP == 2 and int(refill.REVIEW_BATCH_SIZE * refill.BOUNDARY_UNTAGGED_SHARE) == 6
    assert refill.capped_by_rate(2, 68, 0) == 1           # cue/neighbour since 12-02: 0 of 68 present
    assert refill.capped_by_rate(6, 31, 0) == 3           # score boundary: 0 of 31
    assert refill.capped_by_rate(2, 20, 0) == 2           # too few answers to judge
    assert refill.capped_by_rate(6, 100, 40) == 6         # 40 % present keeps its room
    assert refill.cap_untagged([1, 2, 3, 4, 5], tagged={2, 4}, room=1) == [1, 2, 4]
    assert "least(CAST(:limit AS int), CAST(:untagged AS int))" in refill.EXAMPLES


def test_the_evaluation_sample_asks_few_predicted_absent_images():
    """② the predicted-absent stratum stays at the 10 a recall estimate needs (4,672 such answers before 12-02, 4 present)."""
    from api.tagger_core.canonical_evaluation import PRODUCTION_SAMPLE
    assert PRODUCTION_SAMPLE["predicted_absent"] <= 10


def test_route_caps_are_cached_for_an_hour(tmp_path, monkeypatch):
    import asyncio, json
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    calls = []

    class Rows:
        def mappings(self):
            return self

        def all(self):
            return [{"route": "example", "n": 68, "present": 0}]

    class Db:
        async def execute(self, *a, **k):
            calls.append(1)
            return Rows()

    caps = asyncio.run(refill.route_caps(Db(), now=1000.0))
    assert caps["untagged_example"] == 1 and caps["untagged_boundary"] == 6
    assert asyncio.run(refill.route_caps(Db(), now=1000.0 + 600))["untagged_example"] == 1 and calls == [1]
    assert json.loads((tmp_path / "kura-tagger/review-route-rates.json").read_text())["caps"]["rates"]["example"]["n"] == 68


def test_a_suspect_since_is_bound_as_a_date(monkeypatch):
    """1.436.0 passed the text '2026-12-04' to CAST(:since AS date); asyncpg refused it and every refill failed."""
    import asyncio, datetime
    seen = []

    class Res:
        def scalar(self):
            return 1 if not seen else True

    class Db:
        async def execute(self, stmt, params=None):
            if params and "since" in params:
                seen.append(params["since"])
            return Res()

    monkeypatch.setattr(refill, "read_suspects", lambda: {"t": {"since": "2026-12-04"}, "bad": {"since": "x"}})
    assert asyncio.run(refill.declared_suspects(Db(), set(), set(), 2)) == []
    assert seen == [datetime.date(2026, 12, 4)]


def _fake_run_sessions(monkeypatch, log):
    """Replace api.db.session.async_session with recording fakes (run() imports it per call)."""
    import api.db.session as session_module

    counter = [0]

    class FakeDB:
        def __init__(self, name):
            self.name = name

        async def execute(self, stmt, params=None):
            outcome = "LOCK" if "pg_advisory_xact_lock" in str(stmt) else "sql"
            log.append(f"{self.name}:{outcome}")

            class Result:
                def scalar_one(self):
                    return None

            return Result()

        async def commit(self):
            log.append(f"{self.name}:commit")

    class FakeSession:
        def __init__(self, db):
            self.db = db

        async def __aenter__(self):
            log.append(f"{self.db.name}:enter")
            return self.db

        async def __aexit__(self, *args):
            return False

    def factory():
        counter[0] += 1
        return FakeSession(FakeDB(f"s{counter[0]}"))

    monkeypatch.setattr(session_module, "async_session", factory)


def _patch_run_phases(monkeypatch, log, free_values, incoming):
    values = iter(free_values)

    async def fake_free(db):
        return next(values)

    async def fake_prepare(db, target_tags=None, ordinary_limit=None):
        log.append("prepare")
        return incoming, [{"tag": "t", "reference": "r1", "images": 2}]

    async def fake_floor(db):
        return 3

    async def fake_retire(db):
        log.append("retire")
        return 0

    async def fake_import(db, inc):
        log.append("import")

    async def fake_retire_support(db, inc):
        log.append("retire_support")

    monkeypatch.setattr(refill, "free_capacity", fake_free)
    monkeypatch.setattr(refill, "prepare", fake_prepare)
    monkeypatch.setattr(refill, "floor_target", fake_floor)
    monkeypatch.setattr(refill, "retire_unreviewable", fake_retire)
    monkeypatch.setattr(refill, "import_sets", fake_import)
    monkeypatch.setattr(refill, "retire_support_predecessors", fake_retire_support)
    monkeypatch.setattr(refill, "yield_optional_to_needed", fake_retire)
    monkeypatch.setattr(refill, "yield_check_due", lambda: False)
    monkeypatch.setattr(refill, "record_made", lambda entries: log.append("record_made"))
    monkeypatch.setattr(refill, "is_needed", lambda suggestion: True)


def _ordinary_doc(ref):
    return {ref + ".json": json.dumps({"schema": "human-review-set/2"}).encode()}


def test_run_takes_registry_lock_only_after_prepare(monkeypatch, capsys):
    """2026-12-09: prepare() ran under the registry advisory lock, so API candidate
    registrations convooyed behind a whole refill (measured max 86 s)."""
    import asyncio

    log = []
    _fake_run_sessions(monkeypatch, log)
    _patch_run_phases(monkeypatch, log, [6, 6], _ordinary_doc("r1"))
    asyncio.run(refill.run(True))
    assert "s1:LOCK" not in log
    assert log.index("prepare") < log.index("s2:LOCK")
    assert log.index("retire") < log.index("import") < log.index("retire_support")
    assert "s2:commit" in log
    assert json.loads(capsys.readouterr().out.strip())["registered"] is True


def test_run_dry_run_never_locks_or_imports(monkeypatch, capsys):
    import asyncio

    log = []
    _fake_run_sessions(monkeypatch, log)
    _patch_run_phases(monkeypatch, log, [6], _ordinary_doc("r1"))
    asyncio.run(refill.run(False))
    assert not any(entry.endswith(":LOCK") for entry in log)
    assert "import" not in log
    assert log.count("s1:enter") == 1 and "s2:enter" not in log
    out = json.loads(capsys.readouterr().out.strip())
    assert out["registered"] is False and len(out["suggestions"]) == 1


def test_run_aborts_cleanly_when_capacity_shrinks_before_import(monkeypatch, capsys):
    """Registrations landing during phase A shrink free slots: phase B must abort
    (no import, no commit) instead of failing inside the registry function."""
    import asyncio

    log = []
    _fake_run_sessions(monkeypatch, log)
    _patch_run_phases(monkeypatch, log, [6, 0], _ordinary_doc("r1"))
    asyncio.run(refill.run(True))
    assert "import" not in log
    assert "s2:commit" not in log
    out = json.loads(capsys.readouterr().out.strip())
    assert out == {"suggestions": [], "registered": False, "capacity_free": 0}


def test_run_aborts_when_incoming_sets_no_longer_fit(monkeypatch, capsys):
    import asyncio

    log = []
    _fake_run_sessions(monkeypatch, log)
    incoming = {**_ordinary_doc("r1"), **_ordinary_doc("r2")}
    _patch_run_phases(monkeypatch, log, [6, 1], incoming)
    asyncio.run(refill.run(True))
    assert "import" not in log
    assert "s2:commit" not in log
    out = json.loads(capsys.readouterr().out.strip())
    assert out["registered"] is False and out["capacity_free"] == 1
