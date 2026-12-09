-- Publish tag_group and tag_group_member to the replica (#357, migration 0273, docs/notes/tag-group.md).
--
-- Run as postgres on the canonical server, and only AFTER the replica has both tables (0273's REPLICA_DDL) and its ledger says 0273:
-- once a table is in the publication its changes are sent, and a subscriber that lacks the table stops applying
-- everything. Feed it on stdin:
--   sudo -u postgres psql -X -d kura -v ON_ERROR_STOP=1 < scripts/sql/tag_group_publish.sql
-- Then on the replica, as kura: ALTER SUBSCRIPTION <its subscription> REFRESH PUBLICATION
-- and wait for pg_subscription_rel.srsubstate = 'r' for both tables (the initial copy brings the rows).
--
-- Why postgres: kura owns kura_mesh_pub but not the tables, and adding a table to a publication requires owning both.
-- Undo: ALTER PUBLICATION kura_mesh_pub DROP TABLE public.tag_group, public.tag_group_member;   (as postgres)
-- Rerunning is harmless.

\set ON_ERROR_STOP 1
SET lock_timeout = '2s';

DO $do$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['tag_group', 'tag_group_member'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_publication_tables WHERE pubname = 'kura_mesh_pub'
                   AND schemaname = 'public' AND tablename = t) THEN
      EXECUTE format('ALTER PUBLICATION kura_mesh_pub ADD TABLE public.%I', t);
    END IF;
  END LOOP;
END
$do$;
