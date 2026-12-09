-- The governed function that turns the owner's age answers into GT for the age tags (#342 step 4,
-- docs/notes/age-answer-gt.md; the lead approved 12-06). Needs migrations 0281 (the CHECK and the grants) and 0289 (age_tag.implies_child) first.
-- Run once as postgres on the canonical server (it creates the function as kura_reconciler, the owner of the governed
-- path); rerunning replaces it with the same body:
--   sudo -u postgres psql -X -d kura -v ON_ERROR_STOP=1 -f scripts/sql/age_answer_gt.sql
-- What it derives, from age_state (the latest unretracted answer, spread over exact duplicates):
--   not_child -> negative for each age tag that means a child is shown (age_tag.implies_child, 0289) the post carries
--                or the tagger scored (age_tag_score) — not aged_down (drawn younger than canon, not necessarily a child)
--   child     -> positive for the generic tag `child` only
-- A person's pin on the (post, tag) wins (nothing is derived there); rows from other sources are never rewritten; rows it
-- derived earlier that are no longer wanted (a retraction, a changed answer, a tag removed) are deleted.

\set ON_ERROR_STOP 1
BEGIN;
SET LOCAL ROLE kura_reconciler;

CREATE OR REPLACE FUNCTION public.tagger_governed_sync_gt_from_age_answers()
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE v_added integer; v_removed integer;
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'gt-sync') THEN
        RAISE EXCEPTION 'tagger_governed_sync_gt_from_age_answers: session_user % is not an allowed executor for scope gt-sync',
            session_user;
    END IF;
    CREATE TEMP TABLE IF NOT EXISTS age_gt_want (tag text, tag_id integer, post_id integer, verdict text) ON COMMIT DROP;
    TRUNCATE age_gt_want;
    INSERT INTO age_gt_want
    SELECT DISTINCT a.name, a.tag_id, s.post_id, 'negative'
      FROM public.age_state s
      JOIN public.post po ON po.id = s.post_id AND po.status = 'ok'
      JOIN public.age_tag a ON EXISTS (SELECT 1 FROM public.post_tag pt WHERE pt.post_id = s.post_id AND pt.tag_id = a.tag_id)
                            OR EXISTS (SELECT 1 FROM public.age_tag_score sc WHERE sc.post_id = s.post_id AND sc.tag_id = a.tag_id)
     WHERE s.state = 'not_child'
       AND a.implies_child   -- 0289: only a tag that means a child is shown (aged_down is not: the lead 12-07)
    UNION
    SELECT a.name, a.tag_id, s.post_id, 'positive'
      FROM public.age_state s
      JOIN public.post po ON po.id = s.post_id AND po.status = 'ok'
      JOIN public.age_tag a ON a.name = 'child'
     WHERE s.state = 'child';
    DELETE FROM age_gt_want w
     WHERE EXISTS (SELECT 1 FROM public.post_tag_pin p WHERE p.post_id = w.post_id AND p.tag_id = w.tag_id);

    INSERT INTO public.tagger_gt_label (tag, tag_id, post_id, verdict, source_pool_id, derived_from, verified_at)
    SELECT w.tag, w.tag_id, w.post_id, w.verdict, NULL, 'owner_age_answer', now() FROM age_gt_want w
    ON CONFLICT (tag_id, post_id) DO UPDATE SET verdict = EXCLUDED.verdict, verified_at = EXCLUDED.verified_at
     WHERE tagger_gt_label.derived_from = 'owner_age_answer'
       AND tagger_gt_label.verdict IS DISTINCT FROM EXCLUDED.verdict;
    GET DIAGNOSTICS v_added = ROW_COUNT;

    DELETE FROM public.tagger_gt_label g
     WHERE g.derived_from = 'owner_age_answer'
       AND NOT EXISTS (SELECT 1 FROM age_gt_want w WHERE w.tag_id = g.tag_id AND w.post_id = g.post_id
                                                      AND w.verdict = g.verdict);
    GET DIAGNOSTICS v_removed = ROW_COUNT;
    RETURN jsonb_build_object('written', v_added, 'removed', v_removed);
END
$function$;

RESET ROLE;
SELECT 'tagger_governed_sync_gt_from_age_answers' AS created,
       pg_get_userbyid(proowner) AS owner FROM pg_proc WHERE proname = 'tagger_governed_sync_gt_from_age_answers';
COMMIT;
