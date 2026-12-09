"""The lead 12-07: the refill's over-assigned tags come from the kept pin counts, and a tagger connection names itself."""
from __future__ import annotations

from api.tagger_core import review_refill
from tagger import kura_db


def test_overassigned_reads_the_kept_counts():
    sql = " ".join(review_refill.OVERASSIGNED.split())
    assert sql == "SELECT tag_id FROM tag_pin_count WHERE machine_absent >= 10 AND machine_absent >= machine_present"
    assert "post_tag_audit" not in review_refill.OVERASSIGNED


def test_a_connection_names_itself_unless_told(monkeypatch):
    monkeypatch.delenv("PGAPPNAME", raising=False)
    monkeypatch.setattr(kura_db, "_this_host", lambda: "node-b")
    name = kura_db._named({})["application_name"]
    assert name.startswith("kura-tagger:node-b:") and len(name) <= 63
    assert kura_db._named({"application_name": "x"}) == {"application_name": "x"}
    monkeypatch.setenv("PGAPPNAME", "kura-tagger-learn")
    assert kura_db._named({}) == {}
