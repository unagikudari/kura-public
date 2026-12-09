-- Archived originals on the listing row (0223): a censored twin whose uncensored version is in Kura
-- is kept but not listed (owner 2026-11-29). Like hidden_only and hidden_by_tag (0218, #150), the
-- flag is decided when its inputs change -- post_archive rows and the archive_censored_twins switch --
-- and reads only look at the column. An archive row is in force when it is the owner's own (always)
-- or the switch is on.
ALTER TABLE public.post_listing ADD COLUMN IF NOT EXISTS archived boolean NOT NULL DEFAULT false;
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_refresh(p_ids integer[]) RETURNS void LANGUAGE sql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
 UPDATE public.post_listing l SET
   hidden_only = s.hidden_only, hidden_by_tag = s.hidden_by_tag, archived = s.archived
 FROM (
   SELECT l2.post_id,
     EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.pool p ON p.id=pp.pool_id
             WHERE pp.post_id=l2.post_id AND p.hidden)
     AND NOT EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.pool p ON p.id=pp.pool_id
             WHERE pp.post_id=l2.post_id AND NOT p.hidden) AS hidden_only,
     EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id=pt.tag_id
             WHERE pt.post_id=l2.post_id AND tp.hide_from_listing) AS hidden_by_tag,
     EXISTS (SELECT 1 FROM public.post_archive a WHERE a.post_id=l2.post_id
             AND (a.always OR EXISTS (SELECT 1 FROM public.kura_switch s
                                      WHERE s.name='archive_censored_twins' AND s.enabled))) AS archived
   FROM public.post_listing l2 WHERE l2.post_id = ANY(p_ids)
 ) s
 WHERE l.post_id=s.post_id
   AND (l.hidden_only, l.hidden_by_tag, l.archived) IS DISTINCT FROM (s.hidden_only, s.hidden_by_tag, s.archived);
$$;
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_post_archive() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP IN ('INSERT','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_new));
 END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_old));
 END IF;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_post_archive_insert AFTER INSERT ON public.post_archive
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();
-- statement-break
CREATE TRIGGER post_listing_post_archive_delete AFTER DELETE ON public.post_archive
 REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();
-- statement-break
CREATE TRIGGER post_listing_post_archive_update AFTER UPDATE ON public.post_archive
 REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_kura_switch() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.post_archive));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_kura_switch AFTER INSERT OR UPDATE OR DELETE ON public.kura_switch
 FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_kura_switch();
-- statement-break
LOCK TABLE public.post_archive, public.kura_switch IN SHARE MODE;
-- statement-break
SELECT public.post_listing_refresh(ARRAY(SELECT post_id FROM public.post_archive));
-- statement-break
-- The visible-row indexes (0218) now also leave archived rows out; totals count them index-only.
DROP INDEX IF EXISTS public.ix_post_listing_visible;
-- statement-break
CREATE INDEX ix_post_listing_visible ON public.post_listing(post_id) INCLUDE (file_size)
 WHERE NOT hidden_only AND NOT hidden_by_tag AND NOT archived;
-- statement-break
DROP INDEX IF EXISTS public.ix_post_listing_visible_safe;
-- statement-break
CREATE INDEX ix_post_listing_visible_safe ON public.post_listing(post_id) INCLUDE (file_size)
 WHERE NOT hidden_only AND NOT hidden_by_tag AND NOT archived AND safety='safe';
