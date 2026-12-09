"""#257 (list budget #172): /api/censor/teacher-candidates reuses its scored list while the fingerprint of what it reads (auto
annotations, teacher reviews) is unchanged and for at most TEACHER_SCORE_TTL seconds; a page never mutates the kept list; the limit
cap is the route's own (le)."""
import asyncio, inspect
from api.routers import censor


def test_scored_list_is_reused_until_its_inputs_change(monkeypatch):
    fp = {"v": (1,)}; calls = {"score": 0}
    async def fingerprint(db): return fp["v"]
    async def score(db):
        calls["score"] += 1
        return [{"postId": 2, "score": 5.0, "reasons": [], "annotationCount": 1, "excluded": False},
                {"postId": 1, "score": 1.0, "reasons": [], "annotationCount": 1, "excluded": True}]
    async def page(db, rows, total, offset, limit, only):
        for x in rows: x["thumbnailUrl"] = "u"
        return {"results": rows, "total": total}
    monkeypatch.setattr(censor, "_teacher_fingerprint", fingerprint)
    monkeypatch.setattr(censor, "_score_teacher_candidates", score)
    monkeypatch.setattr(censor, "_teacher_page", page)
    censor._teacher_scored.clear()
    run = lambda only="suspect": asyncio.run(censor.teacher_candidates(offset=0, limit=60, only=only, db=None))
    assert run()["total"] == 1 and calls["score"] == 1
    assert run("excluded")["total"] == 1 and calls["score"] == 1          # same inputs: reused, only= filters the kept list
    assert "thumbnailUrl" not in censor._teacher_scored["entry"]["scored"][0]   # a page works on copies
    fp["v"] = (2,)
    run(); assert calls["score"] == 2                                     # an annotation or review changed: scored again
    censor._teacher_scored["entry"]["at"] -= censor.TEACHER_SCORE_TTL + 1
    run(); assert calls["score"] == 3                                     # older than the TTL (pool visibility may change)


def test_limit_is_capped_by_the_route():
    q = inspect.signature(censor.teacher_candidates).parameters["limit"].default
    les = [getattr(q, "le", None)] + [getattr(m, "le", None) for m in getattr(q, "metadata", [])]
    assert censor.TEACHER_CANDIDATES_MAX in les and censor.TEACHER_CANDIDATES_MAX * 256 < 100_000
