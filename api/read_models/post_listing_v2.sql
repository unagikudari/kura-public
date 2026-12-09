-- Visibility belongs to the post's listing row, decided when its inputs change (owner 2026-11-29:
-- 「まず理想のデータ構造を考えろ」「特殊化したり場当たり的なコードでつなぐな」). Before this, every listing
-- rebuilt "posts whose every pool is hidden" per request (~60 ms twice per page, #150).
ALTER TABLE public.post_listing
 ADD COLUMN IF NOT EXISTS hidden_only boolean NOT NULL DEFAULT false,
 ADD COLUMN IF NOT EXISTS hidden_by_tag boolean NOT NULL DEFAULT false;
-- statement-break
CREATE TABLE IF NOT EXISTS public.tag_policy (
 tag_id integer PRIMARY KEY REFERENCES public.tag(id) ON DELETE CASCADE,
 hide_from_listing boolean NOT NULL DEFAULT false,
 note text NOT NULL
);
-- statement-break
INSERT INTO public.tag_policy(tag_id, hide_from_listing, note)
 SELECT tag_id, true, 'owner 2026-07-23: advertisement pages are hidden from listings unless searched'
 FROM public.tag_name WHERE name='advertisement' AND ord=0
ON CONFLICT (tag_id) DO NOTHING;
-- statement-break
LOCK TABLE public.pool_post, public.pool, public.post_tag IN SHARE MODE;
-- statement-break
UPDATE public.post_listing SET hidden_only = true WHERE post_id IN (
 SELECT DISTINCT pp.post_id FROM public.pool_post pp JOIN public.pool p ON p.id=pp.pool_id
 WHERE p.hidden AND NOT EXISTS (SELECT 1 FROM public.pool_post pp2 JOIN public.pool p2 ON p2.id=pp2.pool_id
                                WHERE pp2.post_id=pp.post_id AND NOT p2.hidden));
-- statement-break
UPDATE public.post_listing SET hidden_by_tag = true WHERE post_id IN (
 SELECT pt.post_id FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id=pt.tag_id WHERE tp.hide_from_listing);
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_refresh(p_ids integer[]) RETURNS void LANGUAGE sql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
 UPDATE public.post_listing l SET
   hidden_only = s.hidden_only, hidden_by_tag = s.hidden_by_tag
 FROM (
   SELECT l2.post_id,
     EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.pool p ON p.id=pp.pool_id
             WHERE pp.post_id=l2.post_id AND p.hidden)
     AND NOT EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.pool p ON p.id=pp.pool_id
             WHERE pp.post_id=l2.post_id AND NOT p.hidden) AS hidden_only,
     EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id=pt.tag_id
             WHERE pt.post_id=l2.post_id AND tp.hide_from_listing) AS hidden_by_tag
   FROM public.post_listing l2 WHERE l2.post_id = ANY(p_ids)
 ) s
 WHERE l.post_id=s.post_id AND (l.hidden_only, l.hidden_by_tag) IS DISTINCT FROM (s.hidden_only, s.hidden_by_tag);
$$;
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_pool_post() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP IN ('INSERT','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT post_id FROM changed_new));
 END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT post_id FROM changed_old));
 END IF;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_pool_post_insert AFTER INSERT ON public.pool_post
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();
-- statement-break
CREATE TRIGGER post_listing_pool_post_delete AFTER DELETE ON public.pool_post
 REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();
-- statement-break
CREATE TRIGGER post_listing_pool_post_update AFTER UPDATE ON public.pool_post
 REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_pool_hidden() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.pool_post WHERE pool_id=NEW.id));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_pool_hidden AFTER UPDATE OF hidden ON public.pool
 FOR EACH ROW WHEN (OLD.hidden IS DISTINCT FROM NEW.hidden) EXECUTE FUNCTION public.post_listing_on_pool_hidden();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_post_tag() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_new c
    JOIN public.tag_policy tp ON tp.tag_id=c.tag_id WHERE tp.hide_from_listing));
 ELSE
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_old c
    JOIN public.tag_policy tp ON tp.tag_id=c.tag_id WHERE tp.hide_from_listing));
 END IF;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_post_tag_insert AFTER INSERT ON public.post_tag
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_tag();
-- statement-break
CREATE TRIGGER post_listing_post_tag_delete AFTER DELETE ON public.post_tag
 REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_tag();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_listing_on_tag_policy() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE t integer := COALESCE(NEW.tag_id, OLD.tag_id);
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.post_tag WHERE tag_id=t));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_tag_policy AFTER INSERT OR UPDATE OR DELETE ON public.tag_policy
 FOR EACH ROW EXECUTE FUNCTION public.post_listing_on_tag_policy();
-- statement-break
-- A row entering the listing (sync_post_listing) starts from its current pools and tags.
CREATE OR REPLACE FUNCTION public.post_listing_on_listing_insert() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_new));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_listing_seed_flags AFTER INSERT ON public.post_listing
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_listing_insert();
-- statement-break
CREATE INDEX IF NOT EXISTS ix_post_listing_visible ON public.post_listing(post_id) INCLUDE (file_size)
 WHERE NOT hidden_only AND NOT hidden_by_tag;
-- statement-break
CREATE INDEX IF NOT EXISTS ix_post_listing_visible_safe ON public.post_listing(post_id) INCLUDE (file_size)
 WHERE NOT hidden_only AND NOT hidden_by_tag AND safety='safe';
