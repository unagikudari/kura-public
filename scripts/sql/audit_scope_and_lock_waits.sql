-- The object audit back to its census table, and lock waits logged (#477; the lead 12-06).
--
-- (1) pgaudit's object audit (pgaudit.role's grants) also covered public.post_archive and public.kura_switch: every SELECT
--     on them wrote an AUDIT line plus the whole statement, about 110 a second, 12.5 GB of server log on 12-06 alone.
--     kura#51's census audits public.post_tag_actor_claim only, and claim_census_gate.py refuses a scope wider than its
--     table. This revokes SELECT on the two from the audit role and keeps post_tag_actor_claim.
-- (2) log_lock_waits = on: a lock wait longer than deadlock_timeout (1 s) writes one line, so a slow write that waited
--     on a lock (kura #432, pool_post INSERT 7,982 ms at 11:37–11:47) shows what it waited for.
--
-- Run as postgres on the canonical server, fed on stdin:
--   sudo -u postgres psql -X -d kura -v ON_ERROR_STOP=1 < scripts/sql/audit_scope_and_lock_waits.sql
-- It prints the audit role's table grants (with their grantor) before and after.
-- Undo: GRANT SELECT ON public.post_archive, public.kura_switch TO <the role>; ALTER SYSTEM RESET log_lock_waits;
--       SELECT pg_reload_conf();   (as postgres)
-- Rerunning is harmless.

\set ON_ERROR_STOP 1
SET lock_timeout = '2s';

SELECT current_setting('pgaudit.role', true) AS audit_role \gset
\echo 'before:'
SELECT table_name, privilege_type, grantor FROM information_schema.role_table_grants
 WHERE grantee = :'audit_role' ORDER BY 1, 2;

DO $$
DECLARE r text := current_setting('pgaudit.role', true);
BEGIN
  IF r IS NULL OR r = '' THEN
    RAISE EXCEPTION 'pgaudit.role is unset: nothing to narrow';
  END IF;
  EXECUTE format('REVOKE SELECT ON public.post_archive, public.kura_switch FROM %I', r);
END $$;

\echo 'after (post_tag_actor_claim stays):'
SELECT table_name, privilege_type, grantor FROM information_schema.role_table_grants
 WHERE grantee = :'audit_role' ORDER BY 1, 2;

ALTER SYSTEM SET log_lock_waits = on;
SELECT pg_reload_conf();
SHOW log_lock_waits;
