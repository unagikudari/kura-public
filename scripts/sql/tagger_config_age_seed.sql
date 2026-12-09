-- Seed the seven tagger_config keys of migration 0275 and the review refill's two daily caps (#465) (#342: the age-tag score floor, the sampler's two stages, the
-- uncertain questions, and the owner's verification stock). The values live in the database (the lead 12-06); until
-- this runs the code uses the same values as defaults.
--
-- 0275 tried to insert them as kura_reconciler and could not (a rolling reload runs as kura, which may not switch to
-- that role; tagger_governed_set_config only changes keys that exist). Run as postgres on the canonical server, with
-- scripts/sql/tag_group_publish.sql in the same command:
--   sudo -u postgres psql -X -d kura -v ON_ERROR_STOP=1 -f scripts/sql/tag_group_publish.sql -f scripts/sql/tagger_config_age_seed.sql
-- Rerunning is harmless: an existing key keeps its value (ON CONFLICT DO NOTHING). Later changes go through
-- tagger_governed_set_config. Not for the replica: tagger_config is published, the rows replicate.

\set ON_ERROR_STOP 1
SET lock_timeout = '2s';

BEGIN;
SET LOCAL ROLE kura_reconciler;   -- trg_tagger_config_governed accepts only this role
INSERT INTO tagger_config (key, value, description, updated_by) VALUES
  ('age_score_floor', 0.02, 'age_tag_score: worker scores under this are not written (#342 step 3)', 'migration 0275 seed'),
  ('age_uncertain_per_tag', 5, 'age questions per age tag a day from the posts scored closest to the threshold (#342)', 'migration 0275 seed'),
  ('age_sample_per_tag', 20, 'open random-sample age questions per age tag while it has fewer than age_sample_target answered samples (#342, the lead 12-06)', 'migration 0275 seed'),
  ('age_sample_target', 20, 'answered random samples per age tag after which the sampler keeps only age_sample_maintain open (#342)', 'migration 0275 seed'),
  ('age_sample_maintain', 3, 'open random-sample age questions per age tag once it has age_sample_target answers (#342)', 'migration 0275 seed'),
  ('age_open_floor', 50, 'open age questions under this are topped up every hour (scripts/age_stock.py; owner 12-06: the owner must always have something to verify)', 'migration 0275 seed'),
  ('review_open_floor', 50, 'open tag-review items under this show as low stock on the dashboard (0 is red) and the refill opens more sets (#342)', 'migration 0275 seed'),
  ('review_sets_per_day_short', 3, 'review sets a day for one tag short of labels, or a declared over-assignment check (#465, the lead 12-06: one tag filling the stock asks the same shape over and over)', 'seed 12-06'),
  ('review_sets_per_day', 1, 'review sets a day for any other tag (#465)', 'seed 12-06'),
  ('learning_refusal_streak', 5, 'a measurement job turned away this many times in a row for the same reason is red (the lead 12-07)', 'seed 12-07'),
  ('learning_measuring_max_hours', 6, 'a learning execution measuring longer than this is red (the lead 12-07)', 'seed 12-07'),
  ('operating_point_at_catalog_prevalence', 0, 'the operating threshold: 0 = the highest OOF recall at OOF precision >= min_precision (the lead 12-07, #62); 1 = the precision extrapolated to catalog prevalence (12-02)', 'seed 12-07'),
  ('gate_age_questions_per_day', 100, 'the LoRA teacher gate asks the owner at most this many age questions a day (the lead 12-07, #568; the LoRA extension reads it)', 'seed 12-07'),
  ('gate_age_open_cap', 150, 'the LoRA teacher gate asks no more while this many of its age questions wait for the owner (the lead 12-07, #568; the LoRA extension reads it)', 'seed 12-07')
ON CONFLICT (key) DO NOTHING;
RESET ROLE;
SELECT key, value FROM tagger_config WHERE key ~ '^(age_|review_open_floor|review_sets_per_day|learning_|operating_point_|gate_age_)' ORDER BY key;
COMMIT;
