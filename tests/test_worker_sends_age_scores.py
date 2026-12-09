"""#342 step 3: the WD14 worker sends the age tags' scores (above and below the threshold) with an ok completion; a
content head's score and threshold replace the base model's for its tag; failed completions carry none."""
from __future__ import annotations

from tagger import nodec_autotag_worker as w


def test_predict_image_reports_age_scores_and_a_head_overrides_its_tag(monkeypatch):
    monkeypatch.setattr(w, "age_tag_names", lambda: ("loli", "shota", "child"))
    monkeypatch.setattr(w, "apply_pixai_chars", lambda img, *a: [])
    monkeypatch.setattr(w, "PIXAI_CHARS", {"chars": {}})

    def infer(model, names, cats, size, img, **kw):
        age = kw["age_out"]
        age["loli"] = (0.20, 0.35)          # under the threshold: still reported
        age["shota"] = (0.70, 0.35)
        return ["shota"], "general", {}      # 'child' is not in the vocabulary: no score

    def heads(candidates, img, content_heads, evaluated_tags=None, evaluated_scores=None):
        evaluated_scores["shota"] = 0.40
        return candidates

    monkeypatch.setattr(w, "infer", infer)
    monkeypatch.setattr(w, "apply_content_heads", heads)
    monkeypatch.setattr(w, "apply_skin_model", lambda candidates, img, model: candidates)
    monkeypatch.setattr(w, "build_tags", lambda general, rating, chars: [{"name": t} for t in general])
    out = []
    w.predict_image(None, [], [], 0, None, content_heads={"__policy__shota": {"threshold": 0.6}},
                    age_scores_out=out)
    assert sorted(out, key=lambda s: s["tag"]) == [
        {"tag": "loli", "score": 0.2, "threshold": 0.35},
        {"tag": "shota", "score": 0.4, "threshold": 0.6}]


def test_complete_sends_age_scores_only_on_ok(monkeypatch):
    sent = []

    class R:
        status_code = 200

        def json(self):
            return {"final_status": "done"}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(w, "_CL_EXECUTION_RECEIPT", None)
    monkeypatch.setattr(w.requests, "post", lambda url, headers, json, timeout: sent.append(json) or R())
    scores = [{"tag": "loli", "score": 0.2, "threshold": 0.35}]
    w.complete({}, 1, "ok", tags=[], age_scores=scores)
    w.complete({}, 2, "failed", error="x", age_scores=scores)
    assert sent[0]["age_scores"] == scores
    assert "age_scores" not in sent[1]


def test_the_full_pipeline_records_age_scores_beside_pixai(monkeypatch):
    import pytest
    np = pytest.importorskip("numpy")            # the API's venv (the merge gate's) has PyAV but not numpy
    infer = pytest.importorskip("tagger.infer")
    from tagger import pixai_chars
    monkeypatch.setattr(pixai_chars, "prediction_vector", lambda sess, x, n: np.array([0.2, 0.9, 0.95]))
    monkeypatch.setattr(infer, "_preprocess_pixai", lambda b: None)
    defs = [{"category": 0, "name": "loli"}, {"category": 0, "name": "solo"}, {"category": 0, "name": "shota"}]
    out = []
    result = infer._run_pixai(b"", None, defs, frozenset({"loli", "shota"}), out)
    assert [s["tag"] for s in out] == ["loli", "shota"]            # below its threshold too; solo is not an age tag
    assert out[0]["score"] == 0.2 and 0 < out[0]["threshold"] <= 1
    assert [n for n, _ in result["general"]] == ["shota", "solo"]  # the tags kept are unchanged


def test_the_loop_worker_sends_them():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "tagger/loop.py").read_text()   # loop.py needs PyAV to import
    assert 'notes: dict = {"age_tags": age_tag_names()}' in src
    assert 'age_scores=notes.get("age_scores")' in src and 'body["age_scores"] = age_scores' in src


def test_complete_sends_character_scores_only_on_ok(monkeypatch):
    sent = []

    class R:
        status_code = 200

        def json(self):
            return {"final_status": "done"}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(w, "_CL_EXECUTION_RECEIPT", None)
    monkeypatch.setattr(w.requests, "post", lambda url, headers, json, timeout: sent.append(json) or R())
    chars = [{"tag": "alice", "score": 0.82}]
    w.complete({}, 1, "ok", tags=[], character_scores=chars)
    w.complete({}, 2, "failed", error="x", character_scores=chars)
    assert sent[0]["character_scores"] == chars and "character_scores" not in sent[1]


def test_every_character_gets_the_score_that_decided_it(monkeypatch):
    """#238 (12-07): PixAI's head reports its characters' scores; a character decided by a patch or by its content head
    gets that score too (82% of the candidates had none)."""
    monkeypatch.setattr(w, "age_tag_names", lambda: ())

    def pixai(img, scores_out=None):
        scores_out.append({"tag": "pixai_char", "score": 0.9})
        return ["pixai_char"]
    monkeypatch.setattr(w, "apply_pixai_chars", pixai)
    monkeypatch.setattr(w, "PIXAI_CHARS", {"chars": {"x": "pixai_char"}})

    def infer(model, names, cats, size, img, **kw):
        kw["patched_out"]["patched_char"] = 0.77
        return ["pixai_char", "patched_char", "head_char", "1girl"], "general", {}

    def heads(candidates, img, content_heads, evaluated_tags=None, evaluated_scores=None):
        evaluated_scores["head_char"] = 0.66
        return candidates

    monkeypatch.setattr(w, "infer", infer)
    monkeypatch.setattr(w, "apply_content_heads", heads)
    monkeypatch.setattr(w, "apply_skin_model", lambda candidates, img, model: candidates)
    monkeypatch.setattr(w, "build_tags", lambda general, rating, chars: [{"name": t} for t in general + chars])
    out = []
    w.predict_image(None, ["patched_char"], [4], 0, None, patched_tags=("patched_char",),
                    content_heads={"head_char": {}, "__policy__head_char": {"category": "character"}}, character_scores_out=out)
    assert sorted((d["tag"], d["score"]) for d in out) == [
        ("head_char", 0.66), ("patched_char", 0.77), ("pixai_char", 0.9)]       # 1girl is not a character
