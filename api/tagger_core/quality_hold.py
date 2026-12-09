"""Machine-only abstentions after a measured quality incident.

This is NOT a negative label or reap authority. Human editing is unaffected.
Remove a hold only after a replacement passes a frozen positive/negative test.
"""

# 2026-11-15: active head 860f7b68... scores all 32 recent human-negative
# examples above 0.85. Legacy extraction preprocessing still scores 25/32
# positive. Convenience sample, not a prevalence estimate or calibration set.
# See docs/notes/smegma-quality-incident-20261115.md.
# 2026-11-17: frozen production sample, 197/200 owner-negative (3 positive).
# Owner explicitly labelled the remainder negative after selecting the 3;
# this is not 197 individual button responses. New machine assertions must
# stop at auto_tag/pool_meta completion, without falling back to an older head.
# See docs/notes/dark-labia-quality-incident-20261117.md.
# 2026-11-17: all 5 positives among a fixed 128-image unjudged sample
# were owner-negative; canonical absent pins verified. Owner approved hold.
# This small sample is not a population error-rate estimate.
# See docs/notes/dark-penis-quality-incident-20261117.md.
# 2026-11-17: owner judged the 7 positive predictions in a fixed 128-image
# sample: 3 correct / 4 wrong; wrong predictions include the highest score.
# Owner approved minora hold; false assertions cost more than abstentions.
# See docs/notes/minora-quality-incident-20261117.md.
# 2026-12-02: uniform 30-image samples of current unjudged tags, owner-answered: dark_labia_majora 0/29,
# no_humans 1/30, foreskin 3/30, smegma 10/30 correct. Owner 「外していい」 (via kuralead): stop machine assertions
# and remove the machine-added ones (actor policy, no human pin; ~/.local/state/kura/precision-removal-20261202).
# 2026-12-03: uniform 30-image samples, owner-answered: male_pubic_hair 21/30, chastity_cage 17/30,
# horse_penis 11/30, phimosis 4/30, dark_labia_minora 3/30 correct (floor 0.85). Owner 「まとめて許可する」
# (via kuralead): stop and remove the machine-added ones (~/.local/state/kura/precision-removal-20261203).
MACHINE_QUALITY_HOLDS = frozenset({
    "smegma", "dark_labia_majora", "dark_penis", "dark_labia_minora", "foreskin", "no_humans",
    "male_pubic_hair", "chastity_cage", "horse_penis", "phimosis",
})


async def held_names(db) -> frozenset[str]:
    """Canonical database decisions apply at every machine completion.

    Existing workers may still emit a quarantined tag. No worker rollout, cache
    TTL, or restart is required for this write-side boundary. Query failure is
    a failed completion, never permission to make an assertion. The incident
    floor remains until the replacement's deployment is independently qualified.
    """
    from sqlalchemy import text
    names = (await db.execute(text("SELECT tag FROM tag_quarantine WHERE active"))).scalars()
    return MACHINE_QUALITY_HOLDS | frozenset(names)
