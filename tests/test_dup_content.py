"""Pure tests for api/services/dup_content.py (no DB)."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "dup_content", ROOT / "api/services/dup_content.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)


def test_group_root_rules():
    assert m.group_root(10, "exact_dup", 3) == 3
    assert m.group_root(3, "ok", None) == 3
    assert m.group_root(9, "near_dup", 3) == 9       # near_dup never resolves
    assert m.group_root(9, "exact_dup", None) == 9   # broken pointer: own only


def test_own_pin_wins_over_partner():
    rows = [(10, 10, "pig", "absent"), (10, 3, "pig", "present")]
    eff, carried = m.resolve_pins(rows)
    assert eff == {(10, "pig"): "absent"} and carried == []


def test_partner_present_beats_absent_and_names_via():
    rows = [(10, 3, "pig", "absent"), (10, 4, "pig", "present")]
    eff, carried = m.resolve_pins(rows)
    assert eff == {(10, "pig"): "present"}
    assert carried == [(10, "pig", "present", [4])]


def test_partner_absent_carries_when_no_other_answer():
    rows = [(10, 3, "pig", "absent")]
    eff, carried = m.resolve_pins(rows)
    assert eff == {(10, "pig"): "absent"}
    assert carried == [(10, "pig", "absent", [3])]


def test_posts_read_paths_are_wired():
    src = (ROOT / "api/routers/posts.py").read_text()
    assert "CONTENT_PINS_SQL" in src and "resolve_pins" in src
    assert "CONTENT_TAGS_SQL" in src


def test_sql_scope_is_exact_only():
    for sql in (m.CONTENT_TAGS_SQL, m.CONTENT_PINS_SQL):
        assert "exact_dup" in sql and "near_dup" not in sql
        assert "post_tag" in sql
    assert "post_tag_pin" in m.CONTENT_PINS_SQL
