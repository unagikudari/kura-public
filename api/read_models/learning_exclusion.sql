-- Posts never chosen for learning, decided when their inputs change (owner 2026-11-29 「二度と特殊化させるな」).
-- Before this, every not_excluded() call looked up the opt-out and youth tags by name and the learning-excluded
-- pools per post (~40 µs each; 676 ms for one review list, and in every training and GT query).
CREATE TABLE IF NOT EXISTS public.tag_policy (
 tag_id integer PRIMARY KEY REFERENCES public.tag(id) ON DELETE CASCADE,
 hide_from_listing boolean NOT NULL DEFAULT false,
 note text NOT NULL
);
-- statement-break
ALTER TABLE public.tag_policy ADD COLUMN IF NOT EXISTS exclude_from_learning boolean NOT NULL DEFAULT false;
-- statement-break
CREATE TABLE IF NOT EXISTS public.post_learning_exclusion (
 post_id integer PRIMARY KEY REFERENCES public.post(id) ON DELETE CASCADE ON UPDATE CASCADE
);
-- statement-break
-- The opt-out tag and, owner age-check ruling rule 5, every youth tag: the rule is by name (any of a tag's names),
-- so the names are data and every tag carrying one becomes a policy row, now and whenever a name is added.
CREATE TABLE IF NOT EXISTS public.tag_policy_name_rule (
 name text PRIMARY KEY,
 exclude_from_learning boolean NOT NULL DEFAULT false,
 note text NOT NULL
);
-- statement-break
INSERT INTO public.tag_policy_name_rule(name, exclude_from_learning, note)
 SELECT v.name, true, 'learning exclusion: opt-out tag or youth tag (owner age-check ruling, rule 5)'
 FROM unnest(ARRAY['tagger-training-exclude', 'loli', 'shota', 'child', 'female_child', 'male_child', 'aged_down',
                  'toddler', 'oppai_loli', 'baby', 'onee-shota', 'onii-shota',
                  'lolidom', 'toddlercon', 'onee-loli', 'child_on_child']) AS v(name)
ON CONFLICT (name) DO UPDATE SET exclude_from_learning = true;
-- statement-break
INSERT INTO public.tag_policy(tag_id, exclude_from_learning, note)
 SELECT DISTINCT n.tag_id, true, r.note FROM public.tag_name n JOIN public.tag_policy_name_rule r ON r.name = n.name
 WHERE r.exclude_from_learning
ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true;
-- statement-break
INSERT INTO public.post_learning_exclusion(post_id)
 SELECT pt.post_id FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id = pt.tag_id WHERE tp.exclude_from_learning
 UNION
 SELECT pp.post_id FROM public.pool_post pp JOIN public.tagger_auto_exclude_pool x ON x.pool_id = pp.pool_id WHERE x.excluded
ON CONFLICT DO NOTHING;
-- statement-break
CREATE OR REPLACE FUNCTION public.post_learning_exclusion_refresh(p_ids integer[]) RETURNS void LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 DELETE FROM public.post_learning_exclusion e WHERE e.post_id = ANY(p_ids)
  AND NOT EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id = pt.tag_id
                  WHERE pt.post_id = e.post_id AND tp.exclude_from_learning)
  AND NOT EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.tagger_auto_exclude_pool x ON x.pool_id = pp.pool_id
                  WHERE pp.post_id = e.post_id AND x.excluded);
 INSERT INTO public.post_learning_exclusion(post_id)
  SELECT p.id FROM public.post p WHERE p.id = ANY(p_ids) AND (
   EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id = pt.tag_id
           WHERE pt.post_id = p.id AND tp.exclude_from_learning)
   OR EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.tagger_auto_exclude_pool x ON x.pool_id = pp.pool_id
              WHERE pp.post_id = p.id AND x.excluded))
 ON CONFLICT DO NOTHING;
END $$;
-- statement-break
CREATE OR REPLACE FUNCTION public.post_learning_exclusion_on_post_tag() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP = 'INSERT' THEN
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_new c
    JOIN public.tag_policy tp ON tp.tag_id = c.tag_id WHERE tp.exclude_from_learning));
 ELSE
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_old c
    JOIN public.tag_policy tp ON tp.tag_id = c.tag_id WHERE tp.exclude_from_learning));
 END IF;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_learning_exclusion_post_tag_insert AFTER INSERT ON public.post_tag
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_post_tag();
-- statement-break
CREATE TRIGGER post_learning_exclusion_post_tag_delete AFTER DELETE ON public.post_tag
 REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_post_tag();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_learning_exclusion_on_pool_post() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP IN ('INSERT','UPDATE') THEN
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_new c
    JOIN public.tagger_auto_exclude_pool x ON x.pool_id = c.pool_id WHERE x.excluded));
 END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_old c
    JOIN public.tagger_auto_exclude_pool x ON x.pool_id = c.pool_id WHERE x.excluded));
 END IF;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_learning_exclusion_pool_post_insert AFTER INSERT ON public.pool_post
 REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();
-- statement-break
CREATE TRIGGER post_learning_exclusion_pool_post_delete AFTER DELETE ON public.pool_post
 REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();
-- statement-break
CREATE TRIGGER post_learning_exclusion_pool_post_update AFTER UPDATE ON public.pool_post
 REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_learning_exclusion_on_exclude_pool() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE p integer := COALESCE(NEW.pool_id, OLD.pool_id);
BEGIN
 PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT post_id FROM public.pool_post WHERE pool_id = p));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_learning_exclusion_exclude_pool AFTER INSERT OR UPDATE OR DELETE ON public.tagger_auto_exclude_pool
 FOR EACH ROW EXECUTE FUNCTION public.post_learning_exclusion_on_exclude_pool();
-- statement-break
CREATE OR REPLACE FUNCTION public.post_learning_exclusion_on_tag_policy() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE t integer := COALESCE(NEW.tag_id, OLD.tag_id);
BEGIN
 PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT post_id FROM public.post_tag WHERE tag_id = t));
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER post_learning_exclusion_tag_policy AFTER INSERT OR UPDATE OF exclude_from_learning OR DELETE ON public.tag_policy
 FOR EACH ROW EXECUTE FUNCTION public.post_learning_exclusion_on_tag_policy();
-- statement-break
CREATE OR REPLACE FUNCTION public.tag_policy_on_tag_name() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 INSERT INTO public.tag_policy(tag_id, exclude_from_learning, note)
  SELECT NEW.tag_id, true, r.note FROM public.tag_policy_name_rule r WHERE r.name = NEW.name AND r.exclude_from_learning
 ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true;
 RETURN NULL;
END $$;
-- statement-break
CREATE TRIGGER tag_policy_tag_name AFTER INSERT OR UPDATE OF name, tag_id ON public.tag_name
 FOR EACH ROW EXECUTE FUNCTION public.tag_policy_on_tag_name();
