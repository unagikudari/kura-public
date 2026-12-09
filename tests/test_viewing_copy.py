"""#309 (owner 12-06): viewing copies are the display speed guarantee — the gap count by type and the record of the
viewing route falling to the original."""
from api.services import viewing_copy as v


def test_the_fallthrough_record_counts_distinct_posts_of_the_last_day_once_an_hour(tmp_path, monkeypatch):
    f = tmp_path / "fall.jsonl"
    monkeypatch.setattr(v, "_seen", {})
    t = [1_000_000.0]
    v.record_fallthrough(5, path=f, now=lambda: t[0])
    v.record_fallthrough(5, path=f, now=lambda: t[0] + 10)       # the same hour: not written again
    v.record_fallthrough(6, path=f, now=lambda: t[0] + 20)
    assert len(f.read_text().splitlines()) == 2
    assert v.fallthroughs(path=f, now=lambda: t[0] + 30) == 2
    assert v.fallthroughs(path=f, now=lambda: t[0] + v.DAY_S + 30) == 0
    assert v.fallthroughs(path=tmp_path / "none.jsonl") == 0


def test_the_gap_total_adds_missing_and_still_views():
    assert v.gap_total({"video": {"missing": 2404, "still": 5}, "document": {"missing": 86, "still": 0}}) == 2495
    assert v.gap_total(None) == 0
