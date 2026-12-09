"""#305: generated posts without provenance are counted by read_from; red only for new ones after the cut-over."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import comfy_provenance_count as c  # noqa: E402


def result(**kw):
    base = {"by_read_from": {"comfyui_url": 1068, "writer": 3, "unreadable": 154}, "without": 754,
            "newest_without": 1590292, "since": None, "new_without": None}
    return base | kw


def test_before_the_cut_over_it_is_information_only():
    doc = c.status(result(), "h", "t")
    assert doc["state"] == "ok" and [r["name"] for r in doc["rows"]] == ["comfy:without_provenance"]
    assert "without provenance 754" in doc["detail"] and "comfyui_url 1068" in doc["detail"] and "1979 generated" in doc["detail"]


def test_after_the_cut_over_a_new_post_without_provenance_is_red():
    assert c.status(result(since="2026-12-20", new_without=0), "h", "t")["state"] == "ok"
    doc = c.status(result(since="2026-12-20", new_without=2), "h", "t")
    assert doc["state"] == "error" and doc["rows"][-1] == {"host": "h", "kind": "dashboard_alarm",
                                                           "name": "comfy:new_without_provenance", "declared": 0,
                                                           "observed": 2, "state": "error"}


def test_the_record_is_written_whole(tmp_path):
    p = c.write(c.status(result(), "h", "t"), tmp_path / "s.json")
    assert p.read_text().startswith("{") and not (tmp_path / "s.tmp").exists()
