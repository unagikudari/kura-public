"""pixel_dup classification: rendition collision proves pixels, not bytes.

exact_dup is reserved for proven original byte equality; a collision
whose retained originals differ or cannot be verified is pixel_dup.
Judgment propagation (dup_content / pool_criteria / age_pending group
resolution) follows both statuses to the root; near_dup never joins.
"""
from pathlib import Path

from api.services import age_pending, dup_content, pool_criteria

ROOT = Path(__file__).resolve().parent.parent


def test_classify_collision_requires_proven_bytes():
    a = b"\x01" * 32
    b = b"\x02" * 32
    assert dup_content.classify_collision(a, a) == "exact_dup"
    assert dup_content.classify_collision(a, b) == "pixel_dup"
    assert dup_content.classify_collision(None, a) == "pixel_dup"
    assert dup_content.classify_collision(a, None) == "pixel_dup"
    assert dup_content.classify_collision(None, None) == "pixel_dup"


def test_group_root_follows_pixel_dup_but_not_near_dup():
    assert dup_content.group_root(9, "pixel_dup", 3) == 3
    assert dup_content.group_root(9, "exact_dup", 3) == 3
    assert dup_content.group_root(9, "near_dup", 3) == 9
    assert dup_content.group_root(9, "ok", None) == 9


def test_group_sql_includes_pixel_dup_and_excludes_near_dup():
    for sql in (dup_content._GROUP, pool_criteria.MEMBER_FACTS_SQL,
                age_pending.EXACT_DUP_PINS):
        assert "pixel_dup" in sql
        assert "near_dup" not in sql


def test_classify_collision_sets_uses_whole_retained_set():
    # 475310/916072 shape: each post retains jpg+png; the jpg bytes are
    # identical across posts while the picked-first files differ.
    jpg_a = b"\x0a" * 32
    png_a = b"\x0b" * 32
    jpg_b_same = jpg_a
    png_b = b"\x0c" * 32
    assert dup_content.classify_collision_sets({jpg_a, png_a}, {jpg_b_same, png_b}) == "exact_dup"
    # disjoint retained sets prove nothing
    assert dup_content.classify_collision_sets({jpg_a, png_a}, {b"\x0d" * 32}) == "pixel_dup"
    # unverifiable side proves nothing
    assert dup_content.classify_collision_sets(set(), {jpg_a}) == "pixel_dup"
    assert dup_content.classify_collision_sets({jpg_a}, set()) == "pixel_dup"
    assert dup_content.classify_collision_sets(set(), set()) == "pixel_dup"


def test_backfill_classifies_collisions_by_original_bytes():
    src = (ROOT / "scripts/backfill_media.py").read_text()
    assert "classify_collision_sets" in src
    assert "_digest_set" in src
    assert "status=:status" in src
    assert "_file_sha256" in src
