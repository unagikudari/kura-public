"""Pure tests for api/services/pool_criteria.py (no DB)."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "pool_criteria", ROOT / "api/services/pool_criteria.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

CRIT = {"core_tag": "pig", "not_tags": ["horse", "oolong"], "min_dim": 512,
        "respect_owner_addition": True}


def facts(**kw):
    base = {"learning_excluded": False, "tags": ["pig"], "core_any_present_pin": False,
            "core_any_absent_pin": False, "root_has_core": True,
            "owner_added": False, "dim_ok": True}
    base.update(kw)
    return base


def test_pools_stamp_added_by_on_new_rows_only():
    src = (ROOT / "api/routers/pools.py").read_text()
    assert "_added_by_value" in src
    assert "INSERT INTO pool_post (pool_id, post_id, ord, added_by)" in src
    assert "ON CONFLICT (pool_id, post_id) DO NOTHING" in src
    assert 'getattr(user, "rank", None) == "administrator"' in src


def test_pools_accept_membership_criteria_validated():
    src = (ROOT / "api/routers/pools.py").read_text()
    assert "membershipCriteria" in src
    assert "_validated_membership_criteria" in src
    assert "validate_criteria" in src


def test_validate_rejects_malformed():
    for bad in (None, {}, {"core_tag": ""}, {"core_tag": 1},
                {"core_tag": "pig", "not_tags": "horse"},
                {"core_tag": "pig", "min_dim": -1},
                {"core_tag": "pig", "min_dim": True},
                {"core_tag": "pig", "respect_owner_addition": "yes"}):
        with pytest.raises(ValueError):
            m.validate_criteria(bad)
    assert m.validate_criteria({"core_tag": "pig"})["respect_owner_addition"] is True


def test_decision_table():
    d = lambda f: m.decide(CRIT, f)
    assert d(facts()) == ("keep", "core_present")
    assert d(facts(learning_excluded=True)) == ("remove", "learning_excluded")
    assert d(facts(tags=["pig", "horse"])) == ("remove", "excluded_tag:horse")
    assert d(facts(core_any_absent_pin=True)) == ("remove", "negative_judgment")
    assert d(facts(dim_ok=False)) == ("remove", "below_min_dim")
    assert d(facts(dim_ok=None)) == ("pending", "dim_unknown")
    assert d(facts(tags=[], root_has_core=False)) == ("remove", "core_absent")
    assert d(facts(tags=[], root_has_core=False, owner_added=True)) == ("keep", "owner_addition")


def test_undecided_group_and_attention_order():
    # Core tag only on the duplicate copy, root has neither tag nor pin: pending.
    f = facts(tags=["pig"], root_has_core=False)
    assert m.decide(CRIT, f) == ("pending", "undecided_group")
    # Absent pin outranks owner addition and the dup-carried core tag.
    f2 = facts(core_any_absent_pin=True, owner_added=True)
    assert m.decide(CRIT, f2) == ("remove", "negative_judgment")
    # Learning exclusion outranks everything.
    f3 = facts(learning_excluded=True, core_any_absent_pin=True, owner_added=True)
    assert m.decide(CRIT, f3) == ("remove", "learning_excluded")
