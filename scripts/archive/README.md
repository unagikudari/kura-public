# scripts/archive — entry points nothing runs any more (kura-ops #181, kuralead 12-05)

Moved here with `git mv` on 2026-12-05 from their old paths (the path below `scripts/archive/` is the old path without
its leading `scripts/`; `tagger/...` came from `tagger/`). No unit, cron or code referenced them; kura-ops'
inventory (kura-ops docs/entries-20261205.md) lists why each one was chosen. To bring one back:
`git mv scripts/archive/<path> <old path>`, and register it once the command registry exists (#181).
Nothing here is run, tested or kept working.

12-06: `task_wait_migrate.py` (kura-ops #227, a one-off migration). It ran with --apply on 12-05 and is kept here as the record.

2026-12-06 (#181, the lead's choice): nine more nothing ran in 30 days and no code imports —
claim_storage_{migrate,retire,workload_probe}, collector_legacy_audit, post_listing_probe, review_catalog_upgrade,
validate_gt_export (scripts/) and tagger/{seed_char_gt_from_pools,summarize_finetune_sweep} (under tagger/ here). Their
registry rows stay, marked archived, pointing here; to restore one, `git mv` it back and set the row active.
