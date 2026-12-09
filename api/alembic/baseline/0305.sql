-- kura fresh-install baseline at revision 0305 (scripts/schema_baseline.py, generator 2).
-- Loaded by ops/install/database.py create as a superuser; never edited by hand.
--
-- PostgreSQL database dump
--



SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: claim_storage; Type: SCHEMA; Schema: -; Owner: kura
--

CREATE SCHEMA claim_storage;


ALTER SCHEMA claim_storage OWNER TO kura;

--
-- Name: collector_next; Type: SCHEMA; Schema: -; Owner: kura
--

CREATE SCHEMA collector_next;


ALTER SCHEMA collector_next OWNER TO kura;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: kura
--

-- *not* creating schema, since initdb creates it


ALTER SCHEMA public OWNER TO kura;

--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: kura
--

COMMENT ON SCHEMA public IS '';


--
-- Name: fuzzystrmatch; Type: EXTENSION; Schema: -; Owner: -
--



--
-- Name: EXTENSION fuzzystrmatch; Type: COMMENT; Schema: -; Owner: 
--



--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--



--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: 
--



--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--



--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: 
--



--
-- Name: actor_read_only(); Type: FUNCTION; Schema: claim_storage; Owner: kura
--

CREATE FUNCTION claim_storage.actor_read_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN RAISE EXCEPTION 'Claimant identity is immutable; register a distinct source identity'; END $$;


ALTER FUNCTION claim_storage.actor_read_only() OWNER TO kura;

--
-- Name: legacy_write(); Type: FUNCTION; Schema: claim_storage; Owner: kura
--

CREATE FUNCTION claim_storage.legacy_write() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE actor bigint; affected integer;
BEGIN
 IF TG_RELID<>'public.post_tag_actor_claim'::regclass THEN
   RAISE EXCEPTION 'Claim compatibility writer is restricted to its public view';
 END IF;
 IF TG_OP='DELETE' THEN
   DELETE FROM claim_storage.claim c USING claim_storage.actor a
   WHERE c.post_id=OLD.post_id AND c.tag_id=OLD.tag_id AND c.actor_key=a.id AND a.actor_id=OLD.actor_id;
   GET DIAGNOSTICS affected=ROW_COUNT;
   IF affected=0 THEN RETURN NULL; END IF;
   RETURN OLD;
 END IF;
 INSERT INTO claim_storage.actor(actor_id) VALUES(NEW.actor_id) ON CONFLICT DO NOTHING;
 SELECT id INTO STRICT actor FROM claim_storage.actor WHERE actor_id=NEW.actor_id;
 IF TG_OP='INSERT' THEN
   INSERT INTO claim_storage.claim(post_id,tag_id,actor_key,claimed_at)
   VALUES(NEW.post_id,NEW.tag_id,actor,NEW.claimed_at);
 ELSE
   UPDATE claim_storage.claim c SET post_id=NEW.post_id,tag_id=NEW.tag_id,
     actor_key=actor,claimed_at=NEW.claimed_at FROM claim_storage.actor a
   WHERE c.post_id=OLD.post_id AND c.tag_id=OLD.tag_id AND c.actor_key=a.id AND a.actor_id=OLD.actor_id;
   GET DIAGNOSTICS affected=ROW_COUNT;
   IF affected=0 THEN RETURN NULL; END IF;
 END IF;
 RETURN NEW;
END $$;


ALTER FUNCTION claim_storage.legacy_write() OWNER TO kura;

--
-- Name: reject_label_rewrite(); Type: FUNCTION; Schema: collector_next; Owner: kura
--

CREATE FUNCTION collector_next.reject_label_rewrite() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN RAISE EXCEPTION 'collector label evidence is append-only'; END;
$$;


ALTER FUNCTION collector_next.reject_label_rewrite() OWNER TO kura;

--
-- Name: age_answer_closes_questions(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_answer_closes_questions() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE v_prev text := coalesce(current_setting('kura.age_write', true), 'off');
BEGIN
    PERFORM set_config('kura.age_write', 'on', true);
    IF TG_TABLE_NAME = 'age_answer' THEN
        UPDATE public.age_question q SET withdrawn_at = now(), withdrawn_by_user_id = n.answered_by_user_id,
               withdrawn_reason = 'owner answered not_child', closed_by_answer_id = n.id   -- 0269: which answer closed it
          FROM new_rows n
          JOIN public.post p0 ON p0.id = n.post_id
          JOIN public.post p ON p.id = coalesce(CASE WHEN p0.status = 'exact_dup' THEN p0.duplicate_of END, p0.id)
                             OR (p.status = 'exact_dup' AND p.duplicate_of = coalesce(CASE WHEN p0.status = 'exact_dup' THEN p0.duplicate_of END, p0.id))
         WHERE n.answer = 'not_child' AND q.post_id = p.id AND q.withdrawn_at IS NULL;
    ELSE
        UPDATE public.character_age_question q SET withdrawn_at = now(), withdrawn_by_user_id = n.answered_by_user_id,
               withdrawn_reason = 'owner answered not_minor'
          FROM new_rows n WHERE n.verdict = 'not_minor' AND q.character_key = n.character_key AND q.withdrawn_at IS NULL;
    END IF;
    PERFORM set_config('kura.age_write', v_prev, true);
    RETURN NULL;
END $$;


ALTER FUNCTION public.age_answer_closes_questions() OWNER TO kura;

--
-- Name: age_answer_record(integer, text, bigint, integer, text, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_answer_record(p_post_id integer, p_answer text, p_question_id bigint, p_answered_by_user_id integer, p_via text, p_note text DEFAULT ''::text) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE v_id bigint;
BEGIN
    -- the database itself knows who the owner is: an agent's session or token never answers
    IF NOT EXISTS (SELECT 1 FROM public.kura_owner o WHERE o.user_id = p_answered_by_user_id) THEN
        RAISE EXCEPTION 'age_answer_record: user % is not the owner; only the owner answers age questions', p_answered_by_user_id
              USING ERRCODE = '42501';
    END IF;
    PERFORM set_config('kura.age_write', 'on', true);
    INSERT INTO public.age_answer (post_id, answer, question_id, answered_by_user_id, via, note)
    VALUES (p_post_id, p_answer, p_question_id, p_answered_by_user_id, p_via, coalesce(p_note, '')) RETURNING id INTO v_id;
    PERFORM set_config('kura.age_write', 'off', true);
    RETURN v_id;
END $$;


ALTER FUNCTION public.age_answer_record(p_post_id integer, p_answer text, p_question_id bigint, p_answered_by_user_id integer, p_via text, p_note text) OWNER TO kura;

--
-- Name: age_answer_retract(bigint, integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_answer_retract(p_answer_id bigint, p_user_id integer) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE v_post integer; v_reopened integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.kura_owner o WHERE o.user_id = p_user_id) THEN
        RAISE EXCEPTION 'age_answer_retract: user % is not the owner; only the owner takes an answer back', p_user_id
              USING ERRCODE = '42501';
    END IF;
    PERFORM set_config('kura.age_write', 'on', true);
    SELECT a.post_id INTO v_post FROM public.age_answer a
     WHERE a.id = p_answer_id AND NOT EXISTS (SELECT 1 FROM public.age_answer_retraction r WHERE r.answer_id = a.id);
    IF v_post IS NULL THEN
        RAISE EXCEPTION 'age_answer_retract: answer % does not exist or is already retracted', p_answer_id
              USING ERRCODE = 'P0002';
    END IF;
    INSERT INTO public.age_answer_retraction (answer_id, retracted_by_user_id) VALUES (p_answer_id, p_user_id);
    UPDATE public.age_question SET withdrawn_at = NULL, withdrawn_by_user_id = NULL, withdrawn_reason = NULL,
           closed_by_answer_id = NULL
     WHERE closed_by_answer_id = p_answer_id;
    GET DIAGNOSTICS v_reopened = ROW_COUNT;
    PERFORM public.age_state_refresh(ARRAY[v_post]);
    PERFORM set_config('kura.age_write', 'off', true);
    RETURN v_reopened;
END $$;


ALTER FUNCTION public.age_answer_retract(p_answer_id bigint, p_user_id integer) OWNER TO kura;

--
-- Name: age_latest_answer(integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_latest_answer(p_post_id integer) RETURNS TABLE(answer text, answered_by_user_id integer)
    LANGUAGE sql STABLE
    AS $$
    WITH root AS (SELECT coalesce(CASE WHEN p.status = 'exact_dup' THEN p.duplicate_of END, p.id) AS id
                    FROM public.post p WHERE p.id = p_post_id),
         grp AS (SELECT p.id FROM public.post p, root
                  WHERE p.id = root.id OR (p.status = 'exact_dup' AND p.duplicate_of = root.id))
    SELECT a.answer, a.answered_by_user_id FROM public.age_answer a JOIN grp ON grp.id = a.post_id
     WHERE NOT EXISTS (SELECT 1 FROM public.age_answer_retraction r WHERE r.answer_id = a.id)   -- 0269
     ORDER BY a.answered_at DESC, a.id DESC LIMIT 1
$$;


ALTER FUNCTION public.age_latest_answer(p_post_id integer) OWNER TO kura;

--
-- Name: age_question_refuse_answered(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_question_refuse_answered() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_TABLE_NAME = 'age_question' THEN
        IF (SELECT answer FROM public.age_latest_answer(NEW.post_id)) = 'not_child' THEN
            RAISE EXCEPTION 'post % is answered not_child by the owner; it is not asked again (owner 2026-12-05)', NEW.post_id
                  USING ERRCODE = '23514';
        END IF;
    ELSIF (SELECT verdict FROM public.character_age_answer WHERE character_key = NEW.character_key
            ORDER BY answered_at DESC, id DESC LIMIT 1) = 'not_minor' THEN
        RAISE EXCEPTION 'character % is answered not_minor by the owner; it is not asked again (owner 2026-12-05)', NEW.character_key
              USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.age_question_refuse_answered() OWNER TO kura;

--
-- Name: age_question_withdraw(bigint, integer, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_question_withdraw(p_question_id bigint, p_by_user_id integer, p_reason text) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE v_post integer;
BEGIN
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN
        RAISE EXCEPTION 'age_question_withdraw: a reason is required' USING ERRCODE = '22023';
    END IF;
    PERFORM set_config('kura.age_write', 'on', true);
    UPDATE public.age_question SET withdrawn_at = now(), withdrawn_by_user_id = p_by_user_id, withdrawn_reason = p_reason
     WHERE id = p_question_id AND withdrawn_at IS NULL RETURNING post_id INTO v_post;
    PERFORM set_config('kura.age_write', 'off', true);
    IF v_post IS NULL THEN
        IF EXISTS (SELECT 1 FROM public.age_question WHERE id = p_question_id) THEN
            RAISE EXCEPTION 'age_question_withdraw: question % is already withdrawn', p_question_id USING ERRCODE = '55000';
        END IF;
        RAISE EXCEPTION 'age_question_withdraw: no question %', p_question_id USING ERRCODE = 'P0002';
    END IF;
END $$;


ALTER FUNCTION public.age_question_withdraw(p_question_id bigint, p_by_user_id integer, p_reason text) OWNER TO kura;

--
-- Name: age_state_from_rows(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_state_from_rows() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM public.age_state_refresh(ARRAY(SELECT DISTINCT post_id FROM new_rows));
    RETURN NULL;
END $$;


ALTER FUNCTION public.age_state_from_rows() OWNER TO kura;

--
-- Name: age_state_post_changed(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_state_post_changed() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF OLD.duplicate_of IS DISTINCT FROM NEW.duplicate_of THEN
        PERFORM public.post_work_mark(ARRAY[NEW.id, OLD.duplicate_of, NEW.duplicate_of]);   -- #284
    END IF;
    IF EXISTS (SELECT 1 FROM public.age_state s WHERE s.post_id IN (NEW.id, OLD.duplicate_of, NEW.duplicate_of))
       OR EXISTS (SELECT 1 FROM public.age_question q WHERE q.post_id IN (NEW.id, OLD.duplicate_of, NEW.duplicate_of))
       OR EXISTS (SELECT 1 FROM public.age_answer a WHERE a.post_id IN (NEW.id, OLD.duplicate_of, NEW.duplicate_of)) THEN
        PERFORM public.age_state_refresh(array_remove(ARRAY[NEW.id, OLD.duplicate_of, NEW.duplicate_of], NULL));
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.age_state_post_changed() OWNER TO kura;

--
-- Name: age_state_refresh(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_state_refresh(p_post_ids integer[]) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE v_n integer; v_prev text := coalesce(current_setting('kura.age_write', true), 'off');
BEGIN
    PERFORM set_config('kura.age_write', 'on', true);
    CREATE TEMP TABLE IF NOT EXISTS _age_roots (root integer PRIMARY KEY) ON COMMIT DROP;
    TRUNCATE _age_roots;
    INSERT INTO _age_roots SELECT DISTINCT coalesce(CASE WHEN p.status = 'exact_dup' THEN p.duplicate_of END, p.id)
      FROM public.post p WHERE p.id = ANY(p_post_ids) ON CONFLICT DO NOTHING;
    CREATE TEMP TABLE IF NOT EXISTS _age_members (post_id integer PRIMARY KEY, root integer NOT NULL) ON COMMIT DROP;
    TRUNCATE _age_members;
    INSERT INTO _age_members SELECT p.id, r.root FROM _age_roots r JOIN public.post p
      ON p.id = r.root OR (p.status = 'exact_dup' AND p.duplicate_of = r.root) ON CONFLICT DO NOTHING;
    DELETE FROM public.age_state s USING _age_members m WHERE s.post_id = m.post_id;
    DELETE FROM public.age_state s WHERE s.post_id = ANY(p_post_ids);   -- a post that left its group
    WITH la AS (SELECT DISTINCT ON (m.root) m.root, a.answer, a.answered_at, a.post_id AS answered_on
                  FROM public.age_answer a JOIN _age_members m ON m.post_id = a.post_id
                 WHERE NOT EXISTS (SELECT 1 FROM public.age_answer_retraction r WHERE r.answer_id = a.id)   -- 0269
                 ORDER BY m.root, a.answered_at DESC, a.id DESC),
         oq AS (SELECT m.root, max(q.asked_at) AS asked_at, array_agg(DISTINCT q.reason ORDER BY q.reason) AS reasons
                  FROM public.age_question q JOIN _age_members m ON m.post_id = q.post_id
                 WHERE q.withdrawn_at IS NULL GROUP BY m.root)
    INSERT INTO public.age_state (post_id, state, reasons, answered_on, updated_at)
    SELECT m.post_id,
           CASE WHEN la.answer IS NOT NULL AND (oq.asked_at IS NULL OR la.answered_at >= oq.asked_at) THEN la.answer
                ELSE 'pending' END,
           coalesce(oq.reasons, '{}'), la.answered_on, now()
      FROM _age_members m LEFT JOIN la ON la.root = m.root LEFT JOIN oq ON oq.root = m.root
     WHERE la.root IS NOT NULL OR oq.root IS NOT NULL;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    PERFORM set_config('kura.age_write', v_prev, true);
    RETURN v_n;
END $$;


ALTER FUNCTION public.age_state_refresh(p_post_ids integer[]) OWNER TO kura;

--
-- Name: age_tag_policy(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_tag_policy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        UPDATE public.tag_policy SET exclude_from_learning = true WHERE tag_id = NEW.tag_id;
        IF NOT FOUND THEN
            INSERT INTO public.tag_policy (tag_id, exclude_from_learning, note)
            VALUES (NEW.tag_id, true, 'age tag (age_tag): ' || NEW.note);
        END IF;
    ELSE
        UPDATE public.tag_policy SET exclude_from_learning = false WHERE tag_id = OLD.tag_id;
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.age_tag_policy() OWNER TO kura;

--
-- Name: age_write_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.age_write_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NOT (TG_TABLE_NAME IN ('age_question','character_age_question') AND TG_OP = 'INSERT')
       AND current_setting('kura.age_write', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION '% is written only by INSERT into age_question, age_question_withdraw and age_answer_record (#194)', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME IN ('age_answer','character_age_answer') AND TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION '% is append-only (the latest answer counts)', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME IN ('age_question','character_age_question') AND TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '% is append-only (withdraw instead)', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME = 'character_age_question' AND TG_OP = 'UPDATE' THEN
        IF (NEW.character_key, NEW.evidence, NEW.asked_by_user_id, NEW.via, NEW.asked_at)
           IS DISTINCT FROM (OLD.character_key, OLD.evidence, OLD.asked_by_user_id, OLD.via, OLD.asked_at) THEN
            RAISE EXCEPTION 'character_age_question: only the withdrawal columns may change';
        END IF;
    END IF;
    IF TG_TABLE_NAME = 'age_question' AND TG_OP = 'UPDATE' THEN   -- nested: plpgsql does not short-circuit NEW's fields
        IF (NEW.post_id, NEW.reason, NEW.evidence, NEW.note, NEW.asked_by_user_id, NEW.via, NEW.asked_at)
           IS DISTINCT FROM (OLD.post_id, OLD.reason, OLD.evidence, OLD.note, OLD.asked_by_user_id, OLD.via, OLD.asked_at) THEN
            RAISE EXCEPTION 'age_question: only the withdrawal columns may change';
        END IF;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;


ALTER FUNCTION public.age_write_guard() OWNER TO kura;

--
-- Name: attach_source_pool(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.attach_source_pool() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    pr RECORD;
    nxt INT;
BEGIN
    IF NEW.source IS NULL OR NEW.source = '' THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.source IS NOT DISTINCT FROM NEW.source THEN
        RETURN NEW;
    END IF;
    FOR pr IN
        SELECT pool_id FROM pool_url WHERE url = NEW.source
    LOOP
        SELECT COALESCE(MAX(ord), -1) + 1 INTO nxt
          FROM pool_post WHERE pool_id = pr.pool_id;
        INSERT INTO pool_post (pool_id, post_id, ord)
        VALUES (pr.pool_id, NEW.id, nxt)
        ON CONFLICT (pool_id, post_id) DO NOTHING;
    END LOOP;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.attach_source_pool() OWNER TO kura;

--
-- Name: censor_annotation_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.censor_annotation_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."censor_annotation" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.censor_annotation_dup_skip() OWNER TO kura;

--
-- Name: censor_pair_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.censor_pair_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."censor_pair" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.censor_pair_dup_skip() OWNER TO kura;

--
-- Name: censor_pair_search_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.censor_pair_search_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."censor_pair_search" WHERE post_id=NEW.post_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.censor_pair_search_dup_skip() OWNER TO kura;

--
-- Name: censor_pair_search_scope_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.censor_pair_search_scope_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."censor_pair_search_scope" WHERE pool_id=NEW.pool_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.censor_pair_search_scope_dup_skip() OWNER TO kura;

--
-- Name: censor_trained_post_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.censor_trained_post_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."censor_trained_post" WHERE post_id=NEW.post_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.censor_trained_post_dup_skip() OWNER TO kura;

--
-- Name: character_age_answer_record(text, text, text, bigint, integer, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_age_answer_record(p_character_key text, p_verdict text, p_reason text, p_question_id bigint, p_answered_by_user_id integer, p_via text, p_answered_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE v_id bigint;
BEGIN
    IF p_answered_at IS NOT NULL AND p_via <> 'migration' THEN   -- only the move dates an answer when the owner said it
        RAISE EXCEPTION 'character_age_answer_record: only a migration may date an answer' USING ERRCODE = '22023';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.kura_owner o WHERE o.user_id = p_answered_by_user_id) THEN
        RAISE EXCEPTION 'character_age_answer_record: user % is not the owner; only the owner answers a character''s age',
              p_answered_by_user_id USING ERRCODE = '42501';
    END IF;
    PERFORM set_config('kura.age_write', 'on', true);
    INSERT INTO public.character_age_answer (character_key, verdict, reason, question_id, answered_by_user_id, via, answered_at)
    VALUES (p_character_key, p_verdict, coalesce(p_reason, ''), p_question_id, p_answered_by_user_id, p_via,
            coalesce(p_answered_at, now())) RETURNING id INTO v_id;
    PERFORM set_config('kura.age_write', 'off', true);
    RETURN v_id;
END $$;


ALTER FUNCTION public.character_age_answer_record(p_character_key text, p_verdict text, p_reason text, p_question_id bigint, p_answered_by_user_id integer, p_via text, p_answered_at timestamp with time zone) OWNER TO kura;

--
-- Name: character_age_question_withdraw(bigint, integer, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_age_question_withdraw(p_question_id bigint, p_by_user_id integer, p_reason text) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE v_key text;
BEGIN
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN
        RAISE EXCEPTION 'character_age_question_withdraw: a reason is required' USING ERRCODE = '22023';
    END IF;
    PERFORM set_config('kura.age_write', 'on', true);
    UPDATE public.character_age_question SET withdrawn_at = now(), withdrawn_by_user_id = p_by_user_id, withdrawn_reason = p_reason
     WHERE id = p_question_id AND withdrawn_at IS NULL RETURNING character_key INTO v_key;
    PERFORM set_config('kura.age_write', 'off', true);
    IF v_key IS NULL THEN
        IF EXISTS (SELECT 1 FROM public.character_age_question WHERE id = p_question_id) THEN
            RAISE EXCEPTION 'character_age_question_withdraw: question % is already withdrawn', p_question_id USING ERRCODE = '55000';
        END IF;
        RAISE EXCEPTION 'character_age_question_withdraw: no question %', p_question_id USING ERRCODE = 'P0002';
    END IF;
END $$;


ALTER FUNCTION public.character_age_question_withdraw(p_question_id bigint, p_by_user_id integer, p_reason text) OWNER TO kura;

--
-- Name: character_candidate_count_del(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_candidate_count_del() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    UPDATE public.character_candidate_count c SET n = greatest(c.n - d.k, 0)
      FROM (SELECT tag_id, count(*) AS k FROM old_rows GROUP BY tag_id) d WHERE c.tag_id = d.tag_id;
    RETURN NULL;
END $$;


ALTER FUNCTION public.character_candidate_count_del() OWNER TO kura;

--
-- Name: character_candidate_count_ins(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_candidate_count_ins() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    INSERT INTO public.character_candidate_count (tag_id, n)
    SELECT tag_id, count(*) FROM new_rows GROUP BY tag_id
    ON CONFLICT (tag_id) DO UPDATE SET n = character_candidate_count.n + EXCLUDED.n;
    RETURN NULL;
END $$;


ALTER FUNCTION public.character_candidate_count_ins() OWNER TO kura;

--
-- Name: character_candidate_move_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_candidate_move_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
END $$;


ALTER FUNCTION public.character_candidate_move_append_only() OWNER TO kura;

--
-- Name: character_link_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_link_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF current_setting('kura.character_write', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION '% is written only by kura_character_link_lora / kura_character_unlink_lora / character_words_family_record (#210)',
              TG_TABLE_NAME USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' OR (TG_TABLE_NAME = 'character_words_family' AND TG_OP = 'UPDATE') THEN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.character_link_guard() OWNER TO kura;

--
-- Name: character_words_family_record(text, text, text, jsonb, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.character_words_family_record(p_character_key text, p_family text, p_status text, p_evidence jsonb, p_by text) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE v_id bigint;
BEGIN
    PERFORM set_config('kura.character_write', 'on', true);
    INSERT INTO public.character_words_family (character_key, family, status, evidence, recorded_by)
    VALUES (p_character_key, p_family, p_status, coalesce(p_evidence, '{}'), p_by) RETURNING id INTO v_id;
    PERFORM set_config('kura.character_write', 'off', true);
    RETURN v_id;
END $$;


ALTER FUNCTION public.character_words_family_record(p_character_key text, p_family text, p_status text, p_evidence jsonb, p_by text) OWNER TO kura;

--
-- Name: human_observation_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.human_observation_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'observation is append-only (retract with a new row)'; END IF;
    IF current_setting('kura.human_observation_write', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'observation is written only by observation_record (#242)' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.human_observation_guard() OWNER TO kura;

--
-- Name: human_observation_record(integer, text, text, jsonb, text, timestamp with time zone, bigint, text, text, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.human_observation_record(p_post_id integer, p_domain text, p_subject text, p_detail jsonb, p_observed_by text, p_observed_at timestamp with time zone, p_retracts_id bigint, p_reason text, p_source text, p_source_ref text) RETURNS bigint
    LANGUAGE sql
    AS $$
    SELECT public.observation_record(p_post_id, p_domain, p_subject, p_detail, p_observed_by, 'human', p_observed_at,
                                     p_retracts_id, p_reason, p_source, p_source_ref)
$$;


ALTER FUNCTION public.human_observation_record(p_post_id integer, p_domain text, p_subject text, p_detail jsonb, p_observed_by text, p_observed_at timestamp with time zone, p_retracts_id bigint, p_reason text, p_source text, p_source_ref text) OWNER TO kura;

--
-- Name: kura_character_link_lora(text, integer, numeric, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.kura_character_link_lora(p_character_key text, p_lora_asset_id integer, p_weight numeric, p_by text) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE v_id bigint;
BEGIN
    PERFORM set_config('kura.character_write', 'on', true);
    INSERT INTO public.kura_character_lora (character_key, lora_asset_id, weight, linked_by)
    VALUES (p_character_key, p_lora_asset_id, coalesce(p_weight, 0.8), p_by)
    ON CONFLICT (character_key, lora_asset_id) WHERE unlinked_at IS NULL DO NOTHING RETURNING id INTO v_id;
    PERFORM set_config('kura.character_write', 'off', true);
    RETURN v_id;
END $$;


ALTER FUNCTION public.kura_character_link_lora(p_character_key text, p_lora_asset_id integer, p_weight numeric, p_by text) OWNER TO kura;

--
-- Name: kura_character_unlink_lora(bigint, text, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.kura_character_unlink_lora(p_id bigint, p_by text, p_reason text) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN RAISE EXCEPTION 'a reason is required' USING ERRCODE = '22023'; END IF;
    PERFORM set_config('kura.character_write', 'on', true);
    UPDATE public.kura_character_lora SET unlinked_at = now(), unlinked_by = p_by, unlinked_reason = p_reason
     WHERE id = p_id AND unlinked_at IS NULL;
    PERFORM set_config('kura.character_write', 'off', true);
    IF NOT FOUND THEN RAISE EXCEPTION 'no linked row %', p_id USING ERRCODE = 'P0002'; END IF;
END $$;


ALTER FUNCTION public.kura_character_unlink_lora(p_id bigint, p_by text, p_reason text) OWNER TO kura;

--
-- Name: kura_node_history_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.kura_node_history_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'kura_node_setting_history is append-only (no %) -- write a new setting instead', TG_OP;
        END $$;


ALTER FUNCTION public.kura_node_history_append_only() OWNER TO kura;

--
-- Name: kura_node_no_delete(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.kura_node_no_delete() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'a node retires (retired_at), it is never deleted';
        END $$;


ALTER FUNCTION public.kura_node_no_delete() OWNER TO kura;

--
-- Name: kura_task_event_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.kura_task_event_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'kura_task_event is append-only (no %) -- record a new event instead', TG_OP;
        END $$;


ALTER FUNCTION public.kura_task_event_append_only() OWNER TO kura;

--
-- Name: lora_asset_retire(integer, text, text, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.lora_asset_retire(p_id integer, p_by text, p_reason text, p_source text) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM set_config('kura.lora_retire', 'on', true);
    UPDATE public.lora_asset SET status = 'retired', retired_at = now(), retired_by = p_by, retired_reason = p_reason,
           retired_source = p_source, updated_at = now()
     WHERE id = p_id;
    PERFORM set_config('kura.lora_retire', 'off', true);
    IF NOT FOUND THEN RAISE EXCEPTION 'lora_asset % not found', p_id USING ERRCODE = 'P0002'; END IF;
END $$;


ALTER FUNCTION public.lora_asset_retire(p_id integer, p_by text, p_reason text, p_source text) OWNER TO kura;

--
-- Name: lora_asset_retire_only_by_function(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.lora_asset_retire_only_by_function() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status = 'retired' AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'retired')
       AND coalesce(current_setting('kura.lora_retire', true), 'off') <> 'on' THEN
        RAISE EXCEPTION 'lora_asset %: status retired is written only by lora_asset_retire(id, by, reason, source) (#196)', NEW.id
              USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.lora_asset_retire_only_by_function() OWNER TO kura;

--
-- Name: lora_concept_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.lora_concept_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."lora_concept" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.lora_concept_dup_skip() OWNER TO kura;

--
-- Name: lora_model_view_insert(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.lora_model_view_insert() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    DECLARE aid integer;
    BEGIN
        INSERT INTO lora_asset (id, name, status, origin, kind, base_model, canonical_path,
                                comfy_ref, sha256, size_bytes, created_by, source_url,
                                preview_post_id, imported_at, created_at, updated_at, notes)
        VALUES (COALESCE(NEW.id, nextval('lora_asset_id_seq')), NEW.name,
                CASE WHEN NEW.status IN ('available', 'retired') THEN NEW.status ELSE 'pending' END,
                COALESCE(NEW.origin, 'trained'), NEW.kind, NEW.base_model, NEW.canonical_path,
                NEW.comfy_ref, NEW.sha256, NEW.size_bytes, NEW.created_by, NEW.source_url,
                NEW.preview_post_id, NEW.imported_at, COALESCE(NEW.created_at, now()),
                COALESCE(NEW.updated_at, now()), NEW.notes)
        RETURNING id INTO aid;
        IF NEW.status IN ('queued', 'training', 'failed')
           OR NEW.params IS NOT NULL OR NEW.job_spec IS NOT NULL
           OR NEW.cur_step IS NOT NULL OR NEW.final_loss IS NOT NULL THEN
            INSERT INTO lora_training_run (asset_id, state, cur_step, total_steps, cur_epoch,
                                           eta_seconds, progress_at, final_loss, params,
                                           job_spec, started_at)
            VALUES (aid,
                    CASE NEW.status WHEN 'training' THEN 'running'
                                    WHEN 'failed' THEN 'failed'
                                    WHEN 'queued' THEN 'queued'
                                    ELSE 'done' END,
                    NEW.cur_step, NEW.total_steps, NEW.cur_epoch, NEW.eta_seconds,
                    NEW.progress_at, NEW.final_loss, NEW.params, NEW.job_spec,
                    CASE WHEN NEW.status = 'training' THEN now() END);
        END IF;
        NEW.id := aid;
        RETURN NEW;
    END $$;


ALTER FUNCTION public.lora_model_view_insert() OWNER TO kura;

--
-- Name: lora_post_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.lora_post_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."lora_post" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.lora_post_dup_skip() OWNER TO kura;

--
-- Name: observation_record(integer, text, text, jsonb, text, text, timestamp with time zone, bigint, text, text, text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.observation_record(p_post_id integer, p_domain text, p_subject text, p_detail jsonb, p_observer text, p_observer_kind text, p_observed_at timestamp with time zone, p_retracts_id bigint, p_reason text, p_source text, p_source_ref text) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE v_id bigint; v_kind text;
BEGIN
    IF p_retracts_id IS NOT NULL THEN
        SELECT observer_kind INTO v_kind FROM public.observation WHERE id = p_retracts_id;
        IF v_kind IS DISTINCT FROM p_observer_kind THEN   -- ④ an agent never retracts a person's observation
            RAISE EXCEPTION 'observation %: a % observation can only be retracted by a % observer', p_retracts_id, v_kind, v_kind
                  USING ERRCODE = '42501';
        END IF;
    END IF;
    PERFORM set_config('kura.human_observation_write', 'on', true);
    INSERT INTO public.observation (post_id, domain, subject, detail, observer, observer_kind, observed_at, retracts_id,
                                    reason, source, source_ref)
    VALUES (p_post_id, p_domain, p_subject, p_detail, p_observer, p_observer_kind, coalesce(p_observed_at, now()),
            p_retracts_id, p_reason, p_source, p_source_ref)
    ON CONFLICT (source_ref) WHERE source_ref IS NOT NULL DO NOTHING RETURNING id INTO v_id;
    PERFORM set_config('kura.human_observation_write', 'off', true);
    RETURN v_id;
END $$;


ALTER FUNCTION public.observation_record(p_post_id integer, p_domain text, p_subject text, p_detail jsonb, p_observer text, p_observer_kind text, p_observed_at timestamp with time zone, p_retracts_id bigint, p_reason text, p_source text, p_source_ref text) OWNER TO kura;

--
-- Name: pool_best_cover(integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_best_cover(p_pool_id integer) RETURNS integer
    LANGUAGE sql STABLE
    AS $$
    SELECT pp.post_id
    FROM pool_post pp
    JOIN post po ON po.id = pp.post_id
    WHERE pp.pool_id = p_pool_id
    ORDER BY (po.status = 'ok' AND po.thumbnail IS NOT NULL
              AND octet_length(po.thumbnail) >= 1000) DESC,
             pp.ord ASC
    LIMIT 1
$$;


ALTER FUNCTION public.pool_best_cover(p_pool_id integer) OWNER TO kura;

--
-- Name: pool_category_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_category_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool_category" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_category_dup_skip() OWNER TO kura;

--
-- Name: pool_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_dup_skip() OWNER TO kura;

--
-- Name: pool_name_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_name_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool_name" WHERE pool_name_id=NEW.pool_name_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_name_dup_skip() OWNER TO kura;

--
-- Name: pool_post_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_post_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool_post" WHERE pool_id=NEW.pool_id AND post_id=NEW.post_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_post_dup_skip() OWNER TO kura;

--
-- Name: pool_post_sync_cover(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_post_sync_cover() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE v INT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        v := pool_best_cover(NEW.pool_id);
        UPDATE pool SET cover_post_id = v, last_edit_time = NOW()
        WHERE id = NEW.pool_id AND cover_post_id IS DISTINCT FROM v;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        v := pool_best_cover(OLD.pool_id);
        UPDATE pool SET cover_post_id = v, last_edit_time = NOW()
        WHERE id = OLD.pool_id AND cover_post_id IS DISTINCT FROM v;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;


ALTER FUNCTION public.pool_post_sync_cover() OWNER TO kura;

--
-- Name: pool_state_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_state_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool_state" WHERE pool_id=NEW.pool_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_state_dup_skip() OWNER TO kura;

--
-- Name: pool_url_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.pool_url_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."pool_url" WHERE pool_id=NEW.pool_id AND url=NEW.url) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.pool_url_dup_skip() OWNER TO kura;

--
-- Name: post_category_count_apply_tag(integer, integer, integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_category_count_apply_tag(p_tag integer, p_category integer, p_delta integer) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF (SELECT count(*) FROM (SELECT 1 FROM public.post_tag WHERE tag_id = p_tag LIMIT 5001) s)
       > 5000 THEN
        UPDATE public.post_category_count_pass SET started_at = now(), next_post_id = 0, completed_at = NULL WHERE id = 1;
        RETURN;
    END IF;
    IF p_delta > 0 THEN
        INSERT INTO public.post_category_count AS p (post_id, category_id, n)
        SELECT pt.post_id, p_category, 1 FROM public.post_tag pt WHERE pt.tag_id = p_tag ORDER BY pt.post_id
        ON CONFLICT (post_id, category_id) DO UPDATE SET n = p.n + 1;
    ELSE
        PERFORM 1 FROM public.post_category_count p WHERE p.category_id = p_category
          AND p.post_id IN (SELECT post_id FROM public.post_tag WHERE tag_id = p_tag) ORDER BY p.post_id FOR UPDATE;
        DELETE FROM public.post_category_count p WHERE p.category_id = p_category AND p.n <= 1
          AND p.post_id IN (SELECT post_id FROM public.post_tag WHERE tag_id = p_tag);
        UPDATE public.post_category_count p SET n = p.n - 1 WHERE p.category_id = p_category
          AND p.post_id IN (SELECT post_id FROM public.post_tag WHERE tag_id = p_tag);
    END IF;
END $$;


ALTER FUNCTION public.post_category_count_apply_tag(p_tag integer, p_category integer, p_delta integer) OWNER TO kura;

--
-- Name: post_censor_review_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_censor_review_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."post_censor_review" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_censor_review_dup_skip() OWNER TO kura;

--
-- Name: post_character_count_del(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_character_count_del() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    CREATE TEMP TABLE IF NOT EXISTS _pcat_d (post_id integer, category_id integer, n integer,
                                             PRIMARY KEY (post_id, category_id)) ON COMMIT DROP;
    TRUNCATE _pcat_d;
    INSERT INTO _pcat_d
    SELECT o.post_id, t.category_id, count(*) FROM old_rows o JOIN public.tag t ON t.id = o.tag_id
    WHERE t.category_id IN (SELECT category_id FROM public.post_category_count_category) GROUP BY o.post_id, t.category_id;
    PERFORM 1 FROM public.post_category_count p JOIN _pcat_d d USING (post_id, category_id)
        ORDER BY p.post_id, p.category_id FOR UPDATE OF p;
    DELETE FROM public.post_category_count p USING _pcat_d d
        WHERE p.post_id = d.post_id AND p.category_id = d.category_id AND p.n <= d.n;
    UPDATE public.post_category_count p SET n = p.n - d.n FROM _pcat_d d
        WHERE p.post_id = d.post_id AND p.category_id = d.category_id;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_character_count_del() OWNER TO kura;

--
-- Name: post_character_count_ins(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_character_count_ins() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    INSERT INTO public.post_category_count AS p (post_id, category_id, n)
    SELECT nr.post_id, t.category_id, count(*) FROM new_rows nr JOIN public.tag t ON t.id = nr.tag_id
    WHERE t.category_id IN (SELECT category_id FROM public.post_category_count_category)
    GROUP BY nr.post_id, t.category_id ORDER BY nr.post_id, t.category_id
    ON CONFLICT (post_id, category_id) DO UPDATE SET n = p.n + EXCLUDED.n;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_character_count_ins() OWNER TO kura;

--
-- Name: post_character_count_tag_category(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_character_count_tag_category() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF OLD.category_id IN (SELECT category_id FROM public.post_category_count_category) THEN
        PERFORM public.post_category_count_apply_tag(NEW.id, OLD.category_id, -1);
    END IF;
    IF NEW.category_id IN (SELECT category_id FROM public.post_category_count_category) THEN
        PERFORM public.post_category_count_apply_tag(NEW.id, NEW.category_id, 1);
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_character_count_tag_category() OWNER TO kura;

--
-- Name: post_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."post" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_dup_skip() OWNER TO kura;

--
-- Name: post_favorite_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_favorite_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."post_favorite" WHERE post_id=NEW.post_id AND user_id=NEW.user_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_favorite_dup_skip() OWNER TO kura;

--
-- Name: post_learning_exclusion_after_answer(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_after_answer() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE v_posts integer[];
BEGIN
    IF TG_TABLE_NAME = 'age_answer' THEN
        SELECT array_agg(DISTINCT post_id) INTO v_posts FROM new_rows;
    ELSE
        SELECT array_agg(DISTINCT a.post_id) INTO v_posts FROM new_rows r JOIN public.age_answer a ON a.id = r.answer_id;
    END IF;
    IF v_posts IS NOT NULL THEN
        PERFORM public.post_learning_exclusion_refresh(ARRAY(
            SELECT p.id FROM public.post p0 JOIN public.post p
              ON p.id = coalesce(CASE WHEN p0.status = 'exact_dup' THEN p0.duplicate_of END, p0.id)
              OR (p.status = 'exact_dup' AND p.duplicate_of = coalesce(CASE WHEN p0.status = 'exact_dup' THEN p0.duplicate_of END, p0.id))
            WHERE p0.id = ANY(v_posts)));
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_learning_exclusion_after_answer() OWNER TO kura;

--
-- Name: post_learning_exclusion_on_exclude_pool(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_on_exclude_pool() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE p integer := COALESCE(NEW.pool_id, OLD.pool_id);
BEGIN
 PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT post_id FROM public.pool_post WHERE pool_id = p));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_learning_exclusion_on_exclude_pool() OWNER TO kura;

--
-- Name: post_learning_exclusion_on_pool_post(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_on_pool_post() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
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


ALTER FUNCTION public.post_learning_exclusion_on_pool_post() OWNER TO kura;

--
-- Name: post_learning_exclusion_on_post_tag(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_on_post_tag() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 IF TG_OP = 'INSERT' THEN
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_new c
    JOIN public.tag_policy tp ON tp.tag_id = c.tag_id WHERE tp.exclude_from_learning));
  PERFORM public.tagger_gt_judge_posts(ARRAY(SELECT DISTINCT c.post_id FROM changed_new c
    JOIN public.count_label_exempt_tag x ON x.tag_id = c.tag_id), true);
  -- #294: the implied children of the new rows (see tag_implication_expand)
  PERFORM public.tag_implication_expand(ARRAY(SELECT c.post_id FROM changed_new c ORDER BY c.post_id, c.tag_id),
                                        ARRAY(SELECT c.tag_id FROM changed_new c ORDER BY c.post_id, c.tag_id),
                                        ARRAY(SELECT c.origin FROM changed_new c ORDER BY c.post_id, c.tag_id));
 ELSE
  PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT DISTINCT c.post_id FROM changed_old c
    JOIN public.tag_policy tp ON tp.tag_id = c.tag_id WHERE tp.exclude_from_learning));
  PERFORM public.tagger_gt_judge_posts(ARRAY(SELECT DISTINCT c.post_id FROM changed_old c
    JOIN public.count_label_exempt_tag x ON x.tag_id = c.tag_id), true);
 END IF;
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_learning_exclusion_on_post_tag() OWNER TO kura;

--
-- Name: post_learning_exclusion_on_tag_policy(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_on_tag_policy() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE t integer := COALESCE(NEW.tag_id, OLD.tag_id);
BEGIN
 PERFORM public.post_learning_exclusion_refresh(ARRAY(SELECT post_id FROM public.post_tag WHERE tag_id = t));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_learning_exclusion_on_tag_policy() OWNER TO kura;

--
-- Name: post_learning_exclusion_refresh(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_learning_exclusion_refresh(p_ids integer[]) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 -- an excluding tag counts unless it is an age tag and the owner answered not_child (0270, #293)
 DELETE FROM public.post_learning_exclusion e WHERE e.post_id = ANY(p_ids)
  AND NOT EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id = pt.tag_id
                  WHERE pt.post_id = e.post_id AND tp.exclude_from_learning
                    AND (NOT EXISTS (SELECT 1 FROM public.age_tag a WHERE a.tag_id = pt.tag_id)
                         OR (SELECT l.answer FROM public.age_latest_answer(e.post_id) l) IS DISTINCT FROM 'not_child'))
  AND NOT EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.tagger_auto_exclude_pool x ON x.pool_id = pp.pool_id
                  WHERE pp.post_id = e.post_id AND x.excluded);
 INSERT INTO public.post_learning_exclusion(post_id)
  SELECT p.id FROM public.post p WHERE p.id = ANY(p_ids) AND (
   EXISTS (SELECT 1 FROM public.post_tag pt JOIN public.tag_policy tp ON tp.tag_id = pt.tag_id
           WHERE pt.post_id = p.id AND tp.exclude_from_learning
             AND (NOT EXISTS (SELECT 1 FROM public.age_tag a WHERE a.tag_id = pt.tag_id)
                  OR (SELECT l.answer FROM public.age_latest_answer(p.id) l) IS DISTINCT FROM 'not_child'))
   OR EXISTS (SELECT 1 FROM public.pool_post pp JOIN public.tagger_auto_exclude_pool x ON x.pool_id = pp.pool_id
              WHERE pp.post_id = p.id AND x.excluded))
 ON CONFLICT DO NOTHING;
END $$;


ALTER FUNCTION public.post_learning_exclusion_refresh(p_ids integer[]) OWNER TO kura;

--
-- Name: post_listing_on_kura_switch(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_kura_switch() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.post_archive));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_kura_switch() OWNER TO kura;

--
-- Name: post_listing_on_listing_insert(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_listing_insert() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_new));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_listing_insert() OWNER TO kura;

--
-- Name: post_listing_on_pool_hidden(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_pool_hidden() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.pool_post WHERE pool_id=NEW.id));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_pool_hidden() OWNER TO kura;

--
-- Name: post_listing_on_pool_post(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_pool_post() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 IF TG_OP IN ('INSERT','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT post_id FROM changed_new));
 END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT DISTINCT post_id FROM changed_old));
 END IF;
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_pool_post() OWNER TO kura;

--
-- Name: post_listing_on_post_archive(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_post_archive() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 IF TG_OP IN ('INSERT','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_new));
 END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
  PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM changed_old));
 END IF;
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_post_archive() OWNER TO kura;

--
-- Name: post_listing_on_post_tag(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_post_tag() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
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


ALTER FUNCTION public.post_listing_on_post_tag() OWNER TO kura;

--
-- Name: post_listing_on_tag_policy(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_on_tag_policy() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE t integer := COALESCE(NEW.tag_id, OLD.tag_id);
BEGIN
 PERFORM public.post_listing_refresh(ARRAY(SELECT post_id FROM public.post_tag WHERE tag_id=t));
 RETURN NULL;
END $$;


ALTER FUNCTION public.post_listing_on_tag_policy() OWNER TO kura;

--
-- Name: post_listing_refresh(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_listing_refresh(p_ids integer[]) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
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


ALTER FUNCTION public.post_listing_refresh(p_ids integer[]) OWNER TO kura;

--
-- Name: post_rendition_follow_legacy(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_rendition_follow_legacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF current_setting('kura.rendition_cutover', true) = 'on' THEN RETURN NEW; END IF;
  IF NEW.data IS DISTINCT FROM OLD.data THEN
    DELETE FROM public.post_rendition WHERE post_id = NEW.id AND kind = 'view';
  END IF;
  IF NEW.thumbnail IS DISTINCT FROM OLD.thumbnail THEN
    DELETE FROM public.post_rendition WHERE post_id = NEW.id AND kind = 'thumb';
  END IF;
  RETURN NEW;
END $$;


ALTER FUNCTION public.post_rendition_follow_legacy() OWNER TO kura;

--
-- Name: post_source_declaration_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_source_declaration_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$ BEGIN
            RAISE EXCEPTION 'post_source_declaration is append-only: add a row for a new reading';
        END $$;


ALTER FUNCTION public.post_source_declaration_append_only() OWNER TO kura;

--
-- Name: post_status_sync_pool_cover(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_status_sync_pool_cover() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE r RECORD; v INT;
BEGIN
    FOR r IN SELECT pool_id FROM pool_post WHERE post_id = NEW.id LOOP
        v := pool_best_cover(r.pool_id);
        UPDATE pool SET cover_post_id = v, last_edit_time = NOW()
        WHERE id = r.pool_id AND cover_post_id IS DISTINCT FROM v;
    END LOOP;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_status_sync_pool_cover() OWNER TO kura;

--
-- Name: post_status_transition_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_status_transition_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF OLD.status IN ('exact_dup','near_dup','corrupt','lost')
               AND NEW.status = 'pending' THEN
                RAISE EXCEPTION
                    'post % status % is terminal; cannot revert to pending (INV-2)',
                    OLD.id, OLD.status;
            END IF;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.post_status_transition_guard() OWNER TO kura;

--
-- Name: post_tag_audit_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_audit_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'post_tag_audit is append-only (no UPDATE/DELETE)';
        END;
        $$;


ALTER FUNCTION public.post_tag_audit_append_only() OWNER TO kura;

--
-- Name: post_tag_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."post_tag" WHERE post_id=NEW.post_id AND tag_id=NEW.tag_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_tag_dup_skip() OWNER TO kura;

--
-- Name: post_tag_lock_tags_del(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_lock_tags_del() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM 1 FROM public.tag t WHERE t.id IN (SELECT DISTINCT tag_id FROM old_rows) ORDER BY t.id FOR NO KEY UPDATE;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_tag_lock_tags_del() OWNER TO kura;

--
-- Name: post_tag_lock_tags_ins(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_lock_tags_ins() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM 1 FROM public.tag t WHERE t.id IN (SELECT DISTINCT tag_id FROM new_rows) ORDER BY t.id FOR NO KEY UPDATE;
    RETURN NULL;
END $$;


ALTER FUNCTION public.post_tag_lock_tags_ins() OWNER TO kura;

--
-- Name: post_tag_origin_fill(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_origin_fill() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.origin IS NULL OR NEW.origin = 'unknown' THEN
        IF current_setting('kura.tag_actor', true) = 'human' THEN
            NEW.origin := 'human';
        ELSIF coalesce(current_setting('kura.tag_origin', true), '') <> '' THEN
            NEW.origin := current_setting('kura.tag_origin', true);
        ELSE
            NEW.origin := 'unknown';
        END IF;
        IF NEW.origin_ref IS NULL THEN
            NEW.origin_ref := nullif(current_setting('kura.tag_origin_ref', true), '');
        END IF;
        IF NEW.origin_unit IS NULL THEN
            NEW.origin_unit := nullif(current_setting('kura.tag_origin_unit', true), '');
        END IF;
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.post_tag_origin_fill() OWNER TO kura;

--
-- Name: post_tag_pin_guard_del(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_pin_guard_del() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF current_setting('kura.tag_actor', true) IS DISTINCT FROM 'human'
               -- parent post already deleted => this is the ON DELETE CASCADE
               -- from DELETE /post/{id}; never block it (see 0054/0057 docstrings)
               AND EXISTS (SELECT 1 FROM post WHERE id = OLD.post_id)
               AND EXISTS (SELECT 1 FROM post_tag_pin
                           WHERE post_id = OLD.post_id
                             AND tag_id = OLD.tag_id
                             AND state = 'present') THEN
                RETURN NULL;  -- INV-M: machine may not remove a human-added tag
            END IF;
            IF current_setting('kura.tag_actor', true) IS DISTINCT FROM 'human'
               AND EXISTS (SELECT 1 FROM public.tag_policy_current WHERE tag_id = OLD.tag_id)
               AND EXISTS (SELECT 1 FROM post WHERE id = OLD.post_id)
               AND EXISTS (SELECT 1 FROM public.tag WHERE id = OLD.tag_id) THEN
                RETURN NULL;  -- #294: the machine does not retract a tag on hold
            END IF;
            RETURN OLD;
        END;
        $$;


ALTER FUNCTION public.post_tag_pin_guard_del() OWNER TO kura;

--
-- Name: post_tag_pin_guard_ins(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_tag_pin_guard_ins() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF current_setting('kura.tag_actor', true) IS DISTINCT FROM 'human'
               AND EXISTS (SELECT 1 FROM post_tag_pin
                           WHERE post_id = NEW.post_id
                             AND tag_id = NEW.tag_id
                             AND state = 'absent') THEN
                RETURN NULL;  -- INV-M: machine may not re-add a human-removed tag
            END IF;
            IF NEW.origin = 'tagger'
               AND EXISTS (SELECT 1 FROM public.tag_policy_current WHERE tag_id = NEW.tag_id) THEN
                RETURN NULL;  -- #294: the tagger does not write a tag on hold (tag_policy_event)
            END IF;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.post_tag_pin_guard_ins() OWNER TO kura;

--
-- Name: post_tagging_work_priority_guard(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.post_tagging_work_priority_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN
    IF current_setting('kura.tagging_priority_refresh', true) IS DISTINCT FROM 'on' THEN
        IF TG_OP = 'INSERT' AND NEW.priority <> 0 THEN
            RAISE EXCEPTION 'post_tagging_work.priority is derived from tagging_priority: only tagger_governed_refresh_tagging_priority writes it';
        ELSIF TG_OP = 'UPDATE' AND NEW.priority IS DISTINCT FROM OLD.priority THEN
            RAISE EXCEPTION 'post_tagging_work.priority is derived from tagging_priority: only tagger_governed_refresh_tagging_priority writes it';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_tagging_work_priority_guard() OWNER TO kura_reconciler;

--
-- Name: post_variant_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_variant_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."post_variant" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.post_variant_dup_skip() OWNER TO kura;

--
-- Name: post_video_view_follow_original(); Type: FUNCTION; Schema: public; Owner: postgres
--

CREATE FUNCTION public.post_video_view_follow_original() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF OLD.sha256 IS NOT NULL AND OLD."mime-type" LIKE 'video/%'
     AND (NEW.sha256 IS DISTINCT FROM OLD.sha256
          OR NEW."mime-type" IS DISTINCT FROM OLD."mime-type") THEN
    DELETE FROM public.post_rendition r USING public.rendition_object o
      WHERE r.post_id = NEW.id AND r.kind = 'view' AND r.sha256 = o.sha256
        AND o.mime LIKE 'video/%';
  END IF;
  RETURN NEW;
END $$;


ALTER FUNCTION public.post_video_view_follow_original() OWNER TO kura;

--
-- Name: post_work_mark(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_work_mark(ids integer[]) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
        INSERT INTO public.post_work_dirty (post_id)
        SELECT DISTINCT i FROM unnest(ids) AS i WHERE i IS NOT NULL
        ON CONFLICT (post_id) DO NOTHING $$;


ALTER FUNCTION public.post_work_mark(ids integer[]) OWNER TO kura;

--
-- Name: post_work_mark_rows(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.post_work_mark_rows() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_TABLE_NAME = 'censor_pair' THEN
            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT x FROM changed_new n,
                    LATERAL unnest(ARRAY[n.censored_post_id, n.uncensored_post_id]) x));
            END IF;
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT x FROM changed_old o,
                    LATERAL unnest(ARRAY[o.censored_post_id, o.uncensored_post_id]) x));
            END IF;
        ELSIF TG_TABLE_NAME = 'pool_url' THEN   -- a pool's primary URL decides whether it is a collection
            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT pp.post_id FROM public.pool_post pp
                    WHERE pp.pool_id IN (SELECT pool_id FROM changed_new)));
            END IF;
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT pp.post_id FROM public.pool_post pp
                    WHERE pp.pool_id IN (SELECT pool_id FROM changed_old)));
            END IF;
        ELSE                                     -- pool_post, post_generation: the rows' own posts
            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT post_id FROM changed_new));
            END IF;
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                PERFORM public.post_work_mark(ARRAY(SELECT post_id FROM changed_old));
            END IF;
        END IF;
        RETURN NULL;
    END $$;


ALTER FUNCTION public.post_work_mark_rows() OWNER TO kura;

--
-- Name: ruling_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.ruling_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE t public.ruling_topic; k text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ruling is append-only: revoke a ruling (revoked_at, revoked_by), never delete it' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.id, NEW.topic, NEW.subject_kind, NEW.subject_ref, NEW.rule, NEW.text, NEW.decided_by, NEW.via, NEW.source_ref,
            NEW.recorded_by_user_id, NEW.decided_at, NEW.valid_until, NEW.supersedes)
           IS DISTINCT FROM (OLD.id, OLD.topic, OLD.subject_kind, OLD.subject_ref, OLD.rule, OLD.text, OLD.decided_by, OLD.via,
            OLD.source_ref, OLD.recorded_by_user_id, OLD.decided_at, OLD.valid_until, OLD.supersedes) THEN
            RAISE EXCEPTION 'ruling is append-only: only revoked_at and revoked_by may change (write a new ruling that supersedes it)'
                USING ERRCODE = '42501';
        END IF;
        IF OLD.revoked_at IS NOT NULL THEN
            RAISE EXCEPTION 'ruling % is already revoked', OLD.id USING ERRCODE = '55000';
        END IF;
        -- who revokes: an owner_only topic's ruling the owner only; any other the owner or whoever decided it
        IF NEW.revoked_by IS NOT NULL AND NEW.revoked_by <> 'owner' AND (
               (SELECT owner_only FROM public.ruling_topic WHERE topic = OLD.topic) OR NEW.revoked_by <> OLD.decided_by) THEN
            RAISE EXCEPTION 'ruling % is revoked by the owner or by whoever decided it (%), not %', OLD.id, OLD.decided_by,
                NEW.revoked_by USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'a new ruling is not revoked' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO t FROM public.ruling_topic WHERE topic = NEW.topic;
    IF t.owner_only AND NEW.decided_by <> 'owner' THEN
        RAISE EXCEPTION 'topic % is decided by the owner only (decided_by owner, via owner_screen or lead_transcribed)', NEW.topic
            USING ERRCODE = '42501';
    END IF;
    FOR k IN SELECT jsonb_array_elements_text(coalesce(t.schema->'required', '[]'::jsonb)) LOOP
        IF NOT NEW.rule ? k THEN
            RAISE EXCEPTION 'topic % needs rule.% (ruling_topic.schema)', NEW.topic, k USING ERRCODE = '22023';
        END IF;
    END LOOP;
    IF NEW.supersedes IS NOT NULL AND NOT EXISTS (SELECT 1 FROM public.ruling o WHERE o.id = NEW.supersedes AND o.topic = NEW.topic) THEN
        RAISE EXCEPTION 'ruling % does not exist or is of another topic', NEW.supersedes USING ERRCODE = '22023';
    END IF;
    RETURN NEW;
END $$;


ALTER FUNCTION public.ruling_guard() OWNER TO kura;

--
-- Name: set_updated_at(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.set_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.set_updated_at() OWNER TO kura;

--
-- Name: similar_cluster_mark(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.similar_cluster_mark() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.perceptual_hash IS NOT NULL THEN
            INSERT INTO public.similar_cluster_dirty (perceptual_hash) VALUES (OLD.perceptual_hash) ON CONFLICT DO NOTHING;
        END IF;
        IF TG_OP IN ('UPDATE', 'INSERT') AND NEW.perceptual_hash IS NOT NULL THEN
            INSERT INTO public.similar_cluster_dirty (perceptual_hash) VALUES (NEW.perceptual_hash) ON CONFLICT DO NOTHING;
        END IF;
        RETURN NULL;
    END $$;


ALTER FUNCTION public.similar_cluster_mark() OWNER TO kura;

--
-- Name: sync_pool_cover_post(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.sync_pool_cover_post() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_OP = 'INSERT' THEN
            UPDATE pool p
            SET cover_post_id = NEW.post_id
            WHERE p.id = NEW.pool_id
              AND (
                  p.cover_post_id IS NULL
                  OR NEW.ord < (
                      SELECT pp2.ord FROM pool_post pp2
                      WHERE pp2.pool_id = NEW.pool_id
                        AND pp2.post_id = p.cover_post_id
                  )
              );
            RETURN NEW;
        ELSIF TG_OP = 'DELETE' THEN
            UPDATE pool p
            SET cover_post_id = (
                SELECT pp3.post_id FROM pool_post pp3
                WHERE pp3.pool_id = OLD.pool_id
                ORDER BY pp3.ord ASC
                LIMIT 1
            )
            WHERE p.id = OLD.pool_id
              AND p.cover_post_id = OLD.post_id;
            RETURN OLD;
        END IF;
        RETURN NULL;
    END;
    $$;


ALTER FUNCTION public.sync_pool_cover_post() OWNER TO kura;

--
-- Name: sync_pool_last_edit_time(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.sync_pool_last_edit_time() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            UPDATE pool
               SET last_edit_time = (now() AT TIME ZONE 'utc')
             WHERE id = COALESCE(NEW.pool_id, OLD.pool_id);
            RETURN NULL;
        END $$;


ALTER FUNCTION public.sync_pool_last_edit_time() OWNER TO kura;

--
-- Name: sync_pool_url_observed_count(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.sync_pool_url_observed_count() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_OP = 'INSERT' THEN
            UPDATE pool_url
              SET observed_count = COALESCE(observed_count, 0) + 1,
                  expected_count = GREATEST(
                      COALESCE(expected_count, 0),
                      COALESCE(observed_count, 0) + 1
                  )
              WHERE pool_id = NEW.pool_id AND is_primary = true;
            RETURN NEW;
        ELSIF TG_OP = 'DELETE' THEN
            UPDATE pool_url
              SET observed_count = GREATEST(COALESCE(observed_count, 0) - 1, 0)
              WHERE pool_id = OLD.pool_id AND is_primary = true;
            RETURN OLD;
        ELSIF TG_OP = 'UPDATE' AND OLD.pool_id IS DISTINCT FROM NEW.pool_id THEN
            UPDATE pool_url
              SET observed_count = GREATEST(COALESCE(observed_count, 0) - 1, 0)
              WHERE pool_id = OLD.pool_id AND is_primary = true;
            UPDATE pool_url
              SET observed_count = COALESCE(observed_count, 0) + 1,
                  expected_count = GREATEST(
                      COALESCE(expected_count, 0),
                      COALESCE(observed_count, 0) + 1
                  )
              WHERE pool_id = NEW.pool_id AND is_primary = true;
            RETURN NEW;
        END IF;
        RETURN NULL;
    END;
    $$;


ALTER FUNCTION public.sync_pool_url_observed_count() OWNER TO kura;

--
-- Name: sync_post_listing(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.sync_post_listing() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 IF TG_RELID<>'public.post'::regclass THEN
  RAISE EXCEPTION 'Listing projection accepts only canonical post writes';
 END IF;
 IF TG_OP='INSERT' THEN PERFORM public.post_work_mark(ARRAY[NEW.id]); END IF;   -- #284
 IF NEW.status='ok' THEN
  INSERT INTO public.post_listing(post_id,safety,file_size) VALUES(NEW.id,NEW.safety,NEW.file_size)
  ON CONFLICT(post_id) DO UPDATE SET safety=EXCLUDED.safety,file_size=EXCLUDED.file_size
  WHERE (post_listing.safety,post_listing.file_size) IS DISTINCT FROM (EXCLUDED.safety,EXCLUDED.file_size);
 ELSE
  DELETE FROM public.post_listing WHERE post_id=NEW.id;
 END IF;
 RETURN NEW;
END $$;


ALTER FUNCTION public.sync_post_listing() OWNER TO kura;

--
-- Name: sync_post_primary_pool(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.sync_post_primary_pool() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE
            nxt INT;
        BEGIN
            IF NEW.primary_pool_id IS NULL THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE' AND OLD.primary_pool_id IS NOT DISTINCT FROM NEW.primary_pool_id THEN
                RETURN NEW;
            END IF;
            SELECT COALESCE(MAX(ord), -1) + 1 INTO nxt
              FROM pool_post WHERE pool_id = NEW.primary_pool_id;
            INSERT INTO pool_post (pool_id, post_id, ord)
            VALUES (NEW.primary_pool_id, NEW.id, nxt)
            ON CONFLICT (pool_id, post_id) DO NOTHING;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.sync_post_primary_pool() OWNER TO kura;

--
-- Name: tag_category_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_category_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tag_category" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tag_category_dup_skip() OWNER TO kura;

--
-- Name: tag_description_event_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_description_event_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'tag_description_event is append-only' USING ERRCODE = '42501';
END $$;


ALTER FUNCTION public.tag_description_event_append_only() OWNER TO kura;

--
-- Name: tag_description_write(integer, text, text, text, text, text, text, jsonb, integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_description_write(p_tag_id integer, p_description text, p_writer text, p_verification text, p_source_url text DEFAULT NULL::text, p_source_revision text DEFAULT NULL::text, p_source_sha256 text DEFAULT NULL::text, p_checks jsonb DEFAULT NULL::jsonb, p_actor_user_id integer DEFAULT NULL::integer) RETURNS bigint
    LANGUAGE plpgsql
    AS $$
DECLARE eid bigint;
BEGIN
    INSERT INTO public.tag_description_event (tag_id, kind, description, source_url, source_revision, source_sha256,
                                              writer, verification, checks, actor_user_id)
    VALUES (p_tag_id, 'written', p_description, p_source_url, p_source_revision, p_source_sha256, p_writer,
            p_verification, p_checks, p_actor_user_id)
    RETURNING id INTO eid;
    UPDATE public.tag SET description = NULLIF(p_description, ''), version = version + 1, last_edit_time = now()
     WHERE id = p_tag_id;
    RETURN eid;
END $$;


ALTER FUNCTION public.tag_description_write(p_tag_id integer, p_description text, p_writer text, p_verification text, p_source_url text, p_source_revision text, p_source_sha256 text, p_checks jsonb, p_actor_user_id integer) OWNER TO kura;

--
-- Name: tag_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tag" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tag_dup_skip() OWNER TO kura;

--
-- Name: tag_group_event_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_group_event_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'tag_group_event is append-only' USING ERRCODE = '42501';
END $$;


ALTER FUNCTION public.tag_group_event_append_only() OWNER TO kura;

--
-- Name: tag_group_member_log(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_group_member_log() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE why text; who text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO public.tag_group_event (group_name, tag_id, op, by_name, via, why, recorded_by_user_id)
        VALUES (NEW.group_name, NEW.tag_id, 'add', NEW.added_by, NEW.via, NEW.why, NEW.recorded_by_user_id);
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'a tag_group_member row is not edited: remove it and add it again' USING ERRCODE = '42501';
    END IF;
    why := nullif(current_setting('kura.tag_group_why', true), '');
    who := coalesce(nullif(current_setting('kura.tag_group_by', true), ''), current_user);
    INSERT INTO public.tag_group_event (group_name, tag_id, op, by_name, via, why, recorded_by_user_id)
    VALUES (OLD.group_name, OLD.tag_id, 'remove', who,
            coalesce(nullif(current_setting('kura.tag_group_via', true), ''), 'agent'),
            coalesce(why, 'the tag was deleted (cascade)'),
            nullif(current_setting('kura.tag_group_user', true), '')::integer);
    RETURN OLD;
END $$;


ALTER FUNCTION public.tag_group_member_log() OWNER TO kura;

--
-- Name: tag_implication_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_implication_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tag_implication" WHERE parent_id=NEW.parent_id AND child_id=NEW.child_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tag_implication_dup_skip() OWNER TO kura;

--
-- Name: tag_implication_expand(integer[], integer[], text[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_implication_expand(p_posts integer[], p_tags integer[], p_origins text[]) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- the implied children of these rows: the parent's origin, not its lock; nothing new, nothing done (no recursion
    -- on an empty statement). The children's insert runs the same trigger, so the closure is transitive.
    IF EXISTS (SELECT 1 FROM unnest(p_posts, p_tags) AS c(post_id, tag_id)
               JOIN public.tag_implication ti ON ti.parent_id = c.tag_id
               WHERE NOT EXISTS (SELECT 1 FROM public.post_tag e WHERE e.post_id = c.post_id AND e.tag_id = ti.child_id)) THEN
        INSERT INTO public.post_tag (post_id, tag_id, origin, origin_ref)
        SELECT DISTINCT ON (c.post_id, ti.child_id) c.post_id, ti.child_id, c.origin, 'implies:' || c.tag_id
        FROM unnest(p_posts, p_tags, p_origins) AS c(post_id, tag_id, origin)
        JOIN public.tag_implication ti ON ti.parent_id = c.tag_id
        WHERE NOT EXISTS (SELECT 1 FROM public.post_tag e WHERE e.post_id = c.post_id AND e.tag_id = ti.child_id)
        ORDER BY c.post_id, ti.child_id, c.tag_id
        ON CONFLICT (post_id, tag_id) DO NOTHING;
    END IF;
END $$;


ALTER FUNCTION public.tag_implication_expand(p_posts integer[], p_tags integer[], p_origins text[]) OWNER TO kura;

--
-- Name: tag_merge_identity_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_merge_identity_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
    BEGIN RAISE EXCEPTION 'tag_merge_identity_immutable'; END $$;


ALTER FUNCTION public.tag_merge_identity_immutable() OWNER TO kura;

--
-- Name: tag_name_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_name_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tag_name" WHERE tag_name_id=NEW.tag_name_id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tag_name_dup_skip() OWNER TO kura;

--
-- Name: tag_pin_count_apply(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_pin_count_apply() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        -- a moved pin brought its mark by cascade; a pin without one is read from the audit
        INSERT INTO public.post_tag_pin_machine (post_id, tag_id)
        SELECT r.post_id, r.tag_id FROM new_rows r WHERE EXISTS (SELECT 1 FROM public.post_tag_audit a WHERE a.post_id = r.post_id AND a.actor_type <> 'human'
                AND a.added_tags && ARRAY(SELECT tn.name::text FROM public.tag_name tn WHERE tn.tag_id = r.tag_id))
        ORDER BY r.post_id, r.tag_id ON CONFLICT DO NOTHING;
    END IF;
    IF TG_OP = 'INSERT' THEN
        PERFORM public.tag_pin_count_recount(ARRAY(SELECT DISTINCT tag_id FROM new_rows));
    ELSIF TG_OP = 'UPDATE' THEN
        PERFORM public.tag_pin_count_recount(ARRAY(SELECT tag_id FROM new_rows UNION SELECT tag_id FROM old_rows));
    ELSE
        PERFORM public.tag_pin_count_recount(ARRAY(SELECT DISTINCT tag_id FROM old_rows));
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tag_pin_count_apply() OWNER TO kura;

--
-- Name: tag_pin_count_recount(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_pin_count_recount(p_tags integer[]) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
    INSERT INTO public.tag_pin_count (tag_id) SELECT DISTINCT t FROM unnest(p_tags) t WHERE t IS NOT NULL ORDER BY t
        ON CONFLICT (tag_id) DO NOTHING;
    PERFORM 1 FROM public.tag_pin_count WHERE tag_id = ANY(p_tags) ORDER BY tag_id FOR UPDATE;
    -- a new statement: its snapshot is taken after the locks, so it sees every write committed before them
    UPDATE public.tag_pin_count c SET present = f.present, absent = f.absent,
           machine_present = f.machine_present, machine_absent = f.machine_absent
    FROM (SELECT t.tag_id, count(p.post_id) FILTER (WHERE p.state = 'present')::int AS present,
                 count(p.post_id) FILTER (WHERE p.state = 'absent')::int AS absent,
                 count(m.post_id) FILTER (WHERE p.state = 'present')::int AS machine_present,
                 count(m.post_id) FILTER (WHERE p.state = 'absent')::int AS machine_absent
          FROM (SELECT DISTINCT t AS tag_id FROM unnest(p_tags) t) t
          LEFT JOIN public.post_tag_pin p ON p.tag_id = t.tag_id
          LEFT JOIN public.post_tag_pin_machine m ON m.post_id = p.post_id AND m.tag_id = p.tag_id
          GROUP BY t.tag_id) f
    WHERE c.tag_id = f.tag_id AND (c.present, c.absent, c.machine_present, c.machine_absent)
          IS DISTINCT FROM (f.present, f.absent, f.machine_present, f.machine_absent);
END $$;


ALTER FUNCTION public.tag_pin_count_recount(p_tags integer[]) OWNER TO kura;

--
-- Name: tag_policy_apply(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_policy_apply() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
    e record;
BEGIN
    FOR e IN SELECT * FROM new_rows ORDER BY id LOOP
        IF e.kind = 'machine_hold' THEN
            INSERT INTO public.tag_policy_current (tag_id, hold_reason, hold_since, event_id)
            VALUES (e.tag_id, e.value->>'reason', e.at, e.id)
            ON CONFLICT (tag_id) DO UPDATE SET hold_reason = EXCLUDED.hold_reason, hold_since = EXCLUDED.hold_since,
                event_id = EXCLUDED.event_id;
        ELSIF e.kind = 'machine_hold_release' THEN
            DELETE FROM public.tag_policy_current WHERE tag_id = e.tag_id;
        ELSIF e.kind = 'implies' THEN
            INSERT INTO public.tag_implication (parent_id, child_id) VALUES (e.tag_id, (e.value->>'child_tag_id')::int)
            ON CONFLICT DO NOTHING;
        ELSE
            DELETE FROM public.tag_implication WHERE parent_id = e.tag_id AND child_id = (e.value->>'child_tag_id')::int;
        END IF;
    END LOOP;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tag_policy_apply() OWNER TO kura;

--
-- Name: tag_policy_on_tag_name(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_policy_on_tag_name() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
 INSERT INTO public.tag_policy(tag_id, exclude_from_learning, note)
  SELECT NEW.tag_id, true, r.note FROM public.tag_policy_name_rule r WHERE r.name = NEW.name AND r.exclude_from_learning
 ON CONFLICT (tag_id) DO UPDATE SET exclude_from_learning = true;
 RETURN NULL;
END $$;


ALTER FUNCTION public.tag_policy_on_tag_name() OWNER TO kura;

--
-- Name: tag_post_count_del_stmt(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_post_count_del_stmt() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    UPDATE tag SET post_count = GREATEST(post_count - sub.delta, 0)
    FROM (SELECT tag_id, COUNT(*) AS delta FROM old_rows GROUP BY tag_id) sub
    WHERE tag.id = sub.tag_id;
    RETURN NULL;
END;
$$;


ALTER FUNCTION public.tag_post_count_del_stmt() OWNER TO kura;

--
-- Name: tag_post_count_ins_stmt(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tag_post_count_ins_stmt() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    UPDATE tag SET post_count = post_count + sub.delta
    FROM (SELECT tag_id, COUNT(*) AS delta FROM new_rows GROUP BY tag_id) sub
    WHERE tag.id = sub.tag_id;
    RETURN NULL;
END;
$$;


ALTER FUNCTION public.tag_post_count_ins_stmt() OWNER TO kura;

--
-- Name: tagger_acquire_lease(text, integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_acquire_lease(p_scope text, p_lease_seconds integer DEFAULT 60) RETURNS TABLE(fencing_token bigint, expires_at timestamp with time zone)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_token bigint;
            v_expires timestamptz;
            v_allowed boolean;
        BEGIN
            SELECT EXISTS(
                SELECT 1 FROM public.tagger_allowed_executor
                WHERE db_role = session_user AND (
                    scope = p_scope
                    OR (scope = 'lifecycle:*' AND p_scope LIKE 'lifecycle:%')
                )
            ) INTO v_allowed;
            IF NOT v_allowed THEN
                RAISE EXCEPTION 'tagger_acquire_lease: session_user % is not an allowed executor for scope %',
                    session_user, p_scope;
            END IF;

            v_token := nextval('public.tagger_fencing_seq');
            v_expires := now() + make_interval(secs => p_lease_seconds);

            INSERT INTO public.tagger_lifecycle_lock (scope, holder_agent_id, acquired_at, expires_at, fencing_token)
            VALUES (p_scope, session_user, now(), v_expires, v_token)
            ON CONFLICT (scope) DO UPDATE
                SET holder_agent_id = EXCLUDED.holder_agent_id,
                    acquired_at = EXCLUDED.acquired_at,
                    expires_at = EXCLUDED.expires_at,
                    fencing_token = EXCLUDED.fencing_token
                WHERE tagger_lifecycle_lock.expires_at < now();

            IF NOT FOUND THEN
                RAISE EXCEPTION 'tagger_acquire_lease: scope % is held by another agent and has not expired', p_scope;
            END IF;

            RETURN QUERY SELECT v_token, v_expires;
        END;
        $$;


ALTER FUNCTION public.tagger_acquire_lease(p_scope text, p_lease_seconds integer) OWNER TO kura_reconciler;

--
-- Name: tagger_activate_review_registry(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_activate_review_registry() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE n integer; sha text;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('tagger_review_set_registry',0));
 SELECT count(*),encode(sha256(convert_to(string_agg(queue_sha256,E'
' ORDER BY queue_sha256),'UTF8')),'hex')
 INTO n,sha FROM public.tagger_review_set;
 IF n=0 THEN RAISE EXCEPTION 'review_registry_empty'; END IF;
 INSERT INTO public.tagger_review_registry_activation(singleton,inventory_sha256,initial_sets)
 VALUES(true,sha,n) ON CONFLICT DO NOTHING;
END $$;


ALTER FUNCTION public.tagger_activate_review_registry() OWNER TO kura_reconciler;

--
-- Name: tagger_auto_exclude_pool_default_reason(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_auto_exclude_pool_default_reason() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF NEW.excluded AND NEW.reason IS NULL THEN
            NEW.reason := 'not_useful';
        END IF;
        NEW.decided_by := coalesce(NEW.decided_by, NEW.updated_by, 'unknown');
        RETURN NEW;
    END $$;


ALTER FUNCTION public.tagger_auto_exclude_pool_default_reason() OWNER TO kura;

--
-- Name: tagger_bind_tag(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_bind_tag() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF NEW.tag_id IS NULL THEN
                IF NEW.tag IS NULL THEN
                    RAISE EXCEPTION
                        'tagger_bind_tag: tag も tag_id も無い行は書けない';
                END IF;
                NEW.tag_id := public.tagger_tag_id_of(NEW.tag);
                IF NEW.tag_id IS NULL THEN
                    RAISE EXCEPTION
                        'tagger_bind_tag: kura に存在しないタグ % は書けない'
                        ' (タガーの行は必ず kura のタグに紐づく)', NEW.tag;
                END IF;
            END IF;
            NEW.tag := public.tagger_tag_name_of(NEW.tag_id);
            IF NEW.tag IS NULL THEN
                RAISE EXCEPTION 'tagger_bind_tag: tag_id % に名前が無い', NEW.tag_id;
            END IF;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.tagger_bind_tag() OWNER TO kura;

--
-- Name: tagger_candidate_event_on_status(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_candidate_event_on_status() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_kind text;
    v_detail text := nullif(current_setting('kura.candidate_event_detail', true), '');
BEGIN
    IF TG_OP = 'INSERT' THEN
        v_kind := 'added';
    ELSIF NEW.status IS NOT DISTINCT FROM OLD.status THEN
        RETURN NULL;
    ELSIF NEW.status = 'promoted' THEN
        v_kind := 'promoted';
    ELSIF NEW.status = 'held' THEN
        v_kind := 'held';
    ELSIF NEW.status = 'dismissed' THEN
        v_kind := 'dismissed';
    ELSIF OLD.status = 'held' THEN
        v_kind := 'released';
    ELSE
        v_kind := 'reopened';
    END IF;
    INSERT INTO public.tagger_candidate_event (tag, tag_id, kind, hold_reason_class, detail, candidate_id, to_status)
    VALUES (NEW.tag, NEW.tag_id, v_kind, CASE WHEN NEW.status = 'held' THEN NEW.hold_reason_class END,
            coalesce(v_detail, 'candidate ' || NEW.id || ': ' || coalesce(OLD.status, '-') || ' -> ' || NEW.status),
            NEW.id, NEW.status);
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_candidate_event_on_status() OWNER TO kura;

--
-- Name: tagger_candidate_state_changed(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_candidate_state_changed() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    INSERT INTO public.tagger_candidate_state_event (tag, disposition, reason, detail)
    VALUES (NEW.tag, NEW.disposition, NEW.reason, NEW.detail);
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_candidate_state_changed() OWNER TO kura;

--
-- Name: tagger_check_fencing(text, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_check_fencing(p_scope text, p_fencing_token bigint) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_row public.tagger_lifecycle_lock%ROWTYPE;
        BEGIN
            SELECT * INTO v_row FROM public.tagger_lifecycle_lock
                WHERE scope = p_scope FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tagger_check_fencing: no lease held for scope %', p_scope;
            END IF;
            IF v_row.holder_agent_id <> session_user
               OR v_row.fencing_token <> p_fencing_token
               OR v_row.expires_at <= now() THEN
                RAISE EXCEPTION 'tagger_check_fencing: fencing check failed for scope % (holder/token/expiry mismatch)', p_scope;
            END IF;
        END;
        $$;


ALTER FUNCTION public.tagger_check_fencing(p_scope text, p_fencing_token bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_delete_gt_before_post_delete(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_delete_gt_before_post_delete() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            DELETE FROM public.tagger_gt_label WHERE post_id=OLD.id;
            RETURN OLD;
        END
        $$;


ALTER FUNCTION public.tagger_delete_gt_before_post_delete() OWNER TO kura_reconciler;

--
-- Name: tagger_execution_receipt_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_execution_receipt_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN RAISE EXCEPTION 'execution_receipt_immutable'; END $$;


ALTER FUNCTION public.tagger_execution_receipt_immutable() OWNER TO kura;

--
-- Name: tagger_found_error_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_found_error_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'tagger_found_error is append-only' USING ERRCODE = '42501';
END $$;


ALTER FUNCTION public.tagger_found_error_append_only() OWNER TO kura;

--
-- Name: tagger_governed_add_head_candidate(text, integer, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_add_head_candidate(p_tag text, p_source_pool_id integer, p_reason text, p_added_by text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
                RAISE EXCEPTION 'tagger_governed_add_head_candidate: session_user % is not an allowed executor for scope tagging-pipeline',
                    session_user;
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.tagger_head_candidate
                WHERE tag = p_tag AND source_pool_id IS NOT DISTINCT FROM p_source_pool_id
            ) THEN
                RETURN false;
            END IF;
            INSERT INTO public.tagger_head_candidate (tag, source_pool_id, reason, added_by)
            VALUES (p_tag, p_source_pool_id, p_reason, p_added_by);
            RETURN true;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_add_head_candidate(p_tag text, p_source_pool_id integer, p_reason text, p_added_by text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_claim_auto_tag(integer, integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_claim_auto_tag(p_limit integer, p_lease_seconds integer) RETURNS TABLE(id integer, tagging_attempts integer, tagging_locked_until timestamp with time zone, mime_type character varying, post_type character varying)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
                RAISE EXCEPTION 'tagger_governed_claim_auto_tag: session_user % is not an allowed executor for scope tagging-pipeline',
                    session_user;
            END IF;
            -- Stage 3 (docs/notes/tagging-work-table-plan.md): the queue is public.post_tagging_work.
            -- 0234: the declared priority (tagging_priority, derived into w.priority) comes first.
            RETURN QUERY
            WITH picked AS (
                SELECT w.post_id AS pid
                FROM public.post_tagging_work w
                JOIN public.post p ON p.id = w.post_id
                WHERE w.status = 'pending'
                  AND (w.lease_until IS NULL OR w.lease_until < now())
                  AND p."type" IN ('image', 'animation', 'video')
                  AND p.status = 'ok'
                  AND NOT EXISTS (
                      SELECT 1 FROM public.pool_post pp
                      JOIN public.tagger_auto_exclude_pool ex ON ex.pool_id = pp.pool_id
                      WHERE pp.post_id = p.id AND ex.excluded
                  )
                ORDER BY w.priority DESC, w.lease_until NULLS FIRST, w.post_id
                LIMIT p_limit
                FOR UPDATE OF w SKIP LOCKED
            )
            UPDATE public.post_tagging_work w
            SET lease_until = now() + make_interval(secs => p_lease_seconds)
            FROM picked, public.post p
            WHERE w.post_id = picked.pid AND p.id = w.post_id
            RETURNING w.post_id, w.attempts, w.lease_until, p."mime-type", p."type";
        END;
        $$;


ALTER FUNCTION public.tagger_governed_claim_auto_tag(p_limit integer, p_lease_seconds integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_complete_ok(integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_complete_ok(p_post_id integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
                RAISE EXCEPTION 'tagger_governed_complete_ok: session_user % is not an allowed executor for scope tagging-pipeline',
                    session_user;
            END IF;
            UPDATE public.post_tagging_work SET status = 'done',
                lease_until = NULL, last_error = NULL
                WHERE post_id = p_post_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_complete_ok(p_post_id integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_complete_retry(integer, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_complete_retry(p_post_id integer, p_status text, p_error text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
                RAISE EXCEPTION 'tagger_governed_complete_retry: session_user % is not an allowed executor for scope tagging-pipeline',
                    session_user;
            END IF;
            UPDATE public.post_tagging_work SET status = p_status,
                attempts = attempts + 1,
                lease_until = NULL, last_error = p_error
                WHERE post_id = p_post_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_complete_retry(p_post_id integer, p_status text, p_error text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_dismiss_head_candidate(text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_dismiss_head_candidate(p_tag text, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'registration') THEN
                RAISE EXCEPTION 'tagger_governed_dismiss_head_candidate: session_user % is not an allowed executor for scope registration', session_user;
            END IF;
            PERFORM set_config('kura.candidate_event_detail', p_reason, true);   -- 0267: the row trigger's detail
            UPDATE public.tagger_head_candidate
                SET status = 'dismissed'
                WHERE tag = p_tag AND status = 'candidate';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count > 0 THEN
                PERFORM set_config('kura.candidate_event_detail', '', true);   -- 0267: the trigger wrote the event
                PERFORM public.tagger_governed_record_candidate_disposition(
                    p_tag, 'dismiss', 'triage_dismissal', p_reason,
                    'auto:vnext_triage', 'automation', NULL, NULL, NULL);
            END IF;
            RETURN v_count;
        END; $$;


ALTER FUNCTION public.tagger_governed_dismiss_head_candidate(p_tag text, p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_expire_candidate_disposition(text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_expire_candidate_disposition(p_tag text, p_decided_by text) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_cur public.tagger_candidate_disposition%ROWTYPE;
            v_metric text; v_measured numeric; v_met boolean := false;
            v_conds jsonb; v_item jsonb;
            v_seq bigint;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'reconciler-control') THEN
                RAISE EXCEPTION 'expire_candidate_disposition: session_user % is not an allowed executor', session_user;
            END IF;
            SELECT * INTO v_cur FROM public.tagger_candidate_disposition
                WHERE tag_id = public.tagger_tag_id_of(p_tag)
                ORDER BY seq DESC LIMIT 1;
            -- Not-met / nothing-to-do returns NULL (the caller's quiet steady
            -- state); ONLY an unevaluable condition raises (P2 hard error).
            -- Callers must never branch on error prose (P3).
            IF NOT FOUND OR v_cur.disposition <> 'defer' THEN
                RETURN NULL;
            END IF;
            IF v_cur.valid_until IS NOT NULL AND v_cur.valid_until <= now() THEN
                v_met := true;
            END IF;
            IF NOT v_met AND v_cur.release_condition IS NOT NULL THEN
                IF v_cur.cond_version IS DISTINCT FROM 1 AND v_cur.cond_version IS DISTINCT FROM 2 THEN
                    -- P2: an unevaluable condition is a HARD error, not a quiet
                    -- true/false — the caller surfaces it (durable diagnostic).
                    RAISE EXCEPTION 'expire_candidate_disposition: % has unevaluable cond_version %', p_tag, v_cur.cond_version;
                END IF;
                -- v1: one condition; v2 (0227): {"any": [...]}, met when any condition is met
                v_conds := CASE WHEN v_cur.cond_version = 2 THEN v_cur.release_condition->'any'
                                ELSE jsonb_build_array(v_cur.release_condition) END;
                FOR v_item IN SELECT value FROM jsonb_array_elements(v_conds) LOOP
                    v_metric := v_item->>'metric';
                    IF v_metric = 'gt_negative_total' THEN
                        SELECT count(*) INTO v_measured FROM public.tagger_gt_label
                            WHERE tag_id = public.tagger_tag_id_of(p_tag) AND verdict = 'negative';
                    ELSIF v_metric = 'gt_positive_total' THEN
                        SELECT count(*) INTO v_measured FROM public.tagger_gt_label
                            WHERE tag_id = public.tagger_tag_id_of(p_tag) AND verdict = 'positive';
                    ELSE
                        RAISE EXCEPTION 'expire_candidate_disposition: % has unevaluable metric %', p_tag, v_metric;
                    END IF;
                    IF v_measured > (v_item->>'value')::numeric THEN
                        v_met := true;
                    END IF;
                END LOOP;
            END IF;
            IF NOT v_met THEN
                RETURN NULL;
            END IF;
            -- The expiry row executes the decision's OWN declared condition —
            -- automation may write it (P7's one sanctioned path over a human row).
            INSERT INTO public.tagger_candidate_disposition
                (tag, disposition, reason_class, reason, decided_by, actor_type,
                 supersedes_seq)
            VALUES (p_tag, 'supersede', 'expiry',
                    format('defer seq %s expired: its own deadline/condition was met', v_cur.seq),
                    p_decided_by, 'automation', v_cur.seq)
            RETURNING seq INTO v_seq;
            RETURN v_seq;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_expire_candidate_disposition(p_tag text, p_decided_by text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_hold_head_candidate(text, text, jsonb); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_hold_head_candidate(p_tag text, p_reason_class text, p_evidence jsonb) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'reconciler-control') THEN
                RAISE EXCEPTION 'tagger_governed_hold_head_candidate: session_user % is not an allowed executor for scope reconciler-control', session_user;
            END IF;
            IF p_reason_class NOT IN ('prevalence_ceiling', 'label_definition_conflict', 'inert_serving_path', 'vocab_absent_routing', 'insufficient_gt', 'migration_quarantine') THEN
                RAISE EXCEPTION 'tagger_governed_hold_head_candidate: unknown reason_class %', p_reason_class;
            END IF;
            PERFORM set_config('kura.candidate_event_detail', 'candidate -> held', true);   -- 0267: the row trigger's detail
            UPDATE public.tagger_head_candidate
                SET status = 'held', hold_reason_class = p_reason_class,
                    hold_evidence = jsonb_build_object('history',
                        COALESCE(hold_evidence -> 'history', '[]'::jsonb) || jsonb_build_array(p_evidence))
                WHERE tag = p_tag AND status = 'candidate';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count > 0 THEN
                PERFORM set_config('kura.candidate_event_detail', '', true);   -- 0267: the trigger wrote the event
            END IF;
            RETURN v_count;
        END; $$;


ALTER FUNCTION public.tagger_governed_hold_head_candidate(p_tag text, p_reason_class text, p_evidence jsonb) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_merge_tag(integer, integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_merge_tag(p_source integer, p_target integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'gt-sync') THEN
        RAISE EXCEPTION 'tagger_governed_merge_tag: session_user % is not an allowed executor for scope gt-sync',
            session_user;
    END IF;
    IF p_source = p_target THEN
        RAISE EXCEPTION 'tagger_governed_merge_tag: source and target are the same tag';
    END IF;
    -- derived ground truth of the source is dropped: it is re-derived from the pins, which the merge moves
    DELETE FROM public.tagger_gt_label WHERE tag_id = p_source;
    -- head candidates keep their history under the target's canonical name; a duplicate is dropped
    UPDATE public.tagger_head_candidate c SET tag_id = p_target,
           tag = (SELECT name FROM public.tag_name WHERE tag_id = p_target AND ord = 0)
    WHERE c.tag_id = p_source AND NOT EXISTS (
        SELECT 1 FROM public.tagger_head_candidate x
        WHERE x.tag_id = p_target
          AND x.source_pool_id IS NOT DISTINCT FROM c.source_pool_id
          AND x.id <> c.id);
    DELETE FROM public.tagger_head_candidate WHERE tag_id = p_source;
END;
$$;


ALTER FUNCTION public.tagger_governed_merge_tag(p_source integer, p_target integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_promote_registration(bigint, integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_promote_registration(p_registration_id bigint, p_patch_id integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_tag text;
            v_status text;
            v_existing_link integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'registration') THEN
                RAISE EXCEPTION 'tagger_governed_promote_registration: session_user % is not an allowed executor for scope registration',
                    session_user;
            END IF;
            SELECT tag, status, promoted_patch_id INTO v_tag, v_status, v_existing_link
                FROM public.tagger_registration_request WHERE id = p_registration_id;
            IF v_tag IS NULL THEN
                RAISE EXCEPTION 'tagger_governed_promote_registration: registration_request % not found', p_registration_id;
            END IF;
            IF v_status <> 'validated' THEN
                RAISE EXCEPTION 'tagger_governed_promote_registration: registration_request % has status % (must be validated)',
                    p_registration_id, v_status;
            END IF;
            IF v_existing_link IS NOT NULL THEN
                RAISE EXCEPTION 'tagger_governed_promote_registration: registration_request % already promoted to patch %',
                    p_registration_id, v_existing_link;
            END IF;

            UPDATE public.tagger_registration_request
                SET promoted_patch_id = p_patch_id WHERE id = p_registration_id;

            UPDATE public.tagger_head_candidate
                SET status = 'promoted', promoted_patch_id = p_patch_id
                WHERE tag = v_tag AND status = 'candidate';
        END;
        $$;


ALTER FUNCTION public.tagger_governed_promote_registration(p_registration_id bigint, p_patch_id integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_publish_release(text, text, text, text, text, bytea, bytea, integer, integer, jsonb, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_publish_release(p_commit_sha text, p_base_model_repo text, p_base_model_revision text, p_patch_set_digest text, p_model_sha256 text, p_model_data bytea, p_selected_tags_csv bytea, p_n_stock integer, p_n_out integer, p_patched jsonb, p_lockfile text, p_created_by text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_release_id integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'release-publish') THEN
                RAISE EXCEPTION 'tagger_governed_publish_release: session_user % is not an allowed executor for scope release-publish',
                    session_user;
            END IF;
            INSERT INTO public.tagger_release
                (commit_sha, base_model_repo, base_model_revision, patch_set_digest,
                 model_sha256, model_data, selected_tags_csv, n_stock, n_out,
                 patched, lockfile, created_by)
            VALUES
                (p_commit_sha, p_base_model_repo, p_base_model_revision, p_patch_set_digest,
                 p_model_sha256, p_model_data, p_selected_tags_csv, p_n_stock, p_n_out,
                 p_patched, p_lockfile, p_created_by)
            RETURNING id INTO v_release_id;

            UPDATE public.tagger_release_active
            SET release_id = v_release_id, generation = generation + 1,
                updated_at = now(), updated_by = p_created_by
            WHERE id = 1;

            RETURN v_release_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_publish_release(p_commit_sha text, p_base_model_repo text, p_base_model_revision text, p_patch_set_digest text, p_model_sha256 text, p_model_data bytea, p_selected_tags_csv bytea, p_n_stock integer, p_n_out integer, p_patched jsonb, p_lockfile text, p_created_by text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_purge_ineligible_gt_labels(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_purge_ineligible_gt_labels() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            n integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'gt-sync') THEN
                RAISE EXCEPTION 'tagger_governed_purge_ineligible_gt_labels: session_user % is not an allowed executor for scope gt-sync',
                    session_user;
            END IF;
            -- Exactly the write-side rule from 0113, inverted. Nothing this
            -- deletes could be re-created by the governed upsert.
            DELETE FROM public.tagger_gt_label g
             USING public.post p
             WHERE p.id = g.post_id AND p.status <> 'ok';
            GET DIAGNOSTICS n = ROW_COUNT;
            RAISE NOTICE 'tagger_governed_purge_ineligible_gt_labels: removed % label(s) on non-ok posts', n;
            RETURN n;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_purge_ineligible_gt_labels() OWNER TO kura_reconciler;

--
-- Name: tagger_governed_record_candidate_disposition(text, text, text, text, text, text, timestamp with time zone, jsonb, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_record_candidate_disposition(p_tag text, p_disposition text, p_reason_class text, p_reason text, p_decided_by text, p_actor_type text, p_valid_until timestamp with time zone DEFAULT NULL::timestamp with time zone, p_release_condition jsonb DEFAULT NULL::jsonb, p_supersedes_seq bigint DEFAULT NULL::bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_item jsonb;
            v_prev public.tagger_candidate_disposition%ROWTYPE;
            v_seq bigint;
            v_cond_version integer := NULL;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'reconciler-control') THEN
                RAISE EXCEPTION 'record_candidate_disposition: session_user % is not an allowed executor', session_user;
            END IF;
            IF p_disposition NOT IN ('proceed', 'defer', 'dismiss', 'block', 'supersede') THEN
                RAISE EXCEPTION 'record_candidate_disposition: unknown disposition %', p_disposition;
            END IF;
            IF p_actor_type NOT IN ('human', 'policy', 'automation') THEN
                RAISE EXCEPTION 'record_candidate_disposition: unknown actor_type %', p_actor_type;
            END IF;
            -- closed DSL v1 (P2): validated HERE, at write time, by the same code
            -- family that evaluates it (expire fn below). Unknown shapes are a
            -- hard error, never a silent true/false.
            -- DSL v2 (0227, owner 2026-12-03 via kuralead): {"any": [v1, ...]} (1..4 conditions), met when any is met.
            IF p_release_condition IS NOT NULL THEN
                IF p_release_condition ? 'any' THEN
                    IF jsonb_typeof(p_release_condition->'any') IS DISTINCT FROM 'array'
                       OR jsonb_array_length(p_release_condition->'any') NOT BETWEEN 1 AND 4
                       OR (SELECT count(*) FROM jsonb_object_keys(p_release_condition)) <> 1 THEN
                        RAISE EXCEPTION 'record_candidate_disposition: release_condition % does not match DSL v2 ({"any": [1..4 DSL v1 conditions]})', p_release_condition;
                    END IF;
                    FOR v_item IN SELECT value FROM jsonb_array_elements(p_release_condition->'any') LOOP
                        IF jsonb_typeof(v_item) IS DISTINCT FROM 'object'
                           OR v_item->>'metric' NOT IN ('gt_negative_total', 'gt_positive_total')
                           OR v_item->>'op' IS DISTINCT FROM 'grows_past'
                           OR (v_item->>'value') IS NULL THEN
                            RAISE EXCEPTION 'record_candidate_disposition: release_condition % does not match DSL v2 (each item: metric gt_negative_total or gt_positive_total, op grows_past, numeric value)', p_release_condition;
                        END IF;
                        PERFORM (v_item->>'value')::numeric;  -- raises if non-numeric
                    END LOOP;
                    v_cond_version := 2;
                ELSE
                    IF p_release_condition->>'metric' NOT IN ('gt_negative_total', 'gt_positive_total')
                       OR p_release_condition->>'op' IS DISTINCT FROM 'grows_past'
                       OR (p_release_condition->>'value') IS NULL THEN
                        RAISE EXCEPTION 'record_candidate_disposition: release_condition % does not match DSL v1 (metric gt_negative_total or gt_positive_total, op grows_past, numeric value)', p_release_condition;
                    END IF;
                    PERFORM (p_release_condition->>'value')::numeric;  -- raises if non-numeric
                    v_cond_version := 1;
                END IF;
            END IF;
            -- P7: automation must not supersede a standing HUMAN decision.
            -- (Expiry is not a supersede -- it goes through the expire fn, which
            -- verifies the decision's own declared condition.)
            SELECT * INTO v_prev FROM public.tagger_candidate_disposition
                WHERE tag_id = public.tagger_tag_id_of(p_tag)
                ORDER BY seq DESC LIMIT 1;
            IF FOUND AND v_prev.actor_type = 'human' AND p_actor_type <> 'human' THEN
                RAISE EXCEPTION
                    'record_candidate_disposition: a human decision (seq %) stands for %; automation may not supersede it — use tagger_governed_expire_candidate_disposition if its own deadline/condition is met',
                    v_prev.seq, p_tag;
            END IF;
            -- tag_id is bound by the BEFORE trigger (tagger_bind_tag) — passing it
            -- explicitly would bypass the existence check for the tag name.
            INSERT INTO public.tagger_candidate_disposition
                (tag, disposition, reason_class, reason, decided_by, actor_type,
                 valid_until, release_condition, cond_version, supersedes_seq)
            VALUES (p_tag, p_disposition, p_reason_class, p_reason, p_decided_by,
                    p_actor_type, p_valid_until, p_release_condition, v_cond_version,
                    p_supersedes_seq)
            RETURNING seq INTO v_seq;
            RETURN v_seq;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_record_candidate_disposition(p_tag text, p_disposition text, p_reason_class text, p_reason text, p_decided_by text, p_actor_type text, p_valid_until timestamp with time zone, p_release_condition jsonb, p_supersedes_seq bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_record_sweep_run(integer, bigint, integer, integer, boolean, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_record_sweep_run(p_release_id integer, p_release_generation bigint, p_requested_ceiling integer, p_flipped_count integer, p_dry_run boolean, p_status text, p_started_at timestamp with time zone) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_id bigint;
        BEGIN
            IF session_user NOT IN (
                SELECT db_role FROM public.tagger_allowed_executor
                WHERE scope = 'tagging-pipeline'
            ) THEN
                RAISE EXCEPTION
                    'tagger_governed_record_sweep_run: session_user % is not an allowed executor for scope tagging-pipeline',
                    session_user;
            END IF;

            INSERT INTO public.tagger_sweep_run (
                release_id, release_generation, requested_ceiling,
                flipped_count, dry_run, status, started_at, finished_at
            ) VALUES (
                p_release_id, p_release_generation, p_requested_ceiling,
                p_flipped_count, p_dry_run, p_status,
                COALESCE(p_started_at, now()), now()
            )
            RETURNING id INTO v_id;
            RETURN v_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_record_sweep_run(p_release_id integer, p_release_generation bigint, p_requested_ceiling integer, p_flipped_count integer, p_dry_run boolean, p_status text, p_started_at timestamp with time zone) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_record_tag_source(text, text, text, numeric, jsonb, text, text, text, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_record_tag_source(p_tag text, p_source text, p_source_model_sha256 text, p_threshold numeric, p_evidence jsonb, p_reason text, p_decided_by text, p_actor_type text, p_supersedes_seq bigint DEFAULT NULL::bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $_$
        DECLARE
            v_prev public.tagger_tag_source%ROWTYPE;
            v_found boolean;
            v_result jsonb;
            v_floor numeric;
            v_seq bigint;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor
                                    WHERE scope = 'release-build') THEN
                RAISE EXCEPTION 'record_tag_source: session_user % is not an allowed executor', session_user;
            END IF;
            IF p_actor_type IS NULL OR p_actor_type NOT IN ('human', 'policy', 'automation') THEN
                RAISE EXCEPTION 'record_tag_source: unknown actor_type %', p_actor_type;
            END IF;
            IF p_source IS NULL OR p_source !~ '^[a-z0-9][a-z0-9._-]*$' THEN
                RAISE EXCEPTION 'record_tag_source: source % is not a model name', p_source;
            END IF;
            -- One writer at a time per tag: the supersedes check below must see the latest row.
            PERFORM pg_advisory_xact_lock(hashtext('tagger_tag_source:' || p_tag));
            SELECT * INTO v_prev FROM public.tagger_tag_source
                WHERE tag = p_tag ORDER BY seq DESC LIMIT 1;
            v_found := FOUND;
            IF p_supersedes_seq IS DISTINCT FROM (CASE WHEN v_found THEN v_prev.seq END) THEN
                RAISE EXCEPTION 'record_tag_source: % current row is seq %, the write names %',
                    p_tag, CASE WHEN v_found THEN v_prev.seq END, p_supersedes_seq;
            END IF;
            IF v_found AND v_prev.actor_type = 'human' AND p_actor_type <> 'human' THEN
                RAISE EXCEPTION 'record_tag_source: a human decision (seq %) stands for %; automation may not supersede it',
                    v_prev.seq, p_tag;
            END IF;

            IF p_source = 'incumbent' THEN
                IF NOT v_found OR v_prev.source = 'incumbent' THEN
                    RAISE EXCEPTION 'record_tag_source: % already follows the incumbent', p_tag;
                END IF;
                IF p_source_model_sha256 IS NOT NULL OR p_threshold IS NOT NULL THEN
                    RAISE EXCEPTION 'record_tag_source: a return to the incumbent names no model or threshold';
                END IF;
                INSERT INTO public.tagger_tag_source
                    (tag, source, evidence, reason, decided_by, actor_type, supersedes_seq)
                VALUES (p_tag, 'incumbent', p_evidence, p_reason, p_decided_by, p_actor_type, p_supersedes_seq)
                RETURNING seq INTO v_seq;
                RETURN v_seq;
            END IF;

            -- Owner ruling 3, per tag, on the verdict row (tagger/base_comparison.compare).
            IF p_evidence IS NULL OR jsonb_typeof(p_evidence->'result') IS DISTINCT FROM 'object' THEN
                RAISE EXCEPTION 'record_tag_source: evidence must carry the verdict row as result';
            END IF;
            v_result := p_evidence->'result';
            IF v_result->>'tag' IS DISTINCT FROM p_tag THEN
                RAISE EXCEPTION 'record_tag_source: evidence is for %, not %', v_result->>'tag', p_tag;
            END IF;
            IF jsonb_typeof(p_evidence->'candidate_threshold') IS DISTINCT FROM 'number'
               OR (p_evidence->>'candidate_threshold')::numeric IS DISTINCT FROM p_threshold THEN
                RAISE EXCEPTION 'record_tag_source: threshold % is not the one the evidence was measured at (%)',
                    p_threshold, p_evidence->>'candidate_threshold';
            END IF;
            IF v_result->'models'->>1 IS DISTINCT FROM p_source_model_sha256 THEN
                RAISE EXCEPTION 'record_tag_source: evidence compares model %, not %',
                    v_result->'models'->>1, p_source_model_sha256;
            END IF;
            IF v_result->'complete' IS DISTINCT FROM 'true'::jsonb
               OR v_result->'decidable' IS DISTINCT FROM 'true'::jsonb THEN
                RAISE EXCEPTION 'record_tag_source: % is not completely answered and decidable', p_tag;
            END IF;
            IF v_result->'significant_regression' IS DISTINCT FROM 'false'::jsonb THEN
                RAISE EXCEPTION 'record_tag_source: % regresses significantly under %', p_tag, p_source;
            END IF;
            IF jsonb_typeof(v_result->'difference'->'f1') IS DISTINCT FROM 'number'
               OR (v_result->'difference'->>'f1')::numeric <= 0 THEN
                RAISE EXCEPTION 'record_tag_source: % does not improve under %', p_tag, p_source;
            END IF;
            IF v_result->'incumbent_silent' IS DISTINCT FROM 'false'::jsonb THEN
                SELECT value INTO v_floor FROM public.tagger_config WHERE key = 'min_precision';
                IF v_floor IS NULL THEN
                    RAISE EXCEPTION 'record_tag_source: governed min_precision is missing';
                END IF;
                IF jsonb_typeof(v_result->'candidate'->'precision') IS DISTINCT FROM 'number'
                   OR (v_result->'candidate'->>'precision')::numeric < v_floor THEN
                    RAISE EXCEPTION 'record_tag_source: % precision % is below the governed floor %',
                        p_tag, v_result->'candidate'->>'precision', v_floor;
                END IF;
            END IF;

            INSERT INTO public.tagger_tag_source
                (tag, source, source_model_sha256, threshold, verdict_sha256, evidence,
                 reason, decided_by, actor_type, supersedes_seq)
            VALUES (p_tag, p_source, p_source_model_sha256, p_threshold,
                    p_evidence->>'verdict_sha256', p_evidence,
                    p_reason, p_decided_by, p_actor_type, p_supersedes_seq)
            RETURNING seq INTO v_seq;
            RETURN v_seq;
        END;
        $_$;


ALTER FUNCTION public.tagger_governed_record_tag_source(p_tag text, p_source text, p_source_model_sha256 text, p_threshold numeric, p_evidence jsonb, p_reason text, p_decided_by text, p_actor_type text, p_supersedes_seq bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_refresh_tagging_priority(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_refresh_tagging_priority() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE v_set integer; v_cleared integer;
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
        RAISE EXCEPTION 'tagger_governed_refresh_tagging_priority: session_user % is not an allowed executor for scope tagging-pipeline',
            session_user;
    END IF;
    PERFORM set_config('kura.tagging_priority_refresh', 'on', true);
    CREATE TEMP TABLE IF NOT EXISTS _tagging_priority_want (post_id integer PRIMARY KEY, rank integer NOT NULL) ON COMMIT DROP;
    TRUNCATE _tagging_priority_want;
    INSERT INTO _tagging_priority_want (post_id, rank)
    SELECT x.post_id, max(x.rank) FROM (
        SELECT pt.post_id, l.rank
          FROM public.tagging_priority l
          CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(l.selector->'tag', '[]')) AS s(name)
          JOIN public.tag_name tn ON tn.name = s.name
          JOIN public.post_tag pt ON pt.tag_id = tn.tag_id
         WHERE l.withdrawn_at IS NULL AND l.expires_at > now()
        UNION ALL
        SELECT pp.post_id, l.rank
          FROM public.tagging_priority l
          CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(l.selector->'pool', '[]')) AS s(pool)
          JOIN public.pool_post pp ON pp.pool_id = s.pool::integer
         WHERE l.withdrawn_at IS NULL AND l.expires_at > now()
        UNION ALL
        SELECT s.pid::integer, l.rank
          FROM public.tagging_priority l
          CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(l.selector->'post_ids', '[]')) AS s(pid)
         WHERE l.withdrawn_at IS NULL AND l.expires_at > now()
    ) x GROUP BY x.post_id;
    UPDATE public.post_tagging_work w SET priority = want.rank
      FROM _tagging_priority_want want
     WHERE w.post_id = want.post_id AND w.status = 'pending' AND w.priority <> want.rank;
    GET DIAGNOSTICS v_set = ROW_COUNT;
    UPDATE public.post_tagging_work w SET priority = 0
     WHERE w.priority <> 0
       AND (w.status <> 'pending' OR NOT EXISTS (SELECT 1 FROM _tagging_priority_want want WHERE want.post_id = w.post_id));
    GET DIAGNOSTICS v_cleared = ROW_COUNT;
    RETURN v_set + v_cleared;
END;
$$;


ALTER FUNCTION public.tagger_governed_refresh_tagging_priority() OWNER TO kura_reconciler;

--
-- Name: tagger_governed_release_head_candidate(text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_release_head_candidate(p_tag text, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'reconciler-control') THEN
                RAISE EXCEPTION 'tagger_governed_release_head_candidate: session_user % is not an allowed executor for scope reconciler-control', session_user;
            END IF;
            -- held -> candidate; clear reason_class (mutual CHECK) but KEEP
            -- hold_evidence so its append-only history survives the cycle.
            PERFORM set_config('kura.candidate_event_detail', p_reason, true);   -- 0267: the row trigger's detail
            UPDATE public.tagger_head_candidate
                SET status = 'candidate', hold_reason_class = NULL
                WHERE tag = p_tag AND status = 'held';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count > 0 THEN
                PERFORM set_config('kura.candidate_event_detail', '', true);   -- 0267: the trigger wrote the event
            END IF;
            RETURN v_count;
        END; $$;


ALTER FUNCTION public.tagger_governed_release_head_candidate(p_tag text, p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_release_pool_provenance(integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_release_pool_provenance(p_pool_id integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'registration') THEN
                RAISE EXCEPTION 'tagger_governed_release_pool_provenance: session_user % is not an allowed executor for scope registration',
                    session_user;
            END IF;
            UPDATE public.tagger_head_candidate
                SET source_pool_id = NULL
                WHERE source_pool_id = p_pool_id AND status IN ('promoted', 'dismissed');
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_release_pool_provenance(p_pool_id integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_reopen_headless_candidate(text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_reopen_headless_candidate(p_tag text, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (
                SELECT db_role FROM public.tagger_allowed_executor
                WHERE scope = 'reconciler-control') THEN
                RAISE EXCEPTION 'tagger_governed_reopen_headless_candidate: session_user % is not an allowed executor for scope reconciler-control', session_user;
            END IF;
            -- 不変条件: 配備できる head を持つタグは開き直さない (0140 view が定義)。
            IF EXISTS (SELECT 1 FROM public.tagger_deployable_head d
                       WHERE d.tag_id = public.tagger_tag_id_of(p_tag)) THEN
                RETURN 0;
            END IF;
            -- promoted -> candidate。promoted_patch_id は残す (履歴は書き換えない)。
            PERFORM set_config('kura.candidate_event_detail', 'reopened_headless: ' || p_reason, true);   -- 0267: the row trigger's detail
            UPDATE public.tagger_head_candidate
                SET status = 'candidate'
                WHERE tag = p_tag AND status = 'promoted';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count > 0 THEN
                PERFORM set_config('kura.candidate_event_detail', '', true);   -- 0267: the trigger wrote the event
            END IF;
            RETURN v_count;
        END; $$;


ALTER FUNCTION public.tagger_governed_reopen_headless_candidate(p_tag text, p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_reopen_overdetected_candidate(text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_reopen_overdetected_candidate(p_tag text, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_count integer;
            v_last_neg integer;
            v_cur_neg integer;
        BEGIN
            IF session_user NOT IN (
                SELECT db_role FROM public.tagger_allowed_executor
                WHERE scope = 'tagging-pipeline') THEN
                RAISE EXCEPTION 'tagger_governed_reopen_overdetected_candidate: session_user % is not an allowed executor for scope tagging-pipeline', session_user;
            END IF;
            -- 不変条件1: 配備中のタグだけ (policy 無しは 0137 の辺)。
            IF NOT EXISTS (SELECT 1 FROM public.tagger_head_policy hp
                           WHERE hp.tag = p_tag) THEN
                RETURN 0;
            END IF;
            -- 不変条件2: 負例 GT が最後の registration baseline を超えて成長。
            SELECT COALESCE((gt->>'negative')::int, 0) INTO v_last_neg
              FROM public.tagger_registration_request
             WHERE tag = p_tag ORDER BY requested_at DESC LIMIT 1;
            IF v_last_neg IS NULL THEN RETURN 0; END IF;
            SELECT count(*) INTO v_cur_neg FROM public.tagger_gt_label
             WHERE tag = p_tag AND verdict = 'negative';
            IF v_cur_neg <= v_last_neg THEN RETURN 0; END IF;
            -- promoted -> candidate。promoted_patch_id は残す。
            PERFORM set_config('kura.candidate_event_detail', 'reopened_overdetection: ' || p_reason, true);   -- 0267: the row trigger's detail
            UPDATE public.tagger_head_candidate
               SET status = 'candidate'
             WHERE tag = p_tag AND status = 'promoted';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count > 0 THEN
                PERFORM set_config('kura.candidate_event_detail', '', true);   -- 0267: the trigger wrote the event
            END IF;
            RETURN v_count;
        END; $$;


ALTER FUNCTION public.tagger_governed_reopen_overdetected_candidate(p_tag text, p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_requeue(integer[], bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_requeue(p_post_ids integer[], p_fencing_token bigint) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_n integer;
        BEGIN
            PERFORM public.tagger_check_fencing('backlog-sweep', p_fencing_token);
            UPDATE public.post_tagging_work SET status = 'pending', lease_until = NULL
                WHERE post_id = ANY(p_post_ids) AND status = 'done';
            GET DIAGNOSTICS v_n = ROW_COUNT;
            RETURN v_n;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_requeue(p_post_ids integer[], p_fencing_token bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_requeue_failed(integer[], text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_requeue_failed(p_post_ids integer[], p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE
    v_n integer;
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'backlog-sweep') THEN
        RAISE EXCEPTION 'tagger_governed_requeue_failed: session_user % is not an allowed executor for scope backlog-sweep',
            session_user;
    END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN
        RAISE EXCEPTION 'tagger_governed_requeue_failed: a reason is required';
    END IF;
    UPDATE public.post_tagging_work w
       SET status = 'pending', attempts = 0, lease_until = NULL,
           last_error = left('requeued ' || current_date || ': ' || p_reason || ' | was: ' || coalesce(w.last_error, ''), 2000)
      FROM public.post p
     WHERE w.post_id = ANY(p_post_ids) AND w.status = 'failed'
       AND p.id = w.post_id AND p.status = 'ok' AND p.media_location = 'pg';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN v_n;
END;
$$;


ALTER FUNCTION public.tagger_governed_requeue_failed(p_post_ids integer[], p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_retract_pin_gt(text, integer); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_retract_pin_gt(p_tag text, p_post_id integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'gt-sync') THEN
                RAISE EXCEPTION 'tagger_governed_retract_pin_gt: session_user % is not an allowed executor for scope gt-sync',
                    session_user;
            END IF;
            DELETE FROM public.tagger_gt_label
            WHERE tag = p_tag AND post_id = p_post_id
              AND source_pool_id IS NULL AND derived_from = 'human_correction';
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_retract_pin_gt(p_tag text, p_post_id integer) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_set_config(text, numeric, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_set_config(p_key text, p_value numeric, p_updated_by text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagger-config') THEN
                RAISE EXCEPTION 'tagger_governed_set_config: session_user % is not an allowed executor for scope tagger-config',
                    session_user;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM public.tagger_config WHERE key = p_key) THEN
                RAISE EXCEPTION 'tagger_governed_set_config: unknown key %, refusing to create new keys via this path', p_key;
            END IF;
            UPDATE public.tagger_config
            SET value = p_value, updated_at = now(), updated_by = p_updated_by
            WHERE key = p_key;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_set_config(p_key text, p_value numeric, p_updated_by text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_set_registration_status(bigint, text, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_set_registration_status(p_request_id bigint, p_status text, p_rejected_reason text, p_review_class text DEFAULT NULL::text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'registration') THEN
                RAISE EXCEPTION 'tagger_governed_set_registration_status: session_user % is not an allowed executor for scope registration',
                    session_user;
            END IF;
            IF p_status NOT IN ('validated', 'rejected') THEN
                RAISE EXCEPTION 'tagger_governed_set_registration_status: status must be validated or rejected, got %', p_status;
            END IF;
            IF p_review_class IS NOT NULL AND p_review_class NOT IN ('deployable', 'not_needed', 'unmeasurable', 'owner_decision', 'floor_rejected') THEN
                RAISE EXCEPTION 'tagger_governed_set_registration_status: unknown review_class %', p_review_class;
            END IF;
            IF p_status = 'validated' AND p_review_class IS NOT NULL AND p_review_class <> 'deployable' THEN
                RAISE EXCEPTION 'tagger_governed_set_registration_status: validated implies review_class deployable, got %', p_review_class;
            END IF;
            UPDATE public.tagger_registration_request
                SET status = p_status, rejected_reason = p_rejected_reason,
                    review_class = COALESCE(p_review_class,
                                            CASE WHEN p_status = 'validated' THEN 'deployable' END),
                    validated_at = now()
                WHERE id = p_request_id AND status = 'pending';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tagger_governed_set_registration_status: request % not found or not pending', p_request_id;
            END IF;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_set_registration_status(p_request_id bigint, p_status text, p_rejected_reason text, p_review_class text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_set_tagging_priority(jsonb, integer, text, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_set_tagging_priority(p_selector jsonb, p_rank integer, p_reason text, p_decided_by text, p_expires_at timestamp with time zone) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE v_id bigint;
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
        RAISE EXCEPTION 'tagger_governed_set_tagging_priority: session_user % is not an allowed executor for scope tagging-pipeline',
            session_user;
    END IF;
    INSERT INTO public.tagging_priority (selector, rank, reason, decided_by, expires_at)
    VALUES (p_selector, p_rank, p_reason, p_decided_by, p_expires_at) RETURNING id INTO v_id;
    PERFORM public.tagger_governed_refresh_tagging_priority();
    RETURN v_id;
END;
$$;


ALTER FUNCTION public.tagger_governed_set_tagging_priority(p_selector jsonb, p_rank integer, p_reason text, p_decided_by text, p_expires_at timestamp with time zone) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_skip_failed_without_image(integer[], text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_skip_failed_without_image(p_post_ids integer[], p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE
    v_n integer;
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'backlog-sweep') THEN
        RAISE EXCEPTION 'tagger_governed_skip_failed_without_image: session_user % is not an allowed executor for scope backlog-sweep',
            session_user;
    END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN
        RAISE EXCEPTION 'tagger_governed_skip_failed_without_image: a reason is required';
    END IF;
    UPDATE public.post_tagging_work w
       SET status = 'skipped', lease_until = NULL,
           last_error = left('skipped ' || current_date || ': ' || p_reason || ' | was: ' || coalesce(w.last_error, ''), 2000)
      FROM public.post p
     WHERE w.post_id = ANY(p_post_ids) AND w.status = 'failed'
       AND p.id = w.post_id AND p.type <> 'image' AND p.media_location IS DISTINCT FROM 'pg';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN v_n;
END;
$$;


ALTER FUNCTION public.tagger_governed_skip_failed_without_image(p_post_ids integer[], p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_submit_registration(text, text, text, text, jsonb, jsonb, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_submit_registration(p_tag text, p_source_host text, p_artifact_ref text, p_artifact_sha256 text, p_metrics jsonb, p_gt jsonb, p_lifecycle_event_id bigint DEFAULT NULL::bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_id bigint;
            v_tag_id integer;
        BEGIN
            IF session_user NOT IN (
                SELECT db_role FROM public.tagger_allowed_executor
                WHERE scope = 'registration'
            ) THEN
                RAISE EXCEPTION
                    'tagger_governed_submit_registration: session_user % is not an allowed executor for scope registration',
                    session_user;
            END IF;

            v_tag_id := public.tagger_tag_id_of(p_tag);
            IF v_tag_id IS NULL THEN
                RAISE EXCEPTION
                    'tagger_governed_submit_registration: kura に存在しないタグ % は登録できない',
                    p_tag;
            END IF;

            INSERT INTO public.tagger_registration_request
                (tag, tag_id, source_host, artifact_ref, artifact_sha256, metrics, gt,
                 status, lifecycle_event_id)
            VALUES (p_tag, v_tag_id, p_source_host, p_artifact_ref, p_artifact_sha256,
                    p_metrics, p_gt, 'pending', p_lifecycle_event_id)
            ON CONFLICT ON CONSTRAINT tagger_registration_request_measurement_key
            DO NOTHING
            RETURNING id INTO v_id;

            IF v_id IS NULL THEN
                -- 同一測定の再配達。**tag_id で引く** (別名で来ても同じ行)。
                SELECT id INTO v_id FROM public.tagger_registration_request
                WHERE tag_id = v_tag_id
                  AND artifact_sha256 = p_artifact_sha256
                  AND lifecycle_event_id IS NOT DISTINCT FROM p_lifecycle_event_id;
            END IF;
            RETURN v_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_submit_registration(p_tag text, p_source_host text, p_artifact_ref text, p_artifact_sha256 text, p_metrics jsonb, p_gt jsonb, p_lifecycle_event_id bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_sync_neg_gt_from_pins(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_sync_neg_gt_from_pins() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor
                                    WHERE scope = 'gt-sync') THEN
                RAISE EXCEPTION 'tagger_governed_sync_neg_gt_from_pins: session_user % is not an allowed executor for scope gt-sync',
                    session_user;
            END IF;
            INSERT INTO public.tagger_gt_label
                (tag, tag_id, post_id, verdict, source_pool_id, derived_from, verified_at)
            SELECT tn.name, ptp.tag_id, ptp.post_id, 'negative', NULL, 'human_correction', now()
            FROM public.post_tag_pin ptp
            JOIN public.tag_name tn ON tn.tag_id = ptp.tag_id AND tn.ord = 0
            LEFT JOIN public.post_tag pt ON pt.post_id = ptp.post_id AND pt.tag_id = ptp.tag_id
            JOIN public.post po ON po.id = ptp.post_id AND po.status = 'ok'
            -- 事前判定 (0163): 既に negative/human_correction になっている（出典poolは保持）
            -- 行は INSERT まで運ばない。ON CONFLICT の衝突判定は 73,803 行ぶん
            -- 一意 index を叩くので、DO UPDATE の WHERE だけでは 688ms 残る。
            LEFT JOIN public.tagger_gt_label g
                   ON g.tag_id = ptp.tag_id AND g.post_id = ptp.post_id
            WHERE ptp.state = 'absent'
              AND NOT COALESCE(pt.locked, false)
              AND (g.tag_id IS NULL
                   OR g.verdict        IS DISTINCT FROM 'negative'
                   OR g.derived_from   IS DISTINCT FROM 'human_correction')
            -- Unconditional in VERDICT: an absent pin is the human's LATEST
            -- explicit decision for this (tag, post) -- it always wins as
            -- negative. But a row that ALREADY says so needs no write: the
            -- unconditional form rewrote all 73,803 rows every 14 minutes
            -- (0163). The WHERE below does not weaken the rule, it only
            -- skips writes that would not change the row.
            ON CONFLICT (tag_id, post_id) DO UPDATE SET
                verdict = 'negative', source_pool_id = COALESCE(tagger_gt_label.source_pool_id, EXCLUDED.source_pool_id),
                derived_from = 'human_correction', verified_at = EXCLUDED.verified_at
            WHERE tagger_gt_label.verdict        IS DISTINCT FROM EXCLUDED.verdict
               OR tagger_gt_label.derived_from   IS DISTINCT FROM EXCLUDED.derived_from;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_sync_neg_gt_from_pins() OWNER TO kura_reconciler;

--
-- Name: tagger_governed_sync_pos_gt_from_pins(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_sync_pos_gt_from_pins() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE v_count integer;
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor
                                    WHERE scope = 'gt-sync') THEN
                RAISE EXCEPTION 'tagger_governed_sync_pos_gt_from_pins: session_user % is not an allowed executor for scope gt-sync',
                    session_user;
            END IF;
            INSERT INTO public.tagger_gt_label
                (tag, tag_id, post_id, verdict, source_pool_id, derived_from, verified_at)
            SELECT tn.name, ptp.tag_id, ptp.post_id, 'positive', NULL, 'human_correction', now()
            FROM public.post_tag_pin ptp
            JOIN public.tag_name tn ON tn.tag_id = ptp.tag_id AND tn.ord = 0
            -- INNER: a positive assertion only makes sense while the tag is
            -- actually on the post (pin flips to absent when a human removes
            -- it, so a divergence here means a machine bypass -- emit nothing).
            JOIN public.post_tag pt ON pt.post_id = ptp.post_id AND pt.tag_id = ptp.tag_id
            JOIN public.post po ON po.id = ptp.post_id AND po.status = 'ok'
            -- 事前判定 (0163) — neg 側と同じ理由。
            LEFT JOIN public.tagger_gt_label g
                   ON g.tag_id = ptp.tag_id AND g.post_id = ptp.post_id
            WHERE ptp.state = 'present'
              AND NOT COALESCE(pt.locked, false)
              AND (g.tag_id IS NULL
                   OR g.verdict        IS DISTINCT FROM 'positive'
                   OR g.derived_from   IS DISTINCT FROM 'human_correction')
            ON CONFLICT (tag_id, post_id) DO UPDATE SET
                verdict = 'positive', source_pool_id = COALESCE(tagger_gt_label.source_pool_id, EXCLUDED.source_pool_id),
                derived_from = 'human_correction', verified_at = EXCLUDED.verified_at
            WHERE tagger_gt_label.verdict        IS DISTINCT FROM EXCLUDED.verdict
               OR tagger_gt_label.derived_from   IS DISTINCT FROM EXCLUDED.derived_from;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_sync_pos_gt_from_pins() OWNER TO kura_reconciler;

--
-- Name: tagger_governed_upsert_gt_label(text, integer, text, integer, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_upsert_gt_label(p_tag text, p_post_id integer, p_verdict text, p_source_pool_id integer, p_derived_from text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor
                                    WHERE scope = 'gt-sync') THEN
                RAISE EXCEPTION 'tagger_governed_upsert_gt_label: session_user % is not an allowed executor for scope gt-sync',
                    session_user;
            END IF;
            IF p_verdict NOT IN ('positive', 'negative') THEN
                RAISE EXCEPTION 'tagger_governed_upsert_gt_label: verdict must be positive or negative, got %', p_verdict;
            END IF;
            IF p_derived_from NOT IN ('human_correction', 'implicit_review', 'pool_seed') THEN
                RAISE EXCEPTION 'tagger_governed_upsert_gt_label: derived_from must be human_correction, implicit_review or pool_seed, got %', p_derived_from;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM public.post
                           WHERE id = p_post_id AND status = 'ok') THEN
                RAISE NOTICE 'tagger_governed_upsert_gt_label: skipping post % (post.status is not ok -- duplicate/corrupt/lost posts must not contribute ground truth)', p_post_id;
                RETURN;
            END IF;

            -- tag_id は tagger_bind_tag trigger が tag から埋める。
            INSERT INTO public.tagger_gt_label
                (tag, post_id, verdict, source_pool_id, derived_from, verified_at)
            VALUES (p_tag, p_post_id, p_verdict, p_source_pool_id, p_derived_from, now())
            ON CONFLICT (tag_id, post_id) DO UPDATE SET
                verdict = EXCLUDED.verdict, source_pool_id = EXCLUDED.source_pool_id,
                derived_from = EXCLUDED.derived_from, verified_at = EXCLUDED.verified_at;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_upsert_gt_label(p_tag text, p_post_id integer, p_verdict text, p_source_pool_id integer, p_derived_from text) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_upsert_head_policy(text, integer, text, text, double precision, double precision, double precision, text, text[], bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_upsert_head_policy(p_tag text, p_patch_version integer, p_content_sha256 text, p_operating_point text, p_threshold double precision, p_measured_recall double precision, p_measured_fpr double precision, p_apply_mode text, p_gate_tags text[], p_registration_id bigint) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (
                SELECT db_role FROM public.tagger_allowed_executor
                WHERE scope = 'registration'
            ) THEN
                RAISE EXCEPTION
                    'tagger_governed_upsert_head_policy: session_user % is not an allowed executor for scope registration',
                    session_user;
            END IF;

            INSERT INTO public.tagger_head_policy (
                tag, patch_version, content_sha256, operating_point, threshold,
                measured_recall, measured_fpr, apply_mode, gate_tags, registration_id)
            VALUES (
                p_tag, p_patch_version, p_content_sha256, p_operating_point, p_threshold,
                p_measured_recall, p_measured_fpr, p_apply_mode,
                COALESCE(p_gate_tags, '{}'), p_registration_id)
            ON CONFLICT (tag_id, patch_version) DO UPDATE SET
                content_sha256  = EXCLUDED.content_sha256,
                operating_point = EXCLUDED.operating_point,
                threshold       = EXCLUDED.threshold,
                measured_recall = EXCLUDED.measured_recall,
                measured_fpr    = EXCLUDED.measured_fpr,
                apply_mode      = EXCLUDED.apply_mode,
                gate_tags       = EXCLUDED.gate_tags,
                registration_id = EXCLUDED.registration_id;
        END;
        $$;


ALTER FUNCTION public.tagger_governed_upsert_head_policy(p_tag text, p_patch_version integer, p_content_sha256 text, p_operating_point text, p_threshold double precision, p_measured_recall double precision, p_measured_fpr double precision, p_apply_mode text, p_gate_tags text[], p_registration_id bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_upsert_patch(text, integer, text, text, text, text, jsonb, jsonb, text, text, text, integer, date, text, bytea); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_upsert_patch(p_tag text, p_version integer, p_status text, p_patch_sha256 text, p_why text, p_why_rejected text, p_metrics jsonb, p_gt jsonb, p_head_type text, p_base_repo text, p_base_revision text, p_logit_index integer, p_created_at date, p_created_by text, p_model_data bytea DEFAULT NULL::bytea) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor
                                    WHERE scope = 'release-build') THEN
                RAISE EXCEPTION 'tagger_governed_upsert_patch: session_user % is not an allowed executor for scope release-build',
                    session_user;
            END IF;
            INSERT INTO public.tagger_patch
                (tag, version, status, patch_sha256, why, why_rejected, metrics, gt,
                 head_type, base_repo, base_revision, logit_index, created_at, created_by,
                 model_data, updated_at)
            VALUES
                (p_tag, p_version, p_status, p_patch_sha256, p_why, p_why_rejected, p_metrics, p_gt,
                 p_head_type, p_base_repo, p_base_revision, p_logit_index, p_created_at, p_created_by,
                 p_model_data, now())
            ON CONFLICT (tag_id, version) DO UPDATE SET
                status = EXCLUDED.status, patch_sha256 = EXCLUDED.patch_sha256, why = EXCLUDED.why,
                why_rejected = EXCLUDED.why_rejected, metrics = EXCLUDED.metrics, gt = EXCLUDED.gt,
                head_type = EXCLUDED.head_type, base_repo = EXCLUDED.base_repo,
                base_revision = EXCLUDED.base_revision, logit_index = EXCLUDED.logit_index,
                created_by = EXCLUDED.created_by, model_data = EXCLUDED.model_data,
                updated_at = now();
        END;
        $$;


ALTER FUNCTION public.tagger_governed_upsert_patch(p_tag text, p_version integer, p_status text, p_patch_sha256 text, p_why text, p_why_rejected text, p_metrics jsonb, p_gt jsonb, p_head_type text, p_base_repo text, p_base_revision text, p_logit_index integer, p_created_at date, p_created_by text, p_model_data bytea) OWNER TO kura_reconciler;

--
-- Name: tagger_governed_withdraw_tagging_priority(bigint, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_governed_withdraw_tagging_priority(p_id bigint, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN
    IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'tagging-pipeline') THEN
        RAISE EXCEPTION 'tagger_governed_withdraw_tagging_priority: session_user % is not an allowed executor for scope tagging-pipeline',
            session_user;
    END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 THEN
        RAISE EXCEPTION 'tagger_governed_withdraw_tagging_priority: a reason is required';
    END IF;
    UPDATE public.tagging_priority SET withdrawn_at = now(), withdrawn_reason = p_reason
     WHERE id = p_id AND withdrawn_at IS NULL;
    RETURN public.tagger_governed_refresh_tagging_priority();
END;
$$;


ALTER FUNCTION public.tagger_governed_withdraw_tagging_priority(p_id bigint, p_reason text) OWNER TO kura_reconciler;

--
-- Name: tagger_gt_judge(integer[], integer[], integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_judge(p_tags integer[], p_posts integer[], p_recount integer[] DEFAULT '{}'::integer[]) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
    v_changed integer[];
BEGIN
    WITH k AS (SELECT DISTINCT tag_id, post_id FROM unnest(p_tags, p_posts) AS k(tag_id, post_id)),
    want AS MATERIALIZED (
        SELECT g.tag_id, g.post_id, array_remove(ARRAY[
        CASE WHEN EXISTS (SELECT 1 FROM public.post_learning_exclusion ex WHERE ex.post_id = g.post_id)
             THEN 'excluded' END,
        CASE WHEN EXISTS (SELECT 1 FROM public.post_tag_pin pin JOIN public.tagger_evaluation_audit ev
                          ON ev.audit_id = pin.audit_id WHERE pin.post_id = g.post_id AND pin.tag_id = g.tag_id)
             THEN 'evaluation' END,
        CASE WHEN g.tag IN ('1boy', '2boys', '3boys', '4boys', '5boys', '6+boys', 'multiple_boys', '1girl', '2girls', '3girls', '4girls', '5girls', '6+girls', 'multiple_girls') AND EXISTS (
                 SELECT 1 FROM public.post_tag cp JOIN public.count_label_exempt_tag x ON x.tag_id = cp.tag_id
                 WHERE cp.post_id = g.post_id)
             THEN 'count_exempt' END], NULL) AS reasons
        FROM k JOIN public.tagger_gt_label g ON g.tag_id = k.tag_id AND g.post_id = k.post_id),
    gone AS (
        DELETE FROM public.tagger_gt_withheld w USING k
        WHERE w.tag_id = k.tag_id AND w.post_id = k.post_id
          AND NOT EXISTS (SELECT 1 FROM want x WHERE x.tag_id = w.tag_id AND x.post_id = w.post_id
                          AND cardinality(x.reasons) > 0)
        RETURNING w.tag_id),
    put AS (
        INSERT INTO public.tagger_gt_withheld AS w (tag_id, post_id, reasons)
        SELECT tag_id, post_id, reasons FROM want WHERE cardinality(reasons) > 0 ORDER BY tag_id, post_id
        ON CONFLICT (tag_id, post_id) DO UPDATE SET reasons = EXCLUDED.reasons
            WHERE w.reasons IS DISTINCT FROM EXCLUDED.reasons
        RETURNING w.tag_id)
    SELECT array_agg(tag_id) INTO v_changed FROM (SELECT tag_id FROM gone UNION ALL SELECT tag_id FROM put) c;
    PERFORM public.tagger_gt_tag_recount(ARRAY(SELECT DISTINCT t FROM unnest(coalesce(v_changed, '{}') || p_recount) t));
    RETURN coalesce(cardinality(v_changed), 0);
END $$;


ALTER FUNCTION public.tagger_gt_judge(p_tags integer[], p_posts integer[], p_recount integer[]) OWNER TO kura;

--
-- Name: tagger_gt_judge_posts(integer[], boolean); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_judge_posts(p_posts integer[], p_count_only boolean DEFAULT false) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
    v_tags integer[];
    v_posts integer[];
BEGIN
    SELECT array_agg(g.tag_id), array_agg(g.post_id) INTO v_tags, v_posts FROM public.tagger_gt_label g
    WHERE g.post_id = ANY(p_posts) AND (NOT p_count_only OR g.tag IN ('1boy', '2boys', '3boys', '4boys', '5boys', '6+boys', 'multiple_boys', '1girl', '2girls', '3girls', '4girls', '5girls', '6+girls', 'multiple_girls'));
    IF v_tags IS NOT NULL THEN
        PERFORM public.tagger_gt_judge(v_tags, v_posts);
    END IF;
END $$;


ALTER FUNCTION public.tagger_gt_judge_posts(p_posts integer[], p_count_only boolean) OWNER TO kura;

--
-- Name: tagger_gt_on_exclusion(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_on_exclusion() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM public.tagger_gt_judge_posts(ARRAY(SELECT DISTINCT post_id FROM new_rows));
    ELSE
        PERFORM public.tagger_gt_judge_posts(ARRAY(SELECT DISTINCT post_id FROM old_rows));
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_gt_on_exclusion() OWNER TO kura;

--
-- Name: tagger_gt_on_label(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_on_label() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_tags integer[];
    v_posts integer[];
BEGIN
    IF TG_OP = 'DELETE' THEN   -- the withheld rows went by cascade
        PERFORM public.tagger_gt_tag_recount(ARRAY(SELECT DISTINCT tag_id FROM old_rows));
    ELSE
        -- every touched tag is recounted (a flip changes the counts without changing what is withheld)
        SELECT array_agg(tag_id), array_agg(post_id) INTO v_tags, v_posts FROM new_rows;
        IF TG_OP = 'UPDATE' THEN
            PERFORM public.tagger_gt_judge(v_tags, v_posts,
                ARRAY(SELECT tag_id FROM new_rows UNION SELECT tag_id FROM old_rows));
        ELSE
            PERFORM public.tagger_gt_judge(v_tags, v_posts, ARRAY(SELECT DISTINCT tag_id FROM new_rows));
        END IF;
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_gt_on_label() OWNER TO kura;

--
-- Name: tagger_gt_on_pin(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_on_pin() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_tags integer[];
    v_posts integer[];
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT array_agg(tag_id), array_agg(post_id) INTO v_tags, v_posts FROM new_rows;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT array_agg(tag_id), array_agg(post_id) INTO v_tags, v_posts FROM old_rows;
    ELSE
        SELECT array_agg(tag_id), array_agg(post_id) INTO v_tags, v_posts
        FROM (SELECT tag_id, post_id FROM new_rows UNION SELECT tag_id, post_id FROM old_rows) r;
    END IF;
    -- only a label at the same (post, tag) can change: most pins have none and cost one index probe
    SELECT array_agg(g.tag_id), array_agg(g.post_id) INTO v_tags, v_posts
    FROM unnest(v_tags, v_posts) AS k(tag_id, post_id)
    JOIN public.tagger_gt_label g ON g.tag_id = k.tag_id AND g.post_id = k.post_id;
    IF v_tags IS NOT NULL THEN
        PERFORM public.tagger_gt_judge(v_tags, v_posts);
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_gt_on_pin() OWNER TO kura;

--
-- Name: tagger_gt_on_review_event(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_on_review_event() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
    v_tags integer[];
    v_posts integer[];
BEGIN
    WITH ev AS (
        INSERT INTO public.tagger_evaluation_audit (event_id, audit_id)
        SELECT id, audit_id FROM new_rows
        WHERE audit_id IS NOT NULL AND source_context #>> '{queue,purpose}' IN ('candidate_evaluation', 'production_precision', 'fixed_evaluation', 'base_comparison', 'boundary_recheck')
        ORDER BY id ON CONFLICT DO NOTHING RETURNING audit_id)
    SELECT array_agg(g.tag_id), array_agg(g.post_id) INTO v_tags, v_posts
    FROM ev JOIN public.post_tag_pin pin ON pin.audit_id = ev.audit_id
    JOIN public.tagger_gt_label g ON g.tag_id = pin.tag_id AND g.post_id = pin.post_id;
    IF v_tags IS NOT NULL THEN
        PERFORM public.tagger_gt_judge(v_tags, v_posts);
    END IF;
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_gt_on_review_event() OWNER TO kura;

--
-- Name: tagger_gt_tag_recount(integer[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_gt_tag_recount(p_tags integer[]) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
    INSERT INTO public.tagger_gt_tag_state (tag_id) SELECT DISTINCT t FROM unnest(p_tags) t WHERE t IS NOT NULL
        ORDER BY t ON CONFLICT (tag_id) DO NOTHING;
    PERFORM 1 FROM public.tagger_gt_tag_state WHERE tag_id = ANY(p_tags) ORDER BY tag_id FOR UPDATE;
    UPDATE public.tagger_gt_tag_state s SET positive = f.positive, negative = f.negative,
           human_positive = f.human_positive, human_negative = f.human_negative, label_hash = f.label_hash,
           changed_at = now()
    FROM (SELECT t.tag_id,
                 count(g.post_id) FILTER (WHERE g.verdict = 'positive')::int AS positive,
                 count(g.post_id) FILTER (WHERE g.verdict = 'negative')::int AS negative,
                 count(g.post_id) FILTER (WHERE g.verdict = 'positive' AND g.derived_from = 'human_correction')::int
                     AS human_positive,
                 count(g.post_id) FILTER (WHERE g.verdict = 'negative' AND g.derived_from = 'human_correction')::int
                     AS human_negative,
                 coalesce(bit_xor(hashtextextended(g.post_id || ':' || g.verdict || ':' || g.derived_from, 0)), 0)
                     AS label_hash
          FROM (SELECT DISTINCT t AS tag_id FROM unnest(p_tags) t) t
          LEFT JOIN public.tagger_gt_label g ON g.tag_id = t.tag_id
               AND NOT EXISTS (SELECT 1 FROM public.tagger_gt_withheld w
                               WHERE w.tag_id = g.tag_id AND w.post_id = g.post_id)
          GROUP BY t.tag_id) f
    WHERE s.tag_id = f.tag_id
      AND (s.positive, s.negative, s.human_positive, s.human_negative, s.label_hash)
          IS DISTINCT FROM (f.positive, f.negative, f.human_positive, f.human_negative, f.label_hash);
END $$;


ALTER FUNCTION public.tagger_gt_tag_recount(p_tags integer[]) OWNER TO kura;

--
-- Name: tagger_head_policy_requires_head_bytes(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_head_policy_requires_head_bytes() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE k text;
        BEGIN
            SELECT kind INTO k FROM public.tagger_artifact
             WHERE content_sha256 = NEW.content_sha256;
            IF k IS DISTINCT FROM 'content_head_bundle' THEN
                RAISE EXCEPTION
                  'tagger_head_policy(%, v%): artifact % は kind=% で head bundle ではない。'
                  ' head として load できないバイトを policy から指すことはできない'
                  ' (分類は tagger/artifact_kind.py、NULL は「未分類」で通さない)',
                  NEW.tag, NEW.patch_version, left(NEW.content_sha256, 12),
                  coalesce(k, 'NULL');
            END IF;
            RETURN NEW;
        END $$;


ALTER FUNCTION public.tagger_head_policy_requires_head_bytes() OWNER TO kura;

--
-- Name: tagger_human_review_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_human_review_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$ BEGIN RAISE EXCEPTION 'human_review_event_immutable'; END $$;


ALTER FUNCTION public.tagger_human_review_immutable() OWNER TO kura;

--
-- Name: tagger_index_review_answer(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_index_review_answer() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
           BEGIN
             INSERT INTO public.tagger_review_member_answer AS current_answer VALUES(NEW.queue_sha256,NEW.post_id,NEW.id,NEW.decision)
             ON CONFLICT (queue_sha256,post_id) DO UPDATE SET event_id=EXCLUDED.event_id,decision=EXCLUDED.decision
             WHERE current_answer.event_id<EXCLUDED.event_id;
             RETURN NEW;
           END $$;


ALTER FUNCTION public.tagger_index_review_answer() OWNER TO kura_reconciler;

--
-- Name: tagger_index_review_set(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_index_review_set() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE
 d jsonb := convert_from(NEW.document,'UTF8')::jsonb;
 p jsonb := d->'source_provenance';
BEGIN
 NEW.schema_version := right(d->>'schema',1)::smallint;
 NEW.frozen_tag_name := d->>'tag';
 NEW.origin := CASE
   WHEN public.tagger_is_lora_review(NEW.queue_sha256,d) THEN 'lora_findings'
   WHEN NEW.schema_version=1 THEN 'legacy'
   ELSE 'lifecycle'
 END;
 NEW.lane := CASE WHEN NEW.origin='lora_findings' THEN 'lora_findings' ELSE 'lifecycle' END;
 NEW.adjudication := public.tagger_is_adjudication(d);
 NEW.review_kind := CASE
   WHEN NEW.adjudication THEN 'adjudication'
   WHEN NEW.purpose='base_comparison' THEN 'blind_comparison'
   WHEN NEW.purpose IN ('candidate_evaluation','production_precision','fixed_evaluation') THEN 'prepublication'
   WHEN NEW.purpose='training_support' THEN 'training_support'
   WHEN NEW.purpose='historical_label_recheck' AND d->>'tag'='child' THEN 'age_check'
   WHEN NEW.origin='lora_findings' THEN 'findings'
   ELSE 'recheck'
 END;
 NEW.supersedes_queue_sha256 := p->>'supersedes_queue_sha256';
 NEW.provenance_kind := p->>'kind';
 NEW.declared_origin := p->>'origin';
 NEW.artifact_sha256 := p->>'artifact_sha256';
 NEW.snapshot_sha256 := p->>'snapshot_sha256';
 NEW.measurement_sha256 := p->>'measurement_sha256';
 RETURN NEW;
END $$;


ALTER FUNCTION public.tagger_index_review_set() OWNER TO kura_reconciler;

--
-- Name: tagger_is_adjudication(jsonb); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_is_adjudication(d jsonb) RETURNS boolean
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    SET search_path TO 'pg_catalog'
    AS $$
            SELECT coalesce(
                d->>'schema'='human-review-set/2'
                AND d->>'purpose'='historical_label_recheck'
                AND jsonb_array_length(d->'post_ids')=1
                AND d->>'frame_sha256'=encode(sha256(convert_to(
                    format('{"kind":"third_reviewer","media":"%s","post_id":%s,"tag":%s}',
                        d->'media_sha256'->>(d->'post_ids'->>0),
                        d->'post_ids'->>0, to_json(d->>'tag')),
                    'UTF8')), 'hex'), false)
        $$;


ALTER FUNCTION public.tagger_is_adjudication(d jsonb) OWNER TO kura_reconciler;

--
-- Name: tagger_is_lora_review(text, jsonb); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_is_lora_review(ref text, d jsonb) RETURNS boolean
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog'
    AS $$
            SELECT coalesce(d->>'purpose'='historical_label_recheck' AND (
                coalesce(d->'source_provenance'->>'origin'='lora_findings', false)
                OR EXISTS (SELECT FROM public.tagger_review_lora_origin
                           WHERE queue_sha256=ref)
            ), false)
        $$;


ALTER FUNCTION public.tagger_is_lora_review(ref text, d jsonb) OWNER TO kura_reconciler;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: tagger_learning_execution; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_learning_execution (
    event_id bigint NOT NULL,
    tag_id integer NOT NULL,
    revision bigint NOT NULL,
    state text NOT NULL,
    failure_count integer NOT NULL,
    retry_after timestamp with time zone,
    pending_payload jsonb,
    payload_sha256 text,
    reason text NOT NULL,
    updated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT tagger_learning_execution_check CHECK (((pending_payload IS NULL) = (payload_sha256 IS NULL))),
    CONSTRAINT tagger_learning_execution_check1 CHECK (((pending_payload IS NULL) OR ((jsonb_typeof(pending_payload) = 'object'::text) AND (octet_length((pending_payload)::text) <= 1048576) AND (payload_sha256 = encode(sha256(convert_to((pending_payload)::text, 'UTF8'::name)), 'hex'::text))))),
    CONSTRAINT tagger_learning_execution_check2 CHECK (((state = 'retry_wait'::text) = (retry_after IS NOT NULL))),
    CONSTRAINT tagger_learning_execution_check3 CHECK (((state <> ALL (ARRAY['registration_pending'::text, 'registered'::text])) OR (pending_payload IS NOT NULL))),
    CONSTRAINT tagger_learning_execution_failure_count_check CHECK (((failure_count >= 0) AND (failure_count <= 1000000))),
    CONSTRAINT tagger_learning_execution_reason_check CHECK ((reason = ANY (ARRAY['started'::text, 'payload_ready'::text, 'child_failed'::text, 'registration_unavailable'::text, 'registration_failed'::text, 'human_hold'::text, 'registered'::text, 'registration_refused'::text, 'settled'::text, 'forgiven'::text, 'dispatched'::text, 'launch'::text, 'oom'::text, 'progress'::text, 'interrupted'::text]))),
    CONSTRAINT tagger_learning_execution_revision_check CHECK ((revision > 0)),
    CONSTRAINT tagger_learning_execution_state_check CHECK ((state = ANY (ARRAY['measuring'::text, 'registration_pending'::text, 'retry_wait'::text, 'registered'::text, 'refused'::text, 'settled'::text])))
);


ALTER TABLE public.tagger_learning_execution OWNER TO kura_reconciler;

--
-- Name: tagger_learning_step(bigint, text, bigint, bigint, text, jsonb); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_learning_step(p_event bigint, p_tag text, p_token bigint, p_revision bigint, p_action text, p_payload jsonb DEFAULT NULL::jsonb) RETURNS public.tagger_learning_execution
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE e public.tagger_lifecycle_event%ROWTYPE; r public.tagger_learning_execution%ROWTYPE;
 latest bigint; ns text; why text; failures integer; retry timestamptz; body jsonb; seen jsonb;
BEGIN
 IF p_event IS NULL OR p_tag IS NULL OR p_token IS NULL OR p_revision IS NULL OR
 p_revision<0 OR p_action IS NULL THEN RAISE EXCEPTION 'learning_input_invalid'; END IF;
 PERFORM public.tagger_check_fencing('lifecycle:'||p_tag,p_token);
 IF NOT EXISTS(SELECT FROM public.tagger_lifecycle_lock
   WHERE scope='lifecycle:'||p_tag AND fencing_token=p_token AND expires_at>clock_timestamp())
 THEN RAISE EXCEPTION 'learning_lease_expired'; END IF;
 SELECT * INTO e FROM public.tagger_lifecycle_event WHERE id=p_event;
 IF NOT FOUND OR e.tag<>p_tag OR e.to_stage<>'training' THEN RAISE EXCEPTION 'learning_event_mismatch'; END IF;
 SELECT * INTO r FROM public.tagger_learning_execution WHERE event_id=p_event FOR UPDATE;
 IF COALESCE(r.revision,0)<>p_revision THEN RAISE EXCEPTION 'learning_revision_changed'; END IF;
 IF r.state IN ('registered','refused','settled') THEN RAISE EXCEPTION 'learning_terminal'; END IF;
 SELECT id INTO latest FROM public.tagger_lifecycle_event WHERE tag_id=e.tag_id ORDER BY occurred_at DESC,id DESC LIMIT 1;
 IF latest<>p_event AND p_action NOT IN ('settle','registered') THEN RAISE EXCEPTION 'learning_event_superseded'; END IF;
 IF r.retry_after>clock_timestamp() AND p_action NOT IN ('registered','settle','forgive','interrupted','oom','progress')
 THEN RAISE EXCEPTION 'learning_backoff_active'; END IF;
 failures:=COALESCE(r.failure_count,0);body:=r.pending_payload;
 IF p_action='start' THEN
  IF p_payload IS NOT NULL OR body IS NOT NULL THEN RAISE EXCEPTION 'learning_payload_pending'; END IF;
  IF r.retry_after>clock_timestamp() THEN RAISE EXCEPTION 'learning_backoff_active'; END IF;
  ns:='measuring';why:='started';
 ELSIF p_action IN ('payload','import') THEN
  IF p_payload IS NULL OR jsonb_typeof(p_payload)<>'object' OR octet_length(p_payload::text)>1048576 OR
   (p_payload->>'tag'=p_tag AND p_payload->'lifecycle_event_id'=to_jsonb(p_event)) IS NOT TRUE
   THEN RAISE EXCEPTION 'learning_payload_invalid'; END IF;
  IF body IS NOT NULL AND body<>p_payload THEN RAISE EXCEPTION 'learning_payload_changed'; END IF;
  IF p_action='import' AND r.state IS NOT NULL THEN RAISE EXCEPTION 'learning_already_started'; END IF;
  IF p_action='payload' AND r.state IS NULL THEN RAISE EXCEPTION 'learning_not_started'; END IF;
  body:=p_payload;ns:='registration_pending';why:='payload_ready';
 ELSIF p_action IN ('child_failed','registration_unavailable','registration_failed','human_hold') THEN
  IF r.state IS NULL OR p_payload IS NOT NULL THEN RAISE EXCEPTION 'learning_not_started'; END IF;
  IF p_action LIKE 'registration_%' AND body IS NULL THEN RAISE EXCEPTION 'learning_payload_missing'; END IF;
  failures:=LEAST(failures+1,1000000);ns:='retry_wait';why:=p_action;
  retry:=clock_timestamp()+make_interval(secs=>CASE WHEN p_action='human_hold' THEN 86400
    ELSE LEAST(1800*power(2,LEAST(failures-1,6)),86400)::integer END);
 ELSIF p_action='registered' THEN
  IF body IS NULL OR NOT EXISTS(SELECT FROM public.tagger_registration_request
    WHERE lifecycle_event_id=p_event AND tag_id=e.tag_id) THEN RAISE EXCEPTION 'learning_registration_missing'; END IF;
  IF EXISTS(SELECT FROM public.tagger_registration_request
    WHERE lifecycle_event_id=p_event AND tag_id=e.tag_id
    AND source_host IS NOT DISTINCT FROM body->>'source_host'
    AND artifact_ref IS NOT DISTINCT FROM body->>'artifact_ref'
    AND artifact_sha256 IS NOT DISTINCT FROM body->>'artifact_sha256'
    AND metrics IS NOT DISTINCT FROM NULLIF(body->'metrics','null'::jsonb)
    AND gt IS NOT DISTINCT FROM NULLIF(body->'gt','null'::jsonb))
  THEN ns:='registered';why:='registered';
  ELSE ns:='refused';why:='registration_refused'; END IF;
 ELSIF p_action='forgive' THEN
  -- A failure caused by Kura's own defect, not by the job (2026-11-29: a stale refusal copy failed seven events).
  -- The count is lowered by the stated amount, the backoff lifted; the event row keeps the reason.
  IF r.state<>'retry_wait' THEN RAISE EXCEPTION 'learning_not_waiting'; END IF;
  IF p_payload IS NULL OR jsonb_typeof(p_payload->'forgive')<>'number' OR (p_payload->>'forgive')::int<0
     OR coalesce(length(p_payload->>'why'),0)<8 THEN RAISE EXCEPTION 'learning_forgive_invalid'; END IF;
  failures:=GREATEST(failures-(p_payload->>'forgive')::int,0);ns:='retry_wait';retry:=clock_timestamp();
  why:='forgiven';
  INSERT INTO public.tagger_learning_forgiveness(event_id,revision,forgiven,why)
  VALUES(p_event,p_revision+1,(p_payload->>'forgive')::int,left(p_payload->>'why',300));
 ELSIF p_action IN ('dispatched','launch','oom','progress') THEN
  -- 0267 (#295): what only the job directory knew (dispatch-intent, launch-attempt, oom, progress) as an observation:
  -- the state, failures, backoff and payload stay as they are; the event row keeps the detail
  IF r.state IS NULL THEN RAISE EXCEPTION 'learning_not_started'; END IF;
  IF p_payload IS NULL OR jsonb_typeof(p_payload)<>'object' OR octet_length(p_payload::text)>65536
  THEN RAISE EXCEPTION 'learning_observation_invalid'; END IF;
  ns:=r.state;why:=p_action;retry:=r.retry_after;seen:=p_payload;
 ELSIF p_action='interrupted' THEN
  -- 0267 (#295): the job was stopped (interrupted.json's stage, counts, host) — the execution settles with that
  -- reason, so the database never stays 'measuring' while the job directory says otherwise (12-06, event 9601)
  IF r.state IS NULL THEN RAISE EXCEPTION 'learning_not_started'; END IF;
  IF p_payload IS NULL OR jsonb_typeof(p_payload)<>'object' OR octet_length(p_payload::text)>65536
  THEN RAISE EXCEPTION 'learning_observation_invalid'; END IF;
  ns:='settled';why:='interrupted';seen:=p_payload;
 ELSIF p_action='refuse' THEN ns:='refused';why:='registration_refused';
 ELSIF p_action='settle' THEN
  IF latest=p_event AND NOT EXISTS(SELECT FROM public.tagger_registration_request WHERE lifecycle_event_id=p_event AND tag_id=e.tag_id)
  THEN RAISE EXCEPTION 'learning_event_still_pending'; END IF;
  ns:='settled';why:='settled';
 ELSE RAISE EXCEPTION 'learning_action_invalid'; END IF;
 IF p_action NOT IN ('payload','import','forgive','dispatched','launch','oom','progress','interrupted') AND p_payload IS NOT NULL
 THEN RAISE EXCEPTION 'learning_unexpected_payload'; END IF;
 INSERT INTO public.tagger_learning_execution(event_id,tag_id,revision,state,failure_count,retry_after,pending_payload,payload_sha256,reason)
 VALUES(p_event,e.tag_id,p_revision+1,ns,failures,retry,body,
  CASE WHEN body IS NULL THEN NULL ELSE encode(sha256(convert_to(body::text,'UTF8')),'hex') END,why)
 ON CONFLICT(event_id) DO UPDATE SET revision=EXCLUDED.revision,state=EXCLUDED.state,
 failure_count=EXCLUDED.failure_count,retry_after=EXCLUDED.retry_after,pending_payload=EXCLUDED.pending_payload,
 payload_sha256=EXCLUDED.payload_sha256,reason=EXCLUDED.reason,updated_at=clock_timestamp() RETURNING * INTO r;
 INSERT INTO public.tagger_learning_execution_event(event_id,revision,state,reason,failure_count,retry_after,payload_sha256,fencing_token,detail)
 VALUES(r.event_id,r.revision,r.state,r.reason,r.failure_count,r.retry_after,r.payload_sha256,p_token,seen);
 RETURN r;
END $$;


ALTER FUNCTION public.tagger_learning_step(p_event bigint, p_tag text, p_token bigint, p_revision bigint, p_action text, p_payload jsonb) OWNER TO kura_reconciler;

--
-- Name: tagger_measurement_anchor_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_measurement_anchor_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
    DECLARE previous text; current_name text;
    BEGIN
        SELECT canonical_body INTO previous FROM public.tagger_measurement_anchor
          WHERE measurement_sha256=NEW.measurement_sha256;
        IF FOUND THEN
            IF previous IS DISTINCT FROM NEW.canonical_body THEN
                RAISE EXCEPTION 'measurement_receipt_collision';
            END IF;
            RETURN NEW;
        END IF;
        SELECT n.name INTO current_name FROM public.tag t
          JOIN public.tag_name n ON n.tag_id=t.id
          WHERE t.id=(NEW.body->>'tag_id')::bigint
          ORDER BY n.ord,n.tag_name_id LIMIT 1 FOR SHARE OF t,n;
        IF NOT FOUND OR current_name IS DISTINCT FROM NEW.body->>'tag' THEN
            RAISE EXCEPTION 'measurement_tag_identity_mismatch';
        END IF;
        RETURN NEW;
    END $$;


ALTER FUNCTION public.tagger_measurement_anchor_guard() OWNER TO kura;

--
-- Name: tagger_measurement_evidence_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_measurement_evidence_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
    DECLARE original jsonb;
    BEGIN
        SELECT body INTO original FROM public.tagger_measurement_anchor
          WHERE measurement_sha256=NEW.measurement_sha256 FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'measurement_anchor_missing'; END IF;
        IF (NEW.body->'report'->>'artifact_sha256' = original->>'artifact_sha256'
            AND NEW.body->'report'->'threshold' = original->'threshold') IS NOT TRUE THEN
            RAISE EXCEPTION 'measurement_anchor_mismatch';
        END IF;
        RETURN NEW;
    END $$;


ALTER FUNCTION public.tagger_measurement_evidence_guard() OWNER TO kura;

--
-- Name: tagger_measurement_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_measurement_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
    BEGIN RAISE EXCEPTION 'measurement_history_immutable'; END $$;


ALTER FUNCTION public.tagger_measurement_immutable() OWNER TO kura;

--
-- Name: tagger_node_state_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_node_state_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tagger_node_state" WHERE host=NEW.host) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tagger_node_state_dup_skip() OWNER TO kura;

--
-- Name: tagger_patch_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_patch_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tagger_patch" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tagger_patch_dup_skip() OWNER TO kura;

--
-- Name: tagger_qualification_evidence_guard(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_qualification_evidence_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
    DECLARE r public.tagger_registration_request%ROWTYPE; expected jsonb;
    BEGIN
        SELECT * INTO r FROM public.tagger_registration_request WHERE id=NEW.registration_id FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'qualification_registration_missing'; END IF;
        expected := jsonb_build_object('id',r.id,'tag',r.tag,'tag_id',r.tag_id,
            'lifecycle_event_id',r.lifecycle_event_id,'artifact_sha256',r.artifact_sha256,
            'metrics',r.metrics,'gt',r.gt);
        IF NEW.context IS DISTINCT FROM expected THEN
            RAISE EXCEPTION 'qualification_context_mismatch';
        END IF;
        RETURN NEW;
    END $$;


ALTER FUNCTION public.tagger_qualification_evidence_guard() OWNER TO kura;

--
-- Name: tagger_qualification_evidence_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_qualification_evidence_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
    BEGIN RAISE EXCEPTION 'qualification_evidence_immutable'; END $$;


ALTER FUNCTION public.tagger_qualification_evidence_immutable() OWNER TO kura;

--
-- Name: tagger_record_lifecycle_event(text, text, text, text, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_record_lifecycle_event(p_tag text, p_from_stage text, p_to_stage text, p_reason text, p_fencing_token bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_id bigint;
        BEGIN
            PERFORM public.tagger_check_fencing('lifecycle:' || p_tag, p_fencing_token);
            INSERT INTO public.tagger_lifecycle_event
                (tag, from_stage, to_stage, reason, actor_db_role, fencing_token)
            VALUES (p_tag, p_from_stage, p_to_stage, p_reason, session_user, p_fencing_token)
            RETURNING id INTO v_id;
            RETURN v_id;
        END;
        $$;


ALTER FUNCTION public.tagger_record_lifecycle_event(p_tag text, p_from_stage text, p_to_stage text, p_reason text, p_fencing_token bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_record_operation(text, text, text, bigint, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_record_operation(p_scope text, p_target_id text, p_operation_type text, p_fencing_token bigint, p_result text DEFAULT NULL::text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_key text;
        BEGIN
            PERFORM public.tagger_check_fencing(p_scope, p_fencing_token);
            v_key := encode(sha256((p_scope || ':' || p_target_id || ':' || p_operation_type)::bytea), 'hex');
            INSERT INTO public.tagger_operation
                (idempotency_key, scope, target_id, operation_type, fencing_token, requested_by, result)
            VALUES (v_key, p_scope, p_target_id, p_operation_type, p_fencing_token, session_user, p_result)
            ON CONFLICT ON CONSTRAINT tagger_operation_scope_target_id_operation_type_key DO NOTHING;
            RETURN FOUND;
        END;
        $$;


ALTER FUNCTION public.tagger_record_operation(p_scope text, p_target_id text, p_operation_type text, p_fencing_token bigint, p_result text) OWNER TO kura_reconciler;

--
-- Name: tagger_register_review_set(bytea); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_register_review_set(raw bytea) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $_$
DECLARE d jsonb; j json; ref text; tid integer; explicit boolean; allowed text[];
 count_ids integer; url_bytes bigint; query_text text; expected jsonb; prov jsonb; old jsonb; purpose text;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('tagger_review_set_registry',0));
 IF raw IS NULL OR octet_length(raw) NOT BETWEEN 1 AND 131072 THEN RAISE EXCEPTION 'review_document_invalid'; END IF;
 j:=convert_from(raw,'UTF8')::json; d:=j::jsonb; ref:=encode(sha256(raw),'hex');
 IF jsonb_typeof(d)<>'object' THEN RAISE EXCEPTION 'review_document_invalid'; END IF;
 explicit:=d->>'schema'='human-review-set/2' OR d->>'schema'='human-review-set/3';
 IF (d->>'schema' IN ('human-review-set/1','human-review-set/2','human-review-set/3')) IS NOT TRUE THEN RAISE EXCEPTION 'review_schema_invalid'; END IF;
 allowed:=ARRAY['schema','tag','purpose','frame_sha256','model_sha256','post_ids'];
 IF explicit THEN allowed:=allowed||ARRAY['source_provenance','media_sha256']; END IF;
 IF (SELECT count(*) FROM json_object_keys(j))<>cardinality(allowed)
   OR EXISTS(SELECT FROM jsonb_object_keys(d) k WHERE NOT k=ANY(allowed))
 THEN RAISE EXCEPTION 'review_keys_invalid'; END IF;
 purpose:=d->>'purpose';
 IF (purpose=ANY(CASE WHEN explicit THEN ARRAY['historical_label_recheck','candidate_evaluation','training_support','fixed_evaluation','production_precision','boundary_recheck','base_comparison']
   ELSE ARRAY['fixed_evaluation','production_precision','training_support','boundary_recheck','candidate_evaluation'] END)) IS NOT TRUE
 THEN RAISE EXCEPTION 'review_purpose_invalid'; END IF;
 IF purpose='base_comparison' AND d->>'schema'<>'human-review-set/3' THEN RAISE EXCEPTION 'review_purpose_invalid'; END IF;
 IF (jsonb_typeof(d->'tag')='string' AND public.tagger_review_tag_valid(d->>'tag') AND jsonb_typeof(d->'frame_sha256')='string' AND d->>'frame_sha256'~'^[a-f0-9]{64}$'
   AND ((jsonb_typeof(d->'model_sha256')='string' AND d->>'model_sha256'~'^[a-f0-9]{64}$') OR
     (d->'model_sha256'='null'::jsonb AND purpose IN ('training_support','historical_label_recheck')))
   AND jsonb_typeof(d->'post_ids')='array') IS NOT TRUE
 THEN RAISE EXCEPTION 'review_identity_invalid'; END IF;
 SELECT tag_id INTO tid FROM public.tag_name WHERE name=d->>'tag' AND ord=0;
 IF tid IS NULL THEN RAISE EXCEPTION 'review_tag_unresolved'; END IF;
 count_ids:=jsonb_array_length(d->'post_ids');
 IF count_ids NOT BETWEEN 1 AND 500 OR EXISTS(SELECT FROM json_array_elements(j->'post_ids') x
    WHERE json_typeof(x)<>'number' OR x::text !~ '^[0-9]+$' OR (x::text)::numeric NOT BETWEEN 1 AND 2147483647)
   OR (SELECT count(DISTINCT x) FROM jsonb_array_elements(d->'post_ids') x)<>count_ids
 THEN RAISE EXCEPTION 'review_population_invalid'; END IF;
 IF NOT explicit THEN
   SELECT 'ids:'||string_agg(id,',' ORDER BY n)||' -locked:'||(d->>'tag')||' -removed:'||(d->>'tag')
   INTO query_text FROM jsonb_array_elements_text(d->'post_ids') WITH ORDINALITY ids(id,n);
   SELECT 4+16+sum(CASE WHEN b BETWEEN 65 AND 90 OR b BETWEEN 97 AND 122 OR b BETWEEN 48 AND 57 OR b IN (32,45,46,95,126)
                       THEN 1 ELSE 3 END)
   INTO url_bytes FROM (SELECT get_byte(v,i) b FROM
     (VALUES(convert_to(query_text,'UTF8')),(convert_to(d->>'tag','UTF8'))) values_to_quote(v),
     LATERAL generate_series(0,octet_length(v)-1) offsets(i)) quoted;
   IF url_bytes>7500 THEN RAISE EXCEPTION 'review_link_too_long'; END IF;
 END IF;
 IF explicit THEN
   prov:=d->'source_provenance';

   IF d->>'schema'='human-review-set/3' THEN
     IF (jsonb_typeof(prov)='object'
       AND (SELECT count(*) FROM json_object_keys(j->'source_provenance'))=3
       AND (SELECT count(*) FROM jsonb_object_keys(prov))=3
       AND ((purpose='candidate_evaluation' AND prov->'kind'='"dedicated_candidate"'::jsonb)
         OR (purpose='base_comparison' AND prov->'kind'='"base_comparison"'::jsonb))
       AND jsonb_typeof(prov->'measurement_sha256')='string'
       AND prov->>'measurement_sha256'~'^[a-f0-9]{64}$'
       AND jsonb_typeof(prov->'snapshot_sha256')='string'
       AND prov->>'snapshot_sha256'~'^[a-f0-9]{64}$'
       AND jsonb_typeof(d->'media_sha256')='object') IS NOT TRUE
     THEN RAISE EXCEPTION 'review_provenance_invalid'; END IF;
   ELSE
   IF (jsonb_typeof(prov)='object' AND jsonb_typeof(d->'media_sha256')='object'
       AND jsonb_typeof(prov->'artifact_sha256')='string' AND prov->>'artifact_sha256'~'^[a-f0-9]{64}$') IS NOT TRUE THEN RAISE EXCEPTION 'review_provenance_invalid'; END IF;
   expected:=jsonb_build_object('kind',CASE purpose WHEN 'candidate_evaluation' THEN 'frozen_candidate_sample'
      WHEN 'training_support' THEN 'frozen_training_support' WHEN 'historical_label_recheck' THEN CASE WHEN prov->>'kind' IN ('priority_boundary','overassigned_recheck','blocked_group_split') THEN prov->>'kind' ELSE 'historical_human_training' END ELSE 'frozen_review_set' END,
      'artifact_sha256',prov->'artifact_sha256');
   IF purpose<>'historical_label_recheck' THEN
     IF (jsonb_typeof(prov->'supersedes_queue_sha256')='string' AND prov->>'supersedes_queue_sha256'~'^[a-f0-9]{64}$') IS NOT TRUE THEN RAISE EXCEPTION 'review_provenance_invalid'; END IF;
     expected:=expected||jsonb_build_object('supersedes_queue_sha256',prov->'supersedes_queue_sha256');
     IF EXISTS(SELECT FROM public.tagger_review_set
       WHERE queue_sha256<>ref AND convert_from(document,'UTF8')::jsonb->'source_provenance'->>'supersedes_queue_sha256'=prov->>'supersedes_queue_sha256')
     THEN RAISE EXCEPTION 'review_supersession_ambiguous'; END IF;
     SELECT convert_from(document,'UTF8')::jsonb INTO old FROM public.tagger_review_set
       WHERE queue_sha256=prov->>'supersedes_queue_sha256';
     IF old IS NULL OR old->>'schema'<>'human-review-set/1'
       OR (old-ARRAY['schema']) IS DISTINCT FROM (d-ARRAY['schema','source_provenance','media_sha256'])
     THEN RAISE EXCEPTION 'review_supersession_invalid'; END IF;
   END IF;
   IF purpose='historical_label_recheck' AND prov->'origin'='"lora_findings"'::jsonb THEN
     expected:=expected||jsonb_build_object('origin','lora_findings');
   END IF;
   IF prov<>expected OR (SELECT count(*) FROM json_object_keys(j->'source_provenance'))<>(SELECT count(*) FROM jsonb_object_keys(expected))
     OR (purpose='training_support' AND d->'model_sha256'<>'null'::jsonb)
   THEN RAISE EXCEPTION 'review_provenance_invalid'; END IF;
   END IF;
   IF (SELECT count(*) FROM json_object_keys(j->'media_sha256'))<>count_ids
     OR (SELECT count(*) FROM jsonb_object_keys(d->'media_sha256'))<>count_ids
     OR EXISTS(SELECT FROM jsonb_array_elements_text(d->'post_ids') id
       WHERE (jsonb_typeof(d->'media_sha256'->id)='string' AND d->'media_sha256'->>id~'^[a-f0-9]{64}$') IS NOT TRUE)
   THEN RAISE EXCEPTION 'review_media_invalid'; END IF;
 END IF;
 ref:=encode(sha256(raw),'hex');
 IF EXISTS(SELECT FROM public.tagger_review_set WHERE queue_sha256=ref) THEN RETURN ref; END IF;
 IF NOT (d->>'schema'='human-review-set/3') AND NOT public.tagger_is_adjudication(d) AND (SELECT count(*) FROM public.tagger_review_set
          WHERE schema_version<>3
            AND NOT adjudication
            AND (review_kind='age_check') = (d->>'purpose'='historical_label_recheck' AND d->>'tag'='child')
            AND (lane='lora_findings') = public.tagger_is_lora_review(ref, d)
    
            AND NOT EXISTS (
                SELECT 1 FROM public.tagger_review_set_retirement r
                WHERE r.queue_sha256=tagger_review_set.queue_sha256
            )
            AND (schema_version=1
               OR EXISTS (
                 SELECT 1 FROM public.tagger_review_set_member m
                 WHERE m.queue_sha256=tagger_review_set.queue_sha256
                   AND (tagger_review_set.purpose NOT IN ('historical_label_recheck','training_support')
                        OR EXISTS (
                          SELECT 1 FROM public.post p WHERE p.id=m.post_id AND p.status='ok'
                            AND NOT EXISTS (
                              SELECT 1 FROM public.post_tag pt
                              JOIN public.tag_name n ON n.tag_id=pt.tag_id AND n.ord=0
                              WHERE pt.post_id=p.id AND n.name='tagger-training-exclude'
                            )
                        ))
    
                   AND NOT EXISTS (
                     SELECT 1 FROM public.tagger_review_member_answer e
                     WHERE e.queue_sha256=m.queue_sha256 AND e.post_id=m.post_id
                   )
               )
            ))>=(CASE WHEN (d->>'purpose'='historical_label_recheck' AND d->>'tag'='child') THEN 4 ELSE 20 END) THEN RAISE EXCEPTION 'review_registry_capacity'; END IF;
 SET CONSTRAINTS tagger_review_set_consistent,tagger_review_member_consistent DEFERRED;
 INSERT INTO public.tagger_review_set(queue_sha256,document,tag_id,purpose,frame_sha256,model_sha256)
 VALUES(ref,raw,tid,purpose,d->>'frame_sha256',d->>'model_sha256');
 INSERT INTO public.tagger_review_set_member(queue_sha256,ordinal,post_id,display_sha256)
 SELECT ref,(n-1)::integer,id::integer,d->'media_sha256'->>id FROM jsonb_array_elements_text(d->'post_ids') WITH ORDINALITY ids(id,n);
 SET CONSTRAINTS tagger_review_set_consistent,tagger_review_member_consistent IMMEDIATE;
 RETURN ref;
END $_$;


ALTER FUNCTION public.tagger_register_review_set(raw bytea) OWNER TO kura_reconciler;

--
-- Name: tagger_release_active_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_release_active_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tagger_release_active" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tagger_release_active_dup_skip() OWNER TO kura;

--
-- Name: tagger_release_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_release_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."tagger_release" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.tagger_release_dup_skip() OWNER TO kura;

--
-- Name: tagger_release_lease(text, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_release_lease(p_scope text, p_fencing_token bigint) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            -- Fencing-matched, idempotent DELETE. The token proves prior
            -- authorized acquisition; no separate allowed_executor check is
            -- needed (and check_fencing is deliberately NOT used here -- it
            -- rejects an expired lease, but releasing an expired-but-un-
            -- reclaimed lease we still hold the token for is legitimate
            -- cleanup, not a stale write).
            DELETE FROM public.tagger_lifecycle_lock
                WHERE scope = p_scope
                  AND holder_agent_id = session_user
                  AND fencing_token = p_fencing_token;
            RETURN FOUND;  -- false == already released / reclaimed by another holder
        END;
        $$;


ALTER FUNCTION public.tagger_release_lease(p_scope text, p_fencing_token bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_review_set_completion_on_event(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_review_set_completion_on_event() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM public.tagger_review_set_completion_refresh(ARRAY(SELECT DISTINCT queue_sha256 FROM new_rows
                                                              WHERE queue_sha256 IS NOT NULL));
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_review_set_completion_on_event() OWNER TO kura;

--
-- Name: tagger_review_set_completion_refresh(text[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_review_set_completion_refresh(p_queues text[]) RETURNS integer
    LANGUAGE sql
    AS $$
    WITH m AS (SELECT queue_sha256, count(*) AS members FROM public.tagger_review_set_member
                WHERE queue_sha256 = ANY(p_queues) GROUP BY 1),
         a AS (SELECT a.queue_sha256, count(*) AS answered, max(e.received_at) AS last_at
                 FROM public.tagger_review_member_answer a JOIN public.tagger_human_review_event e ON e.id = a.event_id
                WHERE a.queue_sha256 = ANY(p_queues) GROUP BY 1),
         ins AS (INSERT INTO public.tagger_review_set_completion (queue_sha256, members, completed_at)
                 SELECT m.queue_sha256, m.members, a.last_at FROM m JOIN a USING (queue_sha256)
                  WHERE a.answered >= m.members
                 ON CONFLICT (queue_sha256) DO NOTHING RETURNING 1)
    SELECT count(*)::int FROM ins
$$;


ALTER FUNCTION public.tagger_review_set_completion_refresh(p_queues text[]) OWNER TO kura;

--
-- Name: tagger_review_set_consistent(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_review_set_consistent() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
       DECLARE q public.tagger_review_set%ROWTYPE; d jsonb; ref text;
       BEGIN
         ref:=NEW.queue_sha256;
         SELECT * INTO q FROM public.tagger_review_set WHERE queue_sha256=ref;
         d:=convert_from(q.document,'UTF8')::jsonb;
         IF (d->>'schema' IN ('human-review-set/1','human-review-set/2','human-review-set/3')
             AND d->>'purpose'=q.purpose AND d->>'frame_sha256'=q.frame_sha256
             AND (d->>'model_sha256') IS NOT DISTINCT FROM q.model_sha256
             AND jsonb_typeof(d->'post_ids')='array') IS NOT TRUE
         THEN RAISE EXCEPTION 'review_set_identity_mismatch'; END IF;
         IF NOT EXISTS(SELECT FROM public.tag_name WHERE tag_id=q.tag_id AND name=d->>'tag' AND ord=0)
         THEN RAISE EXCEPTION 'review_set_tag_mismatch'; END IF;
         IF (SELECT count(*) FROM public.tagger_review_set_member WHERE queue_sha256=ref)
              <>jsonb_array_length(d->'post_ids')
           OR EXISTS(SELECT FROM public.tagger_review_set_member m WHERE m.queue_sha256=ref
             AND (to_jsonb(m.post_id) IS DISTINCT FROM d->'post_ids'->m.ordinal
              OR m.display_sha256 IS DISTINCT FROM d->'media_sha256'->>m.post_id::text))
         THEN RAISE EXCEPTION 'review_set_population_mismatch'; END IF;
         RETURN NULL;
       END $$;


ALTER FUNCTION public.tagger_review_set_consistent() OWNER TO kura_reconciler;

--
-- Name: tagger_review_set_immutable(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_review_set_immutable() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
        BEGIN RAISE EXCEPTION 'review_set_immutable'; END $$;


ALTER FUNCTION public.tagger_review_set_immutable() OWNER TO kura_reconciler;

--
-- Name: tagger_review_set_progress_on_event(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_review_set_progress_on_event() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM public.tagger_review_set_progress_refresh(ARRAY(SELECT DISTINCT queue_sha256 FROM new_rows
                                                            WHERE queue_sha256 IS NOT NULL));
    RETURN NULL;
END $$;


ALTER FUNCTION public.tagger_review_set_progress_on_event() OWNER TO kura;

--
-- Name: tagger_review_set_progress_refresh(text[]); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_review_set_progress_refresh(p_queues text[]) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE n integer;
BEGIN
    IF p_queues IS NULL OR cardinality(p_queues) = 0 THEN RETURN 0; END IF;
    -- a row for every touched set that has members (a new set's first answer creates it)
    INSERT INTO public.tagger_review_set_progress (queue_sha256, members, answered)
    SELECT m.queue_sha256, count(*), 0 FROM public.tagger_review_set_member m
     WHERE m.queue_sha256 = ANY(p_queues) GROUP BY 1
    ON CONFLICT (queue_sha256) DO NOTHING;
    -- one recount per set at a time: the second transaction waits here for the first to commit
    PERFORM 1 FROM public.tagger_review_set_progress
      WHERE queue_sha256 = ANY(p_queues) ORDER BY queue_sha256 FOR UPDATE;
    -- a fresh snapshot (a new statement in a volatile function): every committed answer is counted
    WITH a AS (
        SELECT a.queue_sha256, count(*) AS answered, max(e.received_at) AS last_at
          FROM public.tagger_review_member_answer a JOIN public.tagger_human_review_event e ON e.id = a.event_id
         WHERE a.queue_sha256 = ANY(p_queues) GROUP BY 1)
    UPDATE public.tagger_review_set_progress p
       SET answered = coalesce(a.answered, 0),
           completed_at = CASE WHEN coalesce(a.answered, 0) >= p.members THEN coalesce(p.completed_at, a.last_at) END,
           recounted_at = now()
      FROM (SELECT unnest(p_queues) AS queue_sha256) q LEFT JOIN a USING (queue_sha256)
     WHERE p.queue_sha256 = q.queue_sha256;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;


ALTER FUNCTION public.tagger_review_set_progress_refresh(p_queues text[]) OWNER TO kura;

--
-- Name: tagger_review_tag_valid(text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_review_tag_valid(value text) RETURNS boolean
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    SET search_path TO 'pg_catalog'
    AS $$
      SELECT value IS NOT NULL AND char_length(value) BETWEEN 1 AND 200 AND NOT EXISTS(
        SELECT FROM generate_series(1,char_length(value)) n
        WHERE NOT ('{[33,127),[161,173),[174,888),[890,896),[900,907),[908,909),[910,930),[931,1328),[1329,1367),[1369,1419),[1421,1424),[1425,1480),[1488,1515),[1519,1525),[1542,1564),[1565,1757),[1758,1806),[1808,1867),[1869,1970),[1984,2043),[2045,2094),[2096,2111),[2112,2140),[2142,2143),[2144,2155),[2160,2191),[2199,2274),[2275,2436),[2437,2445),[2447,2449),[2451,2473),[2474,2481),[2482,2483),[2486,2490),[2492,2501),[2503,2505),[2507,2511),[2519,2520),[2524,2526),[2527,2532),[2534,2559),[2561,2564),[2565,2571),[2575,2577),[2579,2601),[2602,2609),[2610,2612),[2613,2615),[2616,2618),[2620,2621),[2622,2627),[2631,2633),[2635,2638),[2641,2642),[2649,2653),[2654,2655),[2662,2679),[2689,2692),[2693,2702),[2703,2706),[2707,2729),[2730,2737),[2738,2740),[2741,2746),[2748,2758),[2759,2762),[2763,2766),[2768,2769),[2784,2788),[2790,2802),[2809,2816),[2817,2820),[2821,2829),[2831,2833),[2835,2857),[2858,2865),[2866,2868),[2869,2874),[2876,2885),[2887,2889),[2891,2894),[2901,2904),[2908,2910),[2911,2916),[2918,2936),[2946,2948),[2949,2955),[2958,2961),[2962,2966),[2969,2971),[2972,2973),[2974,2976),[2979,2981),[2984,2987),[2990,3002),[3006,3011),[3014,3017),[3018,3022),[3024,3025),[3031,3032),[3046,3067),[3072,3085),[3086,3089),[3090,3113),[3114,3130),[3132,3141),[3142,3145),[3146,3150),[3157,3159),[3160,3163),[3165,3166),[3168,3172),[3174,3184),[3191,3213),[3214,3217),[3218,3241),[3242,3252),[3253,3258),[3260,3269),[3270,3273),[3274,3278),[3285,3287),[3293,3295),[3296,3300),[3302,3312),[3313,3316),[3328,3341),[3342,3345),[3346,3397),[3398,3401),[3402,3408),[3412,3428),[3430,3456),[3457,3460),[3461,3479),[3482,3506),[3507,3516),[3517,3518),[3520,3527),[3530,3531),[3535,3541),[3542,3543),[3544,3552),[3558,3568),[3570,3573),[3585,3643),[3647,3676),[3713,3715),[3716,3717),[3718,3723),[3724,3748),[3749,3750),[3751,3774),[3776,3781),[3782,3783),[3784,3791),[3792,3802),[3804,3808),[3840,3912),[3913,3949),[3953,3992),[3993,4029),[4030,4045),[4046,4059),[4096,4294),[4295,4296),[4301,4302),[4304,4681),[4682,4686),[4688,4695),[4696,4697),[4698,4702),[4704,4745),[4746,4750),[4752,4785),[4786,4790),[4792,4799),[4800,4801),[4802,4806),[4808,4823),[4824,4881),[4882,4886),[4888,4955),[4957,4989),[4992,5018),[5024,5110),[5112,5118),[5120,5760),[5761,5789),[5792,5881),[5888,5910),[5919,5943),[5952,5972),[5984,5997),[5998,6001),[6002,6004),[6016,6110),[6112,6122),[6128,6138),[6144,6158),[6159,6170),[6176,6265),[6272,6315),[6320,6390),[6400,6431),[6432,6444),[6448,6460),[6464,6465),[6468,6510),[6512,6517),[6528,6572),[6576,6602),[6608,6619),[6622,6684),[6686,6751),[6752,6781),[6783,6794),[6800,6810),[6816,6830),[6832,6863),[6912,6989),[6990,7156),[7164,7224),[7227,7242),[7245,7307),[7312,7355),[7357,7368),[7376,7419),[7424,7958),[7960,7966),[7968,8006),[8008,8014),[8016,8024),[8025,8026),[8027,8028),[8029,8030),[8031,8062),[8064,8117),[8118,8133),[8134,8148),[8150,8156),[8157,8176),[8178,8181),[8182,8191),[8208,8232),[8240,8287),[8304,8306),[8308,8335),[8336,8349),[8352,8385),[8400,8433),[8448,8588),[8592,9258),[9280,9291),[9312,11124),[11126,11158),[11159,11508),[11513,11558),[11559,11560),[11565,11566),[11568,11624),[11631,11633),[11647,11671),[11680,11687),[11688,11695),[11696,11703),[11704,11711),[11712,11719),[11720,11727),[11728,11735),[11736,11743),[11744,11870),[11904,11930),[11931,12020),[12032,12246),[12272,12288),[12289,12352),[12353,12439),[12441,12544),[12549,12592),[12593,12687),[12688,12774),[12783,12831),[12832,42125),[42128,42183),[42192,42540),[42560,42744),[42752,42958),[42960,42962),[42963,42964),[42965,42973),[42994,43053),[43056,43066),[43072,43128),[43136,43206),[43214,43226),[43232,43348),[43359,43389),[43392,43470),[43471,43482),[43486,43519),[43520,43575),[43584,43598),[43600,43610),[43612,43715),[43739,43767),[43777,43783),[43785,43791),[43793,43799),[43808,43815),[43816,43823),[43824,43884),[43888,44014),[44016,44026),[44032,55204),[55216,55239),[55243,55292),[63744,64110),[64112,64218),[64256,64263),[64275,64280),[64285,64311),[64312,64317),[64318,64319),[64320,64322),[64323,64325),[64326,64451),[64467,64912),[64914,64968),[64975,64976),[65008,65050),[65056,65107),[65108,65127),[65128,65132),[65136,65141),[65142,65277),[65281,65471),[65474,65480),[65482,65488),[65490,65496),[65498,65501),[65504,65511),[65512,65519),[65532,65534),[65536,65548),[65549,65575),[65576,65595),[65596,65598),[65599,65614),[65616,65630),[65664,65787),[65792,65795),[65799,65844),[65847,65935),[65936,65949),[65952,65953),[66000,66046),[66176,66205),[66208,66257),[66272,66300),[66304,66340),[66349,66379),[66384,66427),[66432,66462),[66463,66500),[66504,66518),[66560,66718),[66720,66730),[66736,66772),[66776,66812),[66816,66856),[66864,66916),[66927,66939),[66940,66955),[66956,66963),[66964,66966),[66967,66978),[66979,66994),[66995,67002),[67003,67005),[67008,67060),[67072,67383),[67392,67414),[67424,67432),[67456,67462),[67463,67505),[67506,67515),[67584,67590),[67592,67593),[67594,67638),[67639,67641),[67644,67645),[67647,67670),[67671,67743),[67751,67760),[67808,67827),[67828,67830),[67835,67868),[67871,67898),[67903,67904),[67968,68024),[68028,68048),[68050,68100),[68101,68103),[68108,68116),[68117,68120),[68121,68150),[68152,68155),[68159,68169),[68176,68185),[68192,68256),[68288,68327),[68331,68343),[68352,68406),[68409,68438),[68440,68467),[68472,68498),[68505,68509),[68521,68528),[68608,68681),[68736,68787),[68800,68851),[68858,68904),[68912,68922),[68928,68966),[68969,68998),[69006,69008),[69216,69247),[69248,69290),[69291,69294),[69296,69298),[69314,69317),[69372,69416),[69424,69466),[69488,69514),[69552,69580),[69600,69623),[69632,69710),[69714,69750),[69759,69821),[69822,69827),[69840,69865),[69872,69882),[69888,69941),[69942,69960),[69968,70007),[70016,70112),[70113,70133),[70144,70162),[70163,70210),[70272,70279),[70280,70281),[70282,70286),[70287,70302),[70303,70314),[70320,70379),[70384,70394),[70400,70404),[70405,70413),[70415,70417),[70419,70441),[70442,70449),[70450,70452),[70453,70458),[70459,70469),[70471,70473),[70475,70478),[70480,70481),[70487,70488),[70493,70500),[70502,70509),[70512,70517),[70528,70538),[70539,70540),[70542,70543),[70544,70582),[70583,70593),[70594,70595),[70597,70598),[70599,70603),[70604,70614),[70615,70617),[70625,70627),[70656,70748),[70749,70754),[70784,70856),[70864,70874),[71040,71094),[71096,71134),[71168,71237),[71248,71258),[71264,71277),[71296,71354),[71360,71370),[71376,71396),[71424,71451),[71453,71468),[71472,71495),[71680,71740),[71840,71923),[71935,71943),[71945,71946),[71948,71956),[71957,71959),[71960,71990),[71991,71993),[71995,72007),[72016,72026),[72096,72104),[72106,72152),[72154,72165),[72192,72264),[72272,72355),[72368,72441),[72448,72458),[72640,72674),[72688,72698),[72704,72713),[72714,72759),[72760,72774),[72784,72813),[72816,72848),[72850,72872),[72873,72887),[72960,72967),[72968,72970),[72971,73015),[73018,73019),[73020,73022),[73023,73032),[73040,73050),[73056,73062),[73063,73065),[73066,73103),[73104,73106),[73107,73113),[73120,73130),[73440,73465),[73472,73489),[73490,73531),[73534,73563),[73648,73649),[73664,73714),[73727,74650),[74752,74863),[74864,74869),[74880,75076),[77712,77811),[77824,78896),[78912,78934),[78944,82939),[82944,83527),[90368,90426),[92160,92729),[92736,92767),[92768,92778),[92782,92863),[92864,92874),[92880,92910),[92912,92918),[92928,92998),[93008,93018),[93019,93026),[93027,93048),[93053,93072),[93504,93562),[93760,93851),[93952,94027),[94031,94088),[94095,94112),[94176,94181),[94192,94194),[94208,100344),[100352,101590),[101631,101641),[110576,110580),[110581,110588),[110589,110591),[110592,110883),[110898,110899),[110928,110931),[110933,110934),[110948,110952),[110960,111356),[113664,113771),[113776,113789),[113792,113801),[113808,113818),[113820,113824),[117760,118010),[118016,118452),[118528,118574),[118576,118599),[118608,118724),[118784,119030),[119040,119079),[119081,119155),[119163,119275),[119296,119366),[119488,119508),[119520,119540),[119552,119639),[119648,119673),[119808,119893),[119894,119965),[119966,119968),[119970,119971),[119973,119975),[119977,119981),[119982,119994),[119995,119996),[119997,120004),[120005,120070),[120071,120075),[120077,120085),[120086,120093),[120094,120122),[120123,120127),[120128,120133),[120134,120135),[120138,120145),[120146,120486),[120488,120780),[120782,121484),[121499,121504),[121505,121520),[122624,122655),[122661,122667),[122880,122887),[122888,122905),[122907,122914),[122915,122917),[122918,122923),[122928,122990),[123023,123024),[123136,123181),[123184,123198),[123200,123210),[123214,123216),[123536,123567),[123584,123642),[123647,123648),[124112,124154),[124368,124411),[124415,124416),[124896,124903),[124904,124908),[124909,124911),[124912,124927),[124928,125125),[125127,125143),[125184,125260),[125264,125274),[125278,125280),[126065,126133),[126209,126270),[126464,126468),[126469,126496),[126497,126499),[126500,126501),[126503,126504),[126505,126515),[126516,126520),[126521,126522),[126523,126524),[126530,126531),[126535,126536),[126537,126538),[126539,126540),[126541,126544),[126545,126547),[126548,126549),[126551,126552),[126553,126554),[126555,126556),[126557,126558),[126559,126560),[126561,126563),[126564,126565),[126567,126571),[126572,126579),[126580,126584),[126585,126589),[126590,126591),[126592,126602),[126603,126620),[126625,126628),[126629,126634),[126635,126652),[126704,126706),[126976,127020),[127024,127124),[127136,127151),[127153,127168),[127169,127184),[127185,127222),[127232,127406),[127462,127491),[127504,127548),[127552,127561),[127568,127570),[127584,127590),[127744,128728),[128732,128749),[128752,128765),[128768,128887),[128891,128986),[128992,129004),[129008,129009),[129024,129036),[129040,129096),[129104,129114),[129120,129160),[129168,129198),[129200,129212),[129216,129218),[129280,129620),[129632,129646),[129648,129661),[129664,129674),[129679,129735),[129742,129757),[129759,129770),[129776,129785),[129792,129939),[129940,130042),[131072,173792),[173824,177978),[177984,178206),[178208,183970),[183984,191457),[191472,192094),[194560,195102),[196608,201547),[201552,205744),[917760,918000)}'::int4multirange @> ascii(substr(value,n,1))))
    $$;


ALTER FUNCTION public.tagger_review_tag_valid(value text) OWNER TO kura_reconciler;

--
-- Name: tagger_set_reconciler_pause(boolean, text, bigint); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_set_reconciler_pause(p_paused boolean, p_halt_reason text, p_fencing_token bigint) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            PERFORM public.tagger_check_fencing('reconciler-control', p_fencing_token);
            UPDATE public.tagger_reconciler_state
                SET paused = p_paused, halt_reason = p_halt_reason,
                    updated_at = now(), updated_by = session_user
                WHERE id = true;
        END;
        $$;


ALTER FUNCTION public.tagger_set_reconciler_pause(p_paused boolean, p_halt_reason text, p_fencing_token bigint) OWNER TO kura_reconciler;

--
-- Name: tagger_tag_id_of(text); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_tag_id_of(p_name text) RETURNS integer
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'public'
    AS $$
            SELECT tag_id FROM public.tag_name WHERE name = p_name
        $$;


ALTER FUNCTION public.tagger_tag_id_of(p_name text) OWNER TO kura;

--
-- Name: tagger_tag_name_of(integer); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.tagger_tag_name_of(p_tag_id integer) RETURNS text
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'public'
    AS $$
            SELECT name FROM public.tag_name
            WHERE tag_id = p_tag_id ORDER BY ord LIMIT 1
        $$;


ALTER FUNCTION public.tagger_tag_name_of(p_tag_id integer) OWNER TO kura;

--
-- Name: tagger_upsert_heartbeat(text, text, text, bigint, integer, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $_$
 SELECT public.tagger_upsert_heartbeat($1,$2,$3,$4,$5,$6,$7,NULL::text)
$_$;


ALTER FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text) OWNER TO kura_reconciler;

--
-- Name: tagger_upsert_heartbeat(text, text, text, bigint, integer, text, text, text); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text, p_receipt text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        BEGIN
            IF session_user NOT IN (SELECT db_role FROM public.tagger_allowed_executor WHERE scope = 'worker-heartbeat') THEN
                RAISE EXCEPTION 'tagger_upsert_heartbeat: session_user % is not an allowed executor for scope worker-heartbeat',
                    session_user;
            END IF;
            IF p_receipt IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.tagger_execution_receipt WHERE receipt_sha256=p_receipt
                AND body->>'host'=p_host AND body->>'profile'=p_profile
                AND body->>'release_id'=p_release_id::text) THEN
                RAISE EXCEPTION 'execution_receipt_context';
            END IF;
            INSERT INTO public.tagger_worker_heartbeat
                (worker_id, host, profile, generation, release_id, provider, model_sha256, reported_at, execution_receipt_sha256)
            VALUES (p_worker_id, p_host, p_profile, p_generation, p_release_id, p_provider, p_model_sha256, now(), p_receipt)
            ON CONFLICT (worker_id) DO UPDATE SET
                host = EXCLUDED.host, profile = EXCLUDED.profile,
                generation = EXCLUDED.generation, release_id = EXCLUDED.release_id,
                provider = EXCLUDED.provider, model_sha256 = EXCLUDED.model_sha256,
                reported_at = EXCLUDED.reported_at, execution_receipt_sha256 = EXCLUDED.execution_receipt_sha256;
        END;
        $$;


ALTER FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text, p_receipt text) OWNER TO kura_reconciler;

--
-- Name: trg_post_reset_dups_before_delete(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_post_reset_dups_before_delete() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
      PERFORM public.post_work_mark(ARRAY[OLD.id]);   -- #284
      UPDATE post SET status = 'pending', duplicate_of = NULL, data = NULL,
                      thumbnail = NULL, media_location = NULL, perceptual_distance = NULL
       WHERE duplicate_of = OLD.id;
      RETURN OLD;
    END; $$;


ALTER FUNCTION public.trg_post_reset_dups_before_delete() OWNER TO kura;

--
-- Name: trg_post_tagging_work_mirror(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.trg_post_tagging_work_mirror() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO public.post_tagging_work AS w (post_id, status, lease_until, attempts, last_error)
        VALUES (NEW.id,
                CASE WHEN NEW.type IN ('image', 'animation', 'video') THEN 'pending' ELSE 'skipped' END,
                NULL, 0, NULL)
        ON CONFLICT (post_id) DO UPDATE
           SET status = EXCLUDED.status, lease_until = NULL, attempts = 0, last_error = NULL;
    END IF;
    RETURN NULL;
END;
$$;


ALTER FUNCTION public.trg_post_tagging_work_mirror() OWNER TO kura_reconciler;

--
-- Name: trg_tagger_governed_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_tagger_governed_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF current_user <> 'kura_reconciler' THEN
                RAISE EXCEPTION
                    'table % is governed: direct % from role % is not permitted, use a governed function',
                    TG_TABLE_NAME, TG_OP, current_user;
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.trg_tagger_governed_only() OWNER TO kura;

--
-- Name: trg_tagger_lifecycle_event_edge_check(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_tagger_lifecycle_event_edge_check() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE
            edge_kind text;
            from_rank integer;
            to_rank integer;
        BEGIN
            SELECT kind INTO edge_kind FROM tagger_stage_transition
                WHERE from_stage IS NOT DISTINCT FROM NEW.from_stage AND to_stage = NEW.to_stage;
            IF edge_kind IS NULL THEN
                RAISE EXCEPTION 'tagger_lifecycle_event: % -> % is not an allowed transition edge',
                    NEW.from_stage, NEW.to_stage;
            END IF;
            IF NEW.from_stage IS NOT NULL THEN
                SELECT rank INTO from_rank FROM tagger_stage WHERE stage = NEW.from_stage;
                SELECT rank INTO to_rank FROM tagger_stage WHERE stage = NEW.to_stage;
                IF edge_kind = 'advance' AND to_rank <= from_rank THEN
                    RAISE EXCEPTION 'tagger_lifecycle_event: advance edge % -> % is not rank-increasing',
                        NEW.from_stage, NEW.to_stage;
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;


ALTER FUNCTION public.trg_tagger_lifecycle_event_edge_check() OWNER TO kura;

--
-- Name: trg_tagger_release_immutable(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_tagger_release_immutable() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'tagger_release rows are immutable (id=%): UPDATE/DELETE not permitted', OLD.id;
        END;
        $$;


ALTER FUNCTION public.trg_tagger_release_immutable() OWNER TO kura;

--
-- Name: trg_tcd_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_tcd_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION
                'tagger_candidate_disposition is append-only: % is not permitted, record a new decision row',
                TG_OP;
        END; $$;


ALTER FUNCTION public.trg_tcd_append_only() OWNER TO kura;

--
-- Name: trg_tce_append_only(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.trg_tce_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION
                'tagger_candidate_event is append-only: % is not permitted', TG_OP;
        END; $$;


ALTER FUNCTION public.trg_tce_append_only() OWNER TO kura;

--
-- Name: trg_tts_append_only(); Type: FUNCTION; Schema: public; Owner: kura_reconciler
--

CREATE FUNCTION public.trg_tts_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        RAISE EXCEPTION
            'tagger_tag_source is append-only: % is not permitted, record a new row', TG_OP;
    END; $$;


ALTER FUNCTION public.trg_tts_append_only() OWNER TO kura_reconciler;

--
-- Name: user_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.user_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."user" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.user_dup_skip() OWNER TO kura;

--
-- Name: user_token_dup_skip(); Type: FUNCTION; Schema: public; Owner: kura
--

CREATE FUNCTION public.user_token_dup_skip() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_catalog'
    AS $$
BEGIN
    -- origin (app write) passes through so real UNIQUE / ON CONFLICT apply;
    -- only apply-worker ('replica') and tablesync ('local') dedup.
    IF current_setting('session_replication_role', true) = 'origin' THEN RETURN NEW; END IF;
    IF EXISTS (SELECT 1 FROM public."user_token" WHERE id=NEW.id) THEN RETURN NULL; END IF;
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.user_token_dup_skip() OWNER TO kura;

--
-- Name: actor; Type: TABLE; Schema: claim_storage; Owner: kura
--

CREATE TABLE claim_storage.actor (
    id bigint NOT NULL,
    actor_id text NOT NULL
);


ALTER TABLE claim_storage.actor OWNER TO kura;

--
-- Name: TABLE actor; Type: COMMENT; Schema: claim_storage; Owner: kura
--

COMMENT ON TABLE claim_storage.actor IS 'Exact legacy source identity, not an inferred model version or human account';


--
-- Name: actor_id_seq; Type: SEQUENCE; Schema: claim_storage; Owner: kura
--

ALTER TABLE claim_storage.actor ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME claim_storage.actor_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: claim; Type: TABLE; Schema: claim_storage; Owner: kura
--

CREATE TABLE claim_storage.claim (
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    actor_key bigint NOT NULL,
    claimed_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE claim_storage.claim OWNER TO kura;

--
-- Name: migration; Type: TABLE; Schema: claim_storage; Owner: kura
--

CREATE TABLE claim_storage.migration (
    singleton boolean DEFAULT true NOT NULL,
    phase text DEFAULT 'copying'::text NOT NULL,
    cursor_post integer DEFAULT '-2147483648'::integer NOT NULL,
    cursor_tag integer DEFAULT '-2147483648'::integer NOT NULL,
    cursor_actor text DEFAULT ''::text NOT NULL,
    copied_rows bigint DEFAULT 0 NOT NULL,
    verified_through integer DEFAULT '-2147483648'::integer NOT NULL,
    updated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT migration_phase_check CHECK ((phase = ANY (ARRAY['copying'::text, 'verifying'::text, 'ready'::text, 'active'::text]))),
    CONSTRAINT migration_singleton_check CHECK (singleton)
);


ALTER TABLE claim_storage.migration OWNER TO kura;

--
-- Name: asset; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.asset (
    id bigint NOT NULL,
    uuid uuid DEFAULT gen_random_uuid() NOT NULL,
    owner_id integer NOT NULL,
    blob_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE collector_next.asset OWNER TO kura;

--
-- Name: asset_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.asset ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.asset_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: asset_label_state; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.asset_label_state (
    asset_id bigint NOT NULL,
    owner_id integer NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    positive_count integer DEFAULT 0 NOT NULL,
    last_observed_at timestamp with time zone DEFAULT '1970-01-01 09:00:00+09'::timestamp with time zone NOT NULL,
    policy_id smallint DEFAULT 1 NOT NULL,
    CONSTRAINT asset_label_state_positive_count_check CHECK (((positive_count >= 0) AND (positive_count <= 128))),
    CONSTRAINT asset_label_state_revision_check CHECK ((revision >= 0))
);


ALTER TABLE collector_next.asset_label_state OWNER TO kura;

--
-- Name: blob; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.blob (
    id bigint NOT NULL,
    sha256 bytea NOT NULL,
    byte_size bigint NOT NULL,
    CONSTRAINT blob_byte_size_check CHECK ((byte_size > 0)),
    CONSTRAINT blob_sha256_check CHECK ((octet_length(sha256) = 32))
);


ALTER TABLE collector_next.blob OWNER TO kura;

--
-- Name: blob_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.blob ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.blob_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: blob_location; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.blob_location (
    blob_id bigint NOT NULL,
    storage_key text NOT NULL
);


ALTER TABLE collector_next.blob_location OWNER TO kura;

--
-- Name: collection; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.collection (
    id bigint NOT NULL,
    owner_id integer NOT NULL,
    title text NOT NULL,
    request_key uuid NOT NULL,
    CONSTRAINT collection_title_check CHECK (((length(title) >= 1) AND (length(title) <= 200)))
);


ALTER TABLE collector_next.collection OWNER TO kura;

--
-- Name: collection_entry; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.collection_entry (
    id bigint NOT NULL,
    owner_id integer NOT NULL,
    collection_id bigint NOT NULL,
    asset_id bigint NOT NULL,
    "position" bigint NOT NULL,
    CONSTRAINT collection_entry_position_check CHECK (("position" > 0))
);


ALTER TABLE collector_next.collection_entry OWNER TO kura;

--
-- Name: collection_entry_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.collection_entry ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.collection_entry_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: collection_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.collection ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.collection_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: import_item; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.import_item (
    owner_id integer NOT NULL,
    operation_key uuid NOT NULL,
    "position" integer NOT NULL,
    request_key uuid NOT NULL,
    original_name character varying(255) NOT NULL,
    relative_path text,
    byte_size bigint NOT NULL,
    sha256 bytea,
    collection_id bigint,
    collection_position bigint,
    state smallint DEFAULT 0 NOT NULL,
    error_code text,
    error_message character varying(500),
    CONSTRAINT import_item_byte_size_check CHECK ((byte_size >= 0)),
    CONSTRAINT import_item_check CHECK (((collection_id IS NULL) = (collection_position IS NULL))),
    CONSTRAINT import_item_check1 CHECK (((sha256 IS NOT NULL) OR (state = 2))),
    CONSTRAINT import_item_collection_position_check CHECK ((collection_position > 0)),
    CONSTRAINT import_item_position_check CHECK (("position" > 0)),
    CONSTRAINT import_item_sha256_check CHECK (((sha256 IS NULL) OR (octet_length(sha256) = 32))),
    CONSTRAINT import_item_state_check CHECK ((state = ANY (ARRAY[0, 1, 2])))
);


ALTER TABLE collector_next.import_item OWNER TO kura;

--
-- Name: import_operation; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.import_operation (
    owner_id integer NOT NULL,
    request_key uuid NOT NULL,
    fingerprint bytea NOT NULL,
    item_count integer NOT NULL,
    registered_count integer DEFAULT 0 NOT NULL,
    rejected_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT import_operation_check CHECK (((registered_count + rejected_count) <= item_count)),
    CONSTRAINT import_operation_fingerprint_check CHECK ((octet_length(fingerprint) = 32)),
    CONSTRAINT import_operation_item_count_check CHECK (((item_count >= 1) AND (item_count <= 10000))),
    CONSTRAINT import_operation_registered_count_check CHECK ((registered_count >= 0)),
    CONSTRAINT import_operation_rejected_count_check CHECK ((rejected_count >= 0))
);


ALTER TABLE collector_next.import_operation OWNER TO kura;

--
-- Name: label_head; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_head (
    owner_id integer NOT NULL,
    asset_id bigint NOT NULL,
    tag_id bigint NOT NULL,
    observation_id bigint NOT NULL,
    present boolean NOT NULL
);


ALTER TABLE collector_next.label_head OWNER TO kura;

--
-- Name: label_observation; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_observation (
    id bigint NOT NULL,
    owner_id integer NOT NULL,
    asset_id bigint NOT NULL,
    tag_id bigint NOT NULL,
    producer_id bigint NOT NULL,
    request_key uuid NOT NULL,
    present boolean NOT NULL,
    prior_present boolean NOT NULL,
    based_on_id bigint,
    observed_at timestamp with time zone NOT NULL
);


ALTER TABLE collector_next.label_observation OWNER TO kura;

--
-- Name: label_observation_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.label_observation ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.label_observation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: label_operation; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_operation (
    owner_id integer NOT NULL,
    request_key uuid NOT NULL,
    fingerprint bytea NOT NULL,
    producer_id bigint NOT NULL,
    asset_count integer NOT NULL,
    tag_count integer NOT NULL,
    policy_id smallint DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT label_operation_asset_count_check CHECK (((asset_count >= 1) AND (asset_count <= 100))),
    CONSTRAINT label_operation_fingerprint_check CHECK ((octet_length(fingerprint) = 32)),
    CONSTRAINT label_operation_tag_count_check CHECK (((tag_count >= 1) AND (tag_count <= 16)))
);


ALTER TABLE collector_next.label_operation OWNER TO kura;

--
-- Name: label_policy; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_policy (
    id smallint NOT NULL,
    version text NOT NULL
);


ALTER TABLE collector_next.label_policy OWNER TO kura;

--
-- Name: label_producer; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_producer (
    id bigint NOT NULL,
    owner_id integer NOT NULL,
    kind_id smallint CONSTRAINT label_producer_kind_id_not_null1 NOT NULL,
    reference text NOT NULL,
    version text NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    CONSTRAINT label_producer_origin_check CHECK (((origin = ''::text) OR (origin ~ '^(unknown:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'::text)))
);


ALTER TABLE collector_next.label_producer OWNER TO kura;

--
-- Name: COLUMN label_producer.origin; Type: COMMENT; Schema: collector_next; Owner: kura
--

COMMENT ON COLUMN collector_next.label_producer.origin IS 'empty = this library; a library id = evidence restored from that library; unknown:<export id> = from a package that did not say';


--
-- Name: label_producer_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.label_producer ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.label_producer_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: label_producer_kind; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_producer_kind (
    id smallint NOT NULL,
    name text NOT NULL
);


ALTER TABLE collector_next.label_producer_kind OWNER TO kura;

--
-- Name: label_target; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.label_target (
    owner_id integer NOT NULL,
    request_key uuid NOT NULL,
    asset_id bigint NOT NULL,
    before_revision bigint NOT NULL,
    after_revision bigint NOT NULL,
    CONSTRAINT label_target_before_revision_check CHECK ((before_revision >= 0)),
    CONSTRAINT label_target_check CHECK ((after_revision = (before_revision + 1)))
);


ALTER TABLE collector_next.label_target OWNER TO kura;

--
-- Name: library; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.library (
    singleton boolean DEFAULT true NOT NULL,
    id uuid NOT NULL,
    CONSTRAINT library_singleton_check CHECK (singleton)
);


ALTER TABLE collector_next.library OWNER TO kura;

--
-- Name: TABLE library; Type: COMMENT; Schema: collector_next; Owner: kura
--

COMMENT ON TABLE collector_next.library IS 'This library''s identity, made once per install (migration, baseline initial rows); never copied between installs';


--
-- Name: media_current; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.media_current (
    asset_id bigint NOT NULL,
    owner_id integer NOT NULL,
    original_name text NOT NULL,
    media_type text NOT NULL,
    width integer NOT NULL,
    height integer NOT NULL,
    CONSTRAINT media_current_height_check CHECK ((height > 0)),
    CONSTRAINT media_current_width_check CHECK ((width > 0))
);


ALTER TABLE collector_next.media_current OWNER TO kura;

--
-- Name: media_tag_current; Type: VIEW; Schema: collector_next; Owner: kura
--

CREATE VIEW collector_next.media_tag_current AS
 SELECT owner_id,
    asset_id,
    tag_id,
    observation_id
   FROM collector_next.label_head
  WHERE present;


ALTER VIEW collector_next.media_tag_current OWNER TO kura;

--
-- Name: receipt; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.receipt (
    owner_id integer NOT NULL,
    request_key uuid NOT NULL,
    fingerprint bytea NOT NULL,
    original_name text NOT NULL,
    asset_id bigint NOT NULL,
    entry_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    relative_path character varying(4096),
    CONSTRAINT receipt_fingerprint_check CHECK ((octet_length(fingerprint) = 32)),
    CONSTRAINT receipt_relative_path_check CHECK (((relative_path IS NULL) OR ((length((relative_path)::text) > 0) AND ("left"((relative_path)::text, 1) <> '/'::text))))
);


ALTER TABLE collector_next.receipt OWNER TO kura;

--
-- Name: schema_version; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.schema_version (
    version integer NOT NULL,
    CONSTRAINT schema_version_version_check CHECK ((version = 6))
);


ALTER TABLE collector_next.schema_version OWNER TO kura;

--
-- Name: tag; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.tag (
    id bigint NOT NULL,
    owner_id integer NOT NULL,
    name character varying(100) NOT NULL,
    normalized_name character varying(100) NOT NULL COLLATE pg_catalog."C",
    CONSTRAINT tag_name_check CHECK ((length((name)::text) > 0)),
    CONSTRAINT tag_normalized_name_check CHECK ((length((normalized_name)::text) > 0))
);


ALTER TABLE collector_next.tag OWNER TO kura;

--
-- Name: TABLE tag; Type: COMMENT; Schema: collector_next; Owner: kura
--

COMMENT ON TABLE collector_next.tag IS 'Asset organization labels, not semantic scene tag_projection';


--
-- Name: tag_id_seq; Type: SEQUENCE; Schema: collector_next; Owner: kura
--

ALTER TABLE collector_next.tag ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME collector_next.tag_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tag_usage; Type: TABLE; Schema: collector_next; Owner: kura
--

CREATE TABLE collector_next.tag_usage (
    tag_id bigint NOT NULL,
    owner_id integer NOT NULL,
    positive_count bigint DEFAULT 0 NOT NULL,
    logical_bytes bigint DEFAULT 0 NOT NULL,
    representative_asset_id bigint,
    revision bigint DEFAULT 0 NOT NULL,
    representative_policy smallint DEFAULT 1 NOT NULL,
    CONSTRAINT tag_summary_empty CHECK (((positive_count > 0) OR ((logical_bytes = 0) AND (representative_asset_id IS NULL)))),
    CONSTRAINT tag_usage_logical_bytes_check CHECK ((logical_bytes >= 0)),
    CONSTRAINT tag_usage_positive_count_check CHECK ((positive_count >= 0)),
    CONSTRAINT tag_usage_representative_policy_check CHECK ((representative_policy = 1)),
    CONSTRAINT tag_usage_revision_check CHECK ((revision >= 0))
);


ALTER TABLE collector_next.tag_usage OWNER TO kura;

--
-- Name: age_answer; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_answer (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    answer text NOT NULL,
    question_id bigint,
    answered_by_user_id integer NOT NULL,
    via text NOT NULL,
    answered_at timestamp with time zone DEFAULT now() NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    supersedes bigint,
    CONSTRAINT age_answer_answer_check CHECK ((answer = ANY (ARRAY['child'::text, 'not_child'::text, 'unknown'::text]))),
    CONSTRAINT age_answer_note_check CHECK ((length(note) <= 500)),
    CONSTRAINT age_answer_via_check CHECK ((via = ANY (ARRAY['session'::text, 'migration'::text])))
);


ALTER TABLE public.age_answer OWNER TO kura;

--
-- Name: age_answer_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.age_answer_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.age_answer_id_seq OWNER TO kura;

--
-- Name: age_answer_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.age_answer_id_seq OWNED BY public.age_answer.id;


--
-- Name: age_answer_retraction; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_answer_retraction (
    answer_id bigint NOT NULL,
    retracted_by_user_id integer NOT NULL,
    retracted_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.age_answer_retraction OWNER TO kura;

--
-- Name: age_question; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_question (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    reason text NOT NULL,
    evidence jsonb DEFAULT '{}'::jsonb NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    asked_by_user_id integer,
    via text NOT NULL,
    asked_at timestamp with time zone DEFAULT now() NOT NULL,
    withdrawn_at timestamp with time zone,
    withdrawn_by_user_id integer,
    withdrawn_reason text,
    closed_by_answer_id bigint,
    CONSTRAINT age_question_check CHECK (((via = 'migration'::text) OR (asked_by_user_id IS NOT NULL))),
    CONSTRAINT age_question_check1 CHECK (((reason <> 'age_doubt'::text) OR ((evidence ->> 'kind'::text) = ANY (ARRAY['face'::text, 'body_without_secondary_sex_characteristics'::text, 'clothes_or_belongings'::text, 'context'::text])))),
    CONSTRAINT age_question_check2 CHECK ((((withdrawn_at IS NULL) = (withdrawn_by_user_id IS NULL)) AND ((withdrawn_at IS NULL) = (withdrawn_reason IS NULL)))),
    CONSTRAINT age_question_evidence_check CHECK ((jsonb_typeof(evidence) = 'object'::text)),
    CONSTRAINT age_question_note_check CHECK ((length(note) <= 500)),
    CONSTRAINT age_question_reason_check CHECK ((reason = ANY (ARRAY['youth_tag'::text, 'tagger_youth_tag'::text, 'age_doubt'::text, 'character_guess'::text, 'judge_flag'::text, 'migrated'::text, 'age_tag_sample'::text, 'age_tag_uncertain'::text]))),
    CONSTRAINT age_question_via_check CHECK ((via = ANY (ARRAY['token'::text, 'session'::text, 'mcp'::text, 'migration'::text])))
);


ALTER TABLE public.age_question OWNER TO kura;

--
-- Name: age_question_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.age_question_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.age_question_id_seq OWNER TO kura;

--
-- Name: age_question_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.age_question_id_seq OWNED BY public.age_question.id;


--
-- Name: age_question_today; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.age_question_today AS
 WITH today AS (
         SELECT (date_trunc('day'::text, (now() AT TIME ZONE 'Asia/Tokyo'::text)) AT TIME ZONE 'Asia/Tokyo'::text) AS start
        )
 SELECT q.reason,
    count(*) FILTER (WHERE (q.asked_at >= today.start)) AS asked_today,
    count(*) FILTER (WHERE (EXISTS ( SELECT 1
           FROM public.age_answer a
          WHERE ((a.question_id = q.id) AND (a.answered_at >= today.start))))) AS answered_today,
    count(*) FILTER (WHERE ((q.withdrawn_at IS NULL) AND (NOT (EXISTS ( SELECT 1
           FROM public.age_answer a
          WHERE (a.question_id = q.id)))))) AS open_now
   FROM (public.age_question q
     CROSS JOIN today)
  GROUP BY q.reason;


ALTER VIEW public.age_question_today OWNER TO kura;

--
-- Name: age_score_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_score_pass (
    post_id integer NOT NULL,
    scored_at timestamp with time zone DEFAULT now() NOT NULL,
    release_id integer
);


ALTER TABLE public.age_score_pass OWNER TO kura;

--
-- Name: age_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_state (
    post_id integer NOT NULL,
    state text NOT NULL,
    reasons text[] DEFAULT '{}'::text[] NOT NULL,
    answered_on integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT age_state_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'child'::text, 'not_child'::text, 'unknown'::text])))
);


ALTER TABLE public.age_state OWNER TO kura;

--
-- Name: age_tag; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_tag (
    tag_id integer NOT NULL,
    name text NOT NULL,
    note text NOT NULL,
    implies_child boolean DEFAULT true NOT NULL
);


ALTER TABLE public.age_tag OWNER TO kura;

--
-- Name: COLUMN age_tag.implies_child; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.age_tag.implies_child IS 'the tag means a child is shown: the owner''s not_child answer is a negative for it (aged_down is not)';


--
-- Name: post_tag; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_tag (
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    locked boolean DEFAULT false NOT NULL,
    origin text DEFAULT 'unknown'::text NOT NULL,
    origin_ref text,
    origin_unit text
)
WITH (autovacuum_vacuum_scale_factor='0.02', autovacuum_analyze_scale_factor='0.01', parallel_workers='8');
ALTER TABLE ONLY public.post_tag ALTER COLUMN tag_id SET STATISTICS 1000;


ALTER TABLE public.post_tag OWNER TO kura;

--
-- Name: COLUMN post_tag.locked; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post_tag.locked IS 'true = written by an upload-origin call site (_apply_tags or an implication it triggered) and MUST NEVER be removed by complete_auto_tag''s reap side. false = eligible for reap if the current WD14 run does not reproduce it (subject to the independent post_tag_pin human-pin guard, migration 0057, which is unrelated to this column). Pre-existing rows default false.';


--
-- Name: age_tag_precision; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.age_tag_precision AS
 WITH latest AS (
         SELECT DISTINCT ON (a.post_id) a.post_id,
            a.answer
           FROM public.age_answer a
          ORDER BY a.post_id, a.answered_at DESC, a.id DESC
        ), sample AS (
         SELECT (q.evidence ->> 'tag'::text) AS tag,
            l.answer
           FROM (public.age_question q
             JOIN latest l ON ((l.post_id = q.post_id)))
          WHERE (q.reason = 'age_tag_sample'::text)
        ), s AS (
         SELECT sample.tag,
            count(*) FILTER (WHERE (sample.answer = 'child'::text)) AS child,
            count(*) FILTER (WHERE (sample.answer = 'not_child'::text)) AS not_child
           FROM sample
          GROUP BY sample.tag
        )
 SELECT t.name AS tag,
    t.tag_id,
    COALESCE(s.child, (0)::bigint) AS sample_child,
    COALESCE(s.not_child, (0)::bigint) AS sample_not_child,
        CASE
            WHEN ((COALESCE(s.child, (0)::bigint) + COALESCE(s.not_child, (0)::bigint)) > 0) THEN round(((s.child)::numeric / ((s.child + s.not_child))::numeric), 3)
            ELSE NULL::numeric
        END AS "precision",
        CASE
            WHEN ((COALESCE(s.child, (0)::bigint) + COALESCE(s.not_child, (0)::bigint)) > 0) THEN round((GREATEST((0)::double precision, ((((((s.child)::numeric / ((s.child + s.not_child))::numeric) + (1.9208 / ((s.child + s.not_child))::numeric)))::double precision - ((1.96)::double precision * sqrt(((((((s.child)::numeric / ((s.child + s.not_child))::numeric) * ((1)::numeric - ((s.child)::numeric / ((s.child + s.not_child))::numeric))) / ((s.child + s.not_child))::numeric))::double precision + ((0.9604)::double precision / (((s.child + s.not_child))::double precision ^ (2)::double precision)))))) / (((1)::numeric + (3.8416 / ((s.child + s.not_child))::numeric)))::double precision)))::numeric, 3)
            ELSE NULL::numeric
        END AS precision_low,
        CASE
            WHEN ((COALESCE(s.child, (0)::bigint) + COALESCE(s.not_child, (0)::bigint)) > 0) THEN round((LEAST((1)::double precision, ((((((s.child)::numeric / ((s.child + s.not_child))::numeric) + (1.9208 / ((s.child + s.not_child))::numeric)))::double precision + ((1.96)::double precision * sqrt(((((((s.child)::numeric / ((s.child + s.not_child))::numeric) * ((1)::numeric - ((s.child)::numeric / ((s.child + s.not_child))::numeric))) / ((s.child + s.not_child))::numeric))::double precision + ((0.9604)::double precision / (((s.child + s.not_child))::double precision ^ (2)::double precision)))))) / (((1)::numeric + (3.8416 / ((s.child + s.not_child))::numeric)))::double precision)))::numeric, 3)
            ELSE NULL::numeric
        END AS precision_high,
    ( SELECT count(*) AS count
           FROM (public.post_tag pt
             JOIN latest l ON ((l.post_id = pt.post_id)))
          WHERE (pt.tag_id = t.tag_id)) AS answered_posts,
    ( SELECT count(*) AS count
           FROM public.post_tag pt
          WHERE (pt.tag_id = t.tag_id)) AS tagged_posts
   FROM (public.age_tag t
     LEFT JOIN s ON ((s.tag = t.name)));


ALTER VIEW public.age_tag_precision OWNER TO kura;

--
-- Name: age_tag_score; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.age_tag_score (
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    score real NOT NULL,
    threshold real NOT NULL,
    release_id integer,
    host text,
    scored_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT age_tag_score_score_check CHECK (((score >= (0)::double precision) AND (score <= (1)::double precision))),
    CONSTRAINT age_tag_score_threshold_check CHECK (((threshold >= (0)::double precision) AND (threshold <= (1)::double precision)))
);


ALTER TABLE public.age_tag_score OWNER TO kura;

--
-- Name: observation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.observation (
    id bigint CONSTRAINT human_observation_id_not_null NOT NULL,
    post_id integer CONSTRAINT human_observation_post_id_not_null NOT NULL,
    domain text CONSTRAINT human_observation_domain_not_null NOT NULL,
    subject text,
    detail jsonb CONSTRAINT human_observation_detail_not_null NOT NULL,
    observer text CONSTRAINT human_observation_observed_by_not_null NOT NULL,
    observed_at timestamp with time zone CONSTRAINT human_observation_observed_at_not_null NOT NULL,
    retracts_id bigint,
    reason text,
    source text CONSTRAINT human_observation_source_not_null NOT NULL,
    source_ref text,
    recorded_at timestamp with time zone DEFAULT now() CONSTRAINT human_observation_recorded_at_not_null NOT NULL,
    observer_kind text DEFAULT 'human'::text NOT NULL,
    CONSTRAINT human_observation_check CHECK (((retracts_id IS NULL) OR ((reason IS NOT NULL) AND (length(btrim(reason)) > 0)))),
    CONSTRAINT human_observation_detail_check CHECK ((jsonb_typeof(detail) = 'object'::text)),
    CONSTRAINT observation_detail_shape CHECK (((retracts_id IS NOT NULL) OR
CASE domain
    WHEN 'concept'::text THEN ((detail ? 'family'::text) AND (detail ? 'word'::text))
    WHEN 'core_clear'::text THEN ((detail ? 'family'::text) AND (detail ? 'core'::text))
    WHEN 'teacher_pick'::text THEN ((detail ? 'family'::text) AND ((detail ->> 'verdict'::text) = ANY (ARRAY['in'::text, 'out'::text])) AND (detail ? 'why'::text))
    WHEN 'judge'::text THEN ((detail ? 'question_ref'::text) AND (detail ? 'label'::text))
    ELSE true
END)),
    CONSTRAINT observation_domain_check CHECK ((domain = ANY (ARRAY['body_region'::text, 'attribute'::text, 'identity'::text, 'relation'::text, 'pose'::text, 'scene_descriptor'::text, 'object'::text, 'concept'::text, 'core_clear'::text, 'teacher_pick'::text, 'judge'::text]))),
    CONSTRAINT observation_observer_check CHECK ((length(btrim(observer)) > 0)),
    CONSTRAINT observation_observer_kind_check CHECK ((observer_kind = ANY (ARRAY['human'::text, 'agent_eye'::text, 'judge'::text]))),
    CONSTRAINT observation_source_check CHECK ((source = ANY (ARRAY['kura1'::text, 'kura'::text, 'lora_eye_files'::text])))
);


ALTER TABLE public.observation OWNER TO kura;

--
-- Name: observation_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.observation_current AS
 SELECT id,
    post_id,
    domain,
    subject,
    detail,
    observer,
    observed_at,
    retracts_id,
    reason,
    source,
    source_ref,
    recorded_at,
    observer_kind
   FROM public.observation o
  WHERE ((retracts_id IS NULL) AND (NOT (EXISTS ( SELECT 1
           FROM public.observation r
          WHERE (r.retracts_id = o.id)))));


ALTER VIEW public.observation_current OWNER TO kura;

--
-- Name: agent_eye_observation_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.agent_eye_observation_current AS
 SELECT o.id,
    o.post_id,
    o.domain,
    o.subject,
    o.detail,
    o.observer,
    o.observed_at,
    o.retracts_id,
    o.reason,
    o.source,
    o.source_ref,
    o.recorded_at,
    o.observer_kind
   FROM public.observation_current o
  WHERE ((o.observer_kind = 'agent_eye'::text) AND (NOT (EXISTS ( SELECT 1
           FROM public.observation_current h
          WHERE ((h.observer_kind = 'human'::text) AND ((h.post_id = o.post_id) AND (h.domain = o.domain) AND (COALESCE(h.subject, ''::text) = COALESCE(o.subject, ''::text)) AND (COALESCE((h.detail ->> 'family'::text), ''::text) = COALESCE((o.detail ->> 'family'::text), ''::text))))))))
UNION ALL
 SELECT h.id,
    h.post_id,
    h.domain,
    h.subject,
    h.detail,
    h.observer,
    h.observed_at,
    h.retracts_id,
    h.reason,
    h.source,
    h.source_ref,
    h.recorded_at,
    h.observer_kind
   FROM public.observation_current h
  WHERE ((h.observer_kind = 'human'::text) AND (EXISTS ( SELECT 1
           FROM public.observation_current o
          WHERE ((o.observer_kind = 'agent_eye'::text) AND ((o.post_id = h.post_id) AND (o.domain = h.domain) AND (COALESCE(o.subject, ''::text) = COALESCE(h.subject, ''::text)) AND (COALESCE((o.detail ->> 'family'::text), ''::text) = COALESCE((h.detail ->> 'family'::text), ''::text)))))));


ALTER VIEW public.agent_eye_observation_current OWNER TO kura;

--
-- Name: censor_annotation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_annotation (
    id integer NOT NULL,
    post_id integer NOT NULL,
    image_sha256 bytea,
    post_version_seen integer,
    censor_type text NOT NULL,
    shape_type text NOT NULL,
    geometry jsonb NOT NULL,
    mask bytea,
    created_by integer,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone,
    region_version integer DEFAULT 1 NOT NULL,
    client_mutation_uuid uuid,
    deleted_at timestamp with time zone,
    supersedes_id integer,
    negative boolean DEFAULT false NOT NULL
);


ALTER TABLE public.censor_annotation OWNER TO kura;

--
-- Name: censor_annotation_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.censor_annotation_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.censor_annotation_id_seq OWNER TO kura;

--
-- Name: censor_annotation_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.censor_annotation_id_seq OWNED BY public.censor_annotation.id;


--
-- Name: censor_pair; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_pair (
    id integer NOT NULL,
    censored_post_id integer NOT NULL,
    uncensored_post_id integer NOT NULL,
    method text,
    off_censor_pct real,
    confirmed boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);


ALTER TABLE public.censor_pair OWNER TO kura;

--
-- Name: censor_pair_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.censor_pair_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.censor_pair_id_seq OWNER TO kura;

--
-- Name: censor_pair_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.censor_pair_id_seq OWNED BY public.censor_pair.id;


--
-- Name: censor_pair_search; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_pair_search (
    post_id integer NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    candidates_seen integer DEFAULT 0 NOT NULL,
    best_candidate integer,
    best_score real,
    rejected_candidates integer[] DEFAULT '{}'::integer[] NOT NULL,
    note text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT censor_pair_search_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'found'::text, 'not_found'::text, 'excluded'::text, 'review'::text])))
);


ALTER TABLE public.censor_pair_search OWNER TO kura;

--
-- Name: censor_pair_search_scope; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_pair_search_scope (
    pool_id integer NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.censor_pair_search_scope OWNER TO kura;

--
-- Name: censor_trained_post; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_trained_post (
    post_id integer NOT NULL,
    perceptual_hash bytea,
    model text,
    split text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.censor_trained_post OWNER TO kura;

--
-- Name: censor_twin_batch; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_twin_batch (
    batch text NOT NULL,
    scope text NOT NULL,
    detector_version text NOT NULL,
    candidates integer NOT NULL,
    verified integer NOT NULL,
    rejected integer NOT NULL,
    verifier text NOT NULL,
    accepted_by text,
    accepted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.censor_twin_batch OWNER TO kura;

--
-- Name: censor_twin_verdict; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.censor_twin_verdict (
    batch text NOT NULL,
    censored_post_id integer NOT NULL,
    uncensored_post_id integer NOT NULL,
    verified boolean NOT NULL,
    verdict jsonb NOT NULL
);


ALTER TABLE public.censor_twin_verdict OWNER TO kura;

--
-- Name: character_age_answer; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_age_answer (
    id bigint NOT NULL,
    character_key text NOT NULL,
    verdict text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    question_id bigint,
    answered_by_user_id integer NOT NULL,
    via text NOT NULL,
    answered_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT character_age_answer_reason_check CHECK ((length(reason) <= 500)),
    CONSTRAINT character_age_answer_verdict_check CHECK ((verdict = ANY (ARRAY['minor'::text, 'not_minor'::text, 'unknown'::text]))),
    CONSTRAINT character_age_answer_via_check CHECK ((via = ANY (ARRAY['session'::text, 'migration'::text])))
);


ALTER TABLE public.character_age_answer OWNER TO kura;

--
-- Name: character_age_question; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_age_question (
    id bigint NOT NULL,
    character_key text NOT NULL,
    evidence jsonb NOT NULL,
    asked_by_user_id integer,
    via text NOT NULL,
    asked_at timestamp with time zone DEFAULT now() NOT NULL,
    withdrawn_at timestamp with time zone,
    withdrawn_by_user_id integer,
    withdrawn_reason text,
    CONSTRAINT character_age_question_check CHECK (((via = 'migration'::text) OR (asked_by_user_id IS NOT NULL))),
    CONSTRAINT character_age_question_check1 CHECK ((((withdrawn_at IS NULL) = (withdrawn_by_user_id IS NULL)) AND ((withdrawn_at IS NULL) = (withdrawn_reason IS NULL)))),
    CONSTRAINT character_age_question_evidence_check CHECK (((jsonb_typeof(evidence) = 'object'::text) AND (evidence <> '{}'::jsonb))),
    CONSTRAINT character_age_question_via_check CHECK ((via = ANY (ARRAY['token'::text, 'session'::text, 'mcp'::text, 'migration'::text])))
);


ALTER TABLE public.character_age_question OWNER TO kura;

--
-- Name: kura_character; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_character (
    key text NOT NULL,
    label text NOT NULL,
    tag_id integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT kura_character_key_check CHECK ((key ~ '^[a-z0-9][a-z0-9_]{0,79}$'::text))
);


ALTER TABLE public.kura_character OWNER TO kura;

--
-- Name: character_age; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.character_age AS
 SELECT c.key,
    c.label,
        CASE
            WHEN ((a.verdict IS NOT NULL) AND ((q.asked_at IS NULL) OR (a.answered_at >= q.asked_at))) THEN a.verdict
            ELSE 'unrecorded'::text
        END AS state,
    a.reason,
    a.answered_at,
    COALESCE(q.open_questions, (0)::bigint) AS open_questions
   FROM ((public.kura_character c
     LEFT JOIN LATERAL ( SELECT character_age_answer.verdict,
            character_age_answer.reason,
            character_age_answer.answered_at
           FROM public.character_age_answer
          WHERE (character_age_answer.character_key = c.key)
          ORDER BY character_age_answer.answered_at DESC, character_age_answer.id DESC
         LIMIT 1) a ON (true))
     LEFT JOIN LATERAL ( SELECT max(character_age_question.asked_at) AS asked_at,
            count(*) AS open_questions
           FROM public.character_age_question
          WHERE ((character_age_question.character_key = c.key) AND (character_age_question.withdrawn_at IS NULL))) q ON (true));


ALTER VIEW public.character_age OWNER TO kura;

--
-- Name: character_age_answer_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.character_age_answer_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.character_age_answer_id_seq OWNER TO kura;

--
-- Name: character_age_answer_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.character_age_answer_id_seq OWNED BY public.character_age_answer.id;


--
-- Name: character_age_question_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.character_age_question_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.character_age_question_id_seq OWNER TO kura;

--
-- Name: character_age_question_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.character_age_question_id_seq OWNED BY public.character_age_question.id;


--
-- Name: character_candidate; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_candidate (
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    score real,
    release_id integer,
    produced_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT character_candidate_score_check CHECK (((score IS NULL) OR ((score >= (0)::double precision) AND (score <= (1)::double precision))))
);


ALTER TABLE public.character_candidate OWNER TO kura;

--
-- Name: character_candidate_count; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_candidate_count (
    tag_id integer NOT NULL,
    n integer NOT NULL,
    CONSTRAINT character_candidate_count_n_check CHECK ((n >= 0))
);


ALTER TABLE public.character_candidate_count OWNER TO kura;

--
-- Name: character_candidate_move; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_candidate_move (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    origin text,
    origin_ref text,
    origin_unit text,
    locked boolean,
    score real,
    candidate_added boolean NOT NULL,
    moved_at timestamp with time zone DEFAULT now() NOT NULL,
    batch text NOT NULL,
    CONSTRAINT character_candidate_move_batch_check CHECK ((length(batch) > 0))
);


ALTER TABLE public.character_candidate_move OWNER TO kura;

--
-- Name: character_candidate_move_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.character_candidate_move_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.character_candidate_move_id_seq OWNER TO kura;

--
-- Name: character_candidate_move_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.character_candidate_move_id_seq OWNED BY public.character_candidate_move.id;


--
-- Name: character_candidate_move_undo; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_candidate_move_undo (
    move_id bigint NOT NULL,
    undone_at timestamp with time zone DEFAULT now() NOT NULL,
    batch text NOT NULL,
    outcome text NOT NULL,
    CONSTRAINT character_candidate_move_undo_batch_check CHECK ((length(batch) > 0)),
    CONSTRAINT character_candidate_move_undo_outcome_check CHECK ((outcome = ANY (ARRAY['restored'::text, 'kept_by_person'::text])))
);


ALTER TABLE public.character_candidate_move_undo OWNER TO kura;

--
-- Name: character_era; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_era (
    character_key text NOT NULL,
    era text NOT NULL,
    reason text NOT NULL,
    recorded_by text NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT character_era_era_check CHECK (((btrim(era) <> ''::text) AND (length(era) <= 40))),
    CONSTRAINT character_era_reason_check CHECK (((btrim(reason) <> ''::text) AND (length(reason) <= 500))),
    CONSTRAINT character_era_recorded_by_check CHECK ((btrim(recorded_by) <> ''::text))
);


ALTER TABLE public.character_era OWNER TO kura;

--
-- Name: character_words_family; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.character_words_family (
    id bigint NOT NULL,
    character_key text NOT NULL,
    family text NOT NULL,
    status text NOT NULL,
    evidence jsonb DEFAULT '{}'::jsonb NOT NULL,
    recorded_by text NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT character_words_family_check CHECK (((status <> 'verified'::text) OR ((evidence ? 'date'::text) AND ((evidence ? 'pool'::text) OR (evidence ? 'post_ids'::text))))),
    CONSTRAINT character_words_family_evidence_check CHECK ((jsonb_typeof(evidence) = 'object'::text)),
    CONSTRAINT character_words_family_family_check CHECK ((family ~ '^[a-z0-9_]+$'::text)),
    CONSTRAINT character_words_family_recorded_by_check CHECK ((length(btrim(recorded_by)) > 0)),
    CONSTRAINT character_words_family_status_check CHECK ((status = ANY (ARRAY['claimed'::text, 'verified'::text, 'withdrawn'::text])))
);


ALTER TABLE public.character_words_family OWNER TO kura;

--
-- Name: kura_character_lora; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_character_lora (
    id bigint NOT NULL,
    character_key text NOT NULL,
    lora_asset_id integer NOT NULL,
    weight numeric(4,2) DEFAULT 0.8 NOT NULL,
    linked_by text NOT NULL,
    linked_at timestamp with time zone DEFAULT now() NOT NULL,
    unlinked_at timestamp with time zone,
    unlinked_by text,
    unlinked_reason text,
    CONSTRAINT kura_character_lora_check CHECK ((((unlinked_at IS NULL) = (unlinked_by IS NULL)) AND ((unlinked_at IS NULL) = (unlinked_reason IS NULL)))),
    CONSTRAINT kura_character_lora_linked_by_check CHECK ((length(btrim(linked_by)) > 0)),
    CONSTRAINT kura_character_lora_weight_check CHECK (((weight > (0)::numeric) AND (weight <= (2)::numeric)))
);


ALTER TABLE public.kura_character_lora OWNER TO kura;

--
-- Name: lora_asset; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_asset (
    id integer NOT NULL,
    name text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    origin text DEFAULT 'trained'::text NOT NULL,
    kind text,
    base_model text,
    canonical_path text,
    comfy_ref text,
    sha256 text,
    size_bytes bigint,
    created_by text,
    source_url text,
    preview_post_id integer,
    imported_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    notes text,
    import_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    retired_at timestamp with time zone,
    retired_by text,
    retired_reason text,
    retired_source text,
    CONSTRAINT ck_lora_asset_origin CHECK ((origin = ANY (ARRAY['trained'::text, 'imported'::text]))),
    CONSTRAINT ck_lora_asset_status CHECK ((status = ANY (ARRAY['planned'::text, 'pending'::text, 'available'::text, 'retired'::text]))),
    CONSTRAINT lora_asset_retired_has_why CHECK ((((status = 'retired'::text) AND (retired_at IS NOT NULL) AND (retired_by IS NOT NULL) AND (retired_reason IS NOT NULL) AND (retired_source IS NOT NULL)) OR ((status <> 'retired'::text) AND (retired_at IS NULL) AND (retired_by IS NULL) AND (retired_reason IS NULL) AND (retired_source IS NULL)))),
    CONSTRAINT lora_asset_retired_source CHECK ((retired_source = ANY (ARRAY['unneeded'::text, 'removed'::text, 'superseded'::text, 'absorbed'::text, 'duplicate'::text, 'unknown'::text])))
);


ALTER TABLE public.lora_asset OWNER TO kura;

--
-- Name: character_families; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.character_families AS
 WITH lora AS (
         SELECT l.character_key,
            a.base_model AS family,
            'lora'::text AS source
           FROM (public.kura_character_lora l
             JOIN public.lora_asset a ON ((a.id = l.lora_asset_id)))
          WHERE ((l.unlinked_at IS NULL) AND (a.status <> 'retired'::text) AND (a.base_model IS NOT NULL) AND (a.base_model <> ''::text))
        ), words AS (
         SELECT DISTINCT ON (character_words_family.character_key, character_words_family.family) character_words_family.character_key,
            character_words_family.family,
            character_words_family.status
           FROM public.character_words_family
          ORDER BY character_words_family.character_key, character_words_family.family, character_words_family.recorded_at DESC, character_words_family.id DESC
        )
 SELECT character_key,
    family,
    min(source) AS source
   FROM ( SELECT lora.character_key,
            lora.family,
            lora.source
           FROM lora
        UNION ALL
         SELECT words.character_key,
            words.family,
                CASE words.status
                    WHEN 'verified'::text THEN 'words_verified'::text
                    ELSE 'words_claimed'::text
                END AS "case"
           FROM words
          WHERE (words.status = ANY (ARRAY['claimed'::text, 'verified'::text]))) x
  GROUP BY character_key, family;


ALTER VIEW public.character_families OWNER TO kura;

--
-- Name: character_words_family_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.character_words_family_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.character_words_family_id_seq OWNER TO kura;

--
-- Name: character_words_family_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.character_words_family_id_seq OWNED BY public.character_words_family.id;


--
-- Name: client_timing; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.client_timing (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    screen text NOT NULL,
    kind text NOT NULL,
    api_ms real,
    api_count smallint,
    media_ms real NOT NULL,
    timed_out boolean DEFAULT false NOT NULL,
    build text,
    CONSTRAINT client_timing_api_count_check CHECK ((api_count >= 0)),
    CONSTRAINT client_timing_api_ms_check CHECK ((api_ms >= (0)::double precision)),
    CONSTRAINT client_timing_kind_check CHECK ((kind = ANY (ARRAY['load'::text, 'navigate'::text, 'back'::text, 'forward'::text]))),
    CONSTRAINT client_timing_media_ms_check CHECK ((media_ms >= (0)::double precision))
);


ALTER TABLE public.client_timing OWNER TO kura;

--
-- Name: client_timing_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.client_timing_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.client_timing_id_seq OWNER TO kura;

--
-- Name: client_timing_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.client_timing_id_seq OWNED BY public.client_timing.id;


--
-- Name: collection; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.collection (
    id integer NOT NULL,
    kind text NOT NULL,
    key text NOT NULL,
    parent_id integer,
    author_tag_id integer
);


ALTER TABLE public.collection OWNER TO kura;

--
-- Name: collection_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.collection_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.collection_id_seq OWNER TO kura;

--
-- Name: collection_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.collection_id_seq OWNED BY public.collection.id;


--
-- Name: count_label_exempt_tag; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.count_label_exempt_tag (
    tag_id integer NOT NULL
);


ALTER TABLE public.count_label_exempt_tag OWNER TO kura;

--
-- Name: dashboard_feedback; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.dashboard_feedback (
    id bigint NOT NULL,
    user_id integer NOT NULL,
    request_id uuid NOT NULL,
    criterion text NOT NULL,
    body text NOT NULL,
    page_revision text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT dashboard_feedback_body_check CHECK (((length(btrim(body)) >= 1) AND (length(btrim(body)) <= 2000))),
    CONSTRAINT dashboard_feedback_criterion_check CHECK ((criterion = ANY (ARRAY['general'::text, 'situation'::text, 'consistency'::text, 'duplication'::text, 'completeness'::text, 'brevity'::text, 'actionability'::text, 'exploration'::text, 'graphics'::text, 'freshness'::text, 'accessibility'::text]))),
    CONSTRAINT dashboard_feedback_page_revision_check CHECK ((page_revision ~ '^[0-9a-f]{40}$'::text))
);


ALTER TABLE public.dashboard_feedback OWNER TO kura;

--
-- Name: TABLE dashboard_feedback; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.dashboard_feedback IS 'Canonical-only signed-in user feedback on dashboard evaluations; agent reports are versioned source artifacts, not user comments.';


--
-- Name: dashboard_feedback_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

ALTER TABLE public.dashboard_feedback ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.dashboard_feedback_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: dashboard_stat; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.dashboard_stat (
    key text NOT NULL,
    value jsonb NOT NULL,
    computed_at timestamp with time zone NOT NULL,
    compute_ms integer NOT NULL
);


ALTER TABLE public.dashboard_stat OWNER TO kura;

--
-- Name: discord_channel_author; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.discord_channel_author (
    channel_id text NOT NULL,
    author_tag_id integer NOT NULL,
    declared_by text NOT NULL,
    declared_at timestamp with time zone DEFAULT now() NOT NULL,
    evidence jsonb NOT NULL
);


ALTER TABLE public.discord_channel_author OWNER TO kura;

--
-- Name: human_login_key; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.human_login_key (
    key_digest character varying(64) NOT NULL,
    user_id integer NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT human_login_key_check CHECK (((revoked_at IS NULL) OR (revoked_at >= issued_at))),
    CONSTRAINT human_login_key_key_digest_check CHECK (((key_digest)::text ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.human_login_key OWNER TO kura;

--
-- Name: human_observation; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.human_observation AS
 SELECT id,
    post_id,
    domain,
    subject,
    detail,
    observer,
    observed_at,
    retracts_id,
    reason,
    source,
    source_ref,
    recorded_at,
    observer_kind
   FROM public.observation
  WHERE (observer_kind = 'human'::text);


ALTER VIEW public.human_observation OWNER TO kura;

--
-- Name: human_observation_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.human_observation_current AS
 SELECT id,
    post_id,
    domain,
    subject,
    detail,
    observer,
    observed_at,
    retracts_id,
    reason,
    source,
    source_ref,
    recorded_at,
    observer_kind
   FROM public.observation_current
  WHERE (observer_kind = 'human'::text);


ALTER VIEW public.human_observation_current OWNER TO kura;

--
-- Name: human_observation_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.human_observation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.human_observation_id_seq OWNER TO kura;

--
-- Name: human_observation_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.human_observation_id_seq OWNED BY public.observation.id;


--
-- Name: judge_observation_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.judge_observation_current AS
 SELECT o.id,
    o.post_id,
    o.domain,
    o.subject,
    o.detail,
    o.observer,
    o.observed_at,
    o.retracts_id,
    o.reason,
    o.source,
    o.source_ref,
    o.recorded_at,
    o.observer_kind
   FROM public.observation_current o
  WHERE ((o.observer_kind = 'judge'::text) AND (NOT (EXISTS ( SELECT 1
           FROM public.observation_current h
          WHERE ((h.observer_kind = 'human'::text) AND ((h.post_id = o.post_id) AND (h.domain = o.domain) AND (COALESCE(h.subject, ''::text) = COALESCE(o.subject, ''::text)) AND (COALESCE((h.detail ->> 'family'::text), ''::text) = COALESCE((o.detail ->> 'family'::text), ''::text))))))))
UNION ALL
 SELECT h.id,
    h.post_id,
    h.domain,
    h.subject,
    h.detail,
    h.observer,
    h.observed_at,
    h.retracts_id,
    h.reason,
    h.source,
    h.source_ref,
    h.recorded_at,
    h.observer_kind
   FROM public.observation_current h
  WHERE ((h.observer_kind = 'human'::text) AND (EXISTS ( SELECT 1
           FROM public.observation_current o
          WHERE ((o.observer_kind = 'judge'::text) AND ((o.post_id = h.post_id) AND (o.domain = h.domain) AND (COALESCE(o.subject, ''::text) = COALESCE(h.subject, ''::text)) AND (COALESCE((o.detail ->> 'family'::text), ''::text) = COALESCE((h.detail ->> 'family'::text), ''::text)))))));


ALTER VIEW public.judge_observation_current OWNER TO kura;

--
-- Name: kura_alembic_version; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_alembic_version (
    version_num character varying(32) NOT NULL
);


ALTER TABLE public.kura_alembic_version OWNER TO kura;

--
-- Name: kura_character_lora_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_character_lora_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_character_lora_id_seq OWNER TO kura;

--
-- Name: kura_character_lora_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_character_lora_id_seq OWNED BY public.kura_character_lora.id;


--
-- Name: kura_node; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_node (
    machine text NOT NULL,
    review_relation text NOT NULL,
    ord integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    retired_at timestamp with time zone,
    CONSTRAINT kura_node_review_relation_check CHECK ((review_relation ~ '^[a-z_]{1,40}$'::text)),
    CONSTRAINT kura_node_machine_check CHECK ((machine ~ '^[a-z0-9][a-z0-9-]{0,39}$'::text))
);


ALTER TABLE public.kura_node OWNER TO kura;

--
-- Name: kura_node_document; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_node_document (
    key text NOT NULL,
    value jsonb NOT NULL,
    ord integer NOT NULL,
    CONSTRAINT kura_node_document_key_check CHECK ((key ~ '^[a-z_][a-z0-9_.]{0,59}$'::text))
);


ALTER TABLE public.kura_node_document OWNER TO kura;

--
-- Name: kura_node_role; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_node_role (
    machine text NOT NULL,
    role text NOT NULL,
    CONSTRAINT kura_node_role_role_check CHECK ((role ~ '^[a-z][a-z0-9:_-]{0,39}$'::text))
);


ALTER TABLE public.kura_node_role OWNER TO kura;

--
-- Name: kura_node_setting; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_node_setting (
    machine text NOT NULL,
    key text NOT NULL,
    value jsonb NOT NULL,
    ord integer NOT NULL,
    revision integer NOT NULL,
    set_by text NOT NULL,
    set_at timestamp with time zone DEFAULT now() NOT NULL,
    why text NOT NULL,
    task_id bigint NOT NULL,
    CONSTRAINT kura_node_setting_key_check CHECK ((key ~ '^[a-z][a-z0-9_]{0,59}$'::text)),
    CONSTRAINT kura_node_setting_revision_check CHECK ((revision >= 1)),
    CONSTRAINT kura_node_setting_set_by_check CHECK (((length(btrim(set_by)) >= 1) AND (length(btrim(set_by)) <= 80))),
    CONSTRAINT kura_node_setting_why_check CHECK (((length(btrim(why)) >= 8) AND (length(btrim(why)) <= 300)))
);


ALTER TABLE public.kura_node_setting OWNER TO kura;

--
-- Name: kura_node_setting_history; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_node_setting_history (
    id bigint NOT NULL,
    machine text NOT NULL,
    key text NOT NULL,
    value jsonb NOT NULL,
    ord integer NOT NULL,
    revision integer NOT NULL,
    set_by text NOT NULL,
    set_at timestamp with time zone NOT NULL,
    why text NOT NULL,
    task_id bigint NOT NULL
);


ALTER TABLE public.kura_node_setting_history OWNER TO kura;

--
-- Name: kura_node_setting_history_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_node_setting_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_node_setting_history_id_seq OWNER TO kura;

--
-- Name: kura_node_setting_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_node_setting_history_id_seq OWNED BY public.kura_node_setting_history.id;


--
-- Name: kura_owner; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_owner (
    user_id integer NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    note text NOT NULL,
    CONSTRAINT kura_owner_note_check CHECK ((length(btrim(note)) > 0))
);


ALTER TABLE public.kura_owner OWNER TO kura;

--
-- Name: kura_signal_owner; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_signal_owner (
    prefix text NOT NULL,
    owner_lane text NOT NULL,
    declared_by text NOT NULL,
    declared_at timestamp with time zone DEFAULT now() NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    CONSTRAINT kura_signal_owner_declared_by_check CHECK (((length(btrim(declared_by)) >= 1) AND (length(btrim(declared_by)) <= 80))),
    CONSTRAINT kura_signal_owner_note_check CHECK ((length(note) <= 300)),
    CONSTRAINT kura_signal_owner_owner_lane_check CHECK ((owner_lane ~ '^[a-z0-9][a-z0-9-]{1,79}$'::text)),
    CONSTRAINT kura_signal_owner_prefix_check CHECK ((prefix ~ '^[a-z0-9_:.-]{0,120}$'::text))
);


ALTER TABLE public.kura_signal_owner OWNER TO kura;

--
-- Name: kura_switch; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_switch (
    name text NOT NULL,
    enabled boolean NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL,
    CONSTRAINT kura_switch_name_check CHECK ((name = 'archive_censored_twins'::text))
);


ALTER TABLE public.kura_switch OWNER TO kura;

--
-- Name: kura_task; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_task (
    id bigint NOT NULL,
    area text NOT NULL,
    title text NOT NULL,
    owner text NOT NULL,
    state text DEFAULT 'requested'::text NOT NULL,
    requested_by text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    done_at timestamp with time zone,
    cause text,
    fixes_cause text,
    kind text,
    design_doc text,
    withdrawn_at timestamp with time zone,
    withdrawn_reason text,
    withdrawn_superseded_by bigint,
    withdrawn_why text,
    withdrawn_by text,
    priority smallint DEFAULT 50 NOT NULL,
    CONSTRAINT kura_task_area_check CHECK (((length(btrim(area)) >= 1) AND (length(btrim(area)) <= 40))),
    CONSTRAINT kura_task_design_doc CHECK (((design_doc IS NULL) OR ((length(btrim(design_doc)) >= 1) AND (length(btrim(design_doc)) <= 300)))),
    CONSTRAINT kura_task_done_at CHECK (((state = 'done'::text) = (done_at IS NOT NULL))),
    CONSTRAINT kura_task_kind CHECK (((kind IS NULL) OR (kind = ANY (ARRAY['feature'::text, 'screen'::text, 'table'::text, 'fix'::text, 'ops'::text, 'research'::text, 'untriaged'::text])))),
    CONSTRAINT kura_task_note_check CHECK ((length(note) <= 2000)),
    CONSTRAINT kura_task_owner_check CHECK (((length(btrim(owner)) >= 1) AND (length(btrim(owner)) <= 80))),
    CONSTRAINT kura_task_priority CHECK (((priority >= 0) AND (priority <= 100))),
    CONSTRAINT kura_task_requested_by_check CHECK (((length(btrim(requested_by)) >= 1) AND (length(btrim(requested_by)) <= 80))),
    CONSTRAINT kura_task_state_check CHECK ((state = ANY (ARRAY['requested'::text, 'working'::text, 'testing'::text, 'waiting'::text, 'owner_waiting'::text, 'done'::text, 'withdrawn'::text]))),
    CONSTRAINT kura_task_title_check CHECK (((length(btrim(title)) >= 1) AND (length(btrim(title)) <= 300))),
    CONSTRAINT kura_task_withdrawn CHECK (((state <> 'withdrawn'::text) OR ((withdrawn_at IS NOT NULL) AND (withdrawn_reason IS NOT NULL) AND (withdrawn_by IS NOT NULL) AND ((length(btrim(withdrawn_why)) >= 8) AND (length(btrim(withdrawn_why)) <= 300))))),
    CONSTRAINT kura_task_withdrawn_not_itself CHECK ((withdrawn_superseded_by IS DISTINCT FROM id)),
    CONSTRAINT kura_task_withdrawn_reason CHECK (((withdrawn_reason IS NULL) OR ((withdrawn_reason = ANY (ARRAY['superseded'::text, 'cancelled'::text, 'obsolete'::text])) AND ((withdrawn_reason = 'superseded'::text) = (withdrawn_superseded_by IS NOT NULL)))))
);


ALTER TABLE public.kura_task OWNER TO kura;

--
-- Name: kura_task_cause; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_task_cause (
    key text NOT NULL,
    label text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    CONSTRAINT kura_task_cause_created_by_check CHECK (((length(btrim(created_by)) >= 1) AND (length(btrim(created_by)) <= 80))),
    CONSTRAINT kura_task_cause_key_check CHECK ((key ~ '^[a-z][a-z0-9_]{0,39}$'::text)),
    CONSTRAINT kura_task_cause_label_check CHECK (((length(btrim(label)) >= 1) AND (length(btrim(label)) <= 40)))
);


ALTER TABLE public.kura_task_cause OWNER TO kura;

--
-- Name: kura_task_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_task_event (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    via text NOT NULL,
    kind text NOT NULL,
    change jsonb NOT NULL,
    CONSTRAINT kura_task_event_actor_check CHECK (((length(btrim(actor)) >= 1) AND (length(btrim(actor)) <= 80))),
    CONSTRAINT kura_task_event_change_check CHECK ((jsonb_typeof(change) = 'object'::text)),
    CONSTRAINT kura_task_event_kind_check CHECK ((kind = ANY (ARRAY['add'::text, 'set'::text]))),
    CONSTRAINT kura_task_event_via_check CHECK ((via = ANY (ARRAY['token'::text, 'machine_key'::text, 'rule'::text])))
);


ALTER TABLE public.kura_task_event OWNER TO kura;

--
-- Name: kura_task_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_task_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_task_event_id_seq OWNER TO kura;

--
-- Name: kura_task_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_task_event_id_seq OWNED BY public.kura_task_event.id;


--
-- Name: kura_task_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_task_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_task_id_seq OWNER TO kura;

--
-- Name: kura_task_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_task_id_seq OWNED BY public.kura_task.id;


--
-- Name: kura_task_owner_action; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_task_owner_action (
    id bigint NOT NULL,
    wait_id bigint NOT NULL,
    ord smallint NOT NULL,
    kind text NOT NULL,
    command text,
    node text NOT NULL,
    cwd text,
    check_text text NOT NULL,
    requires_path text,
    state text DEFAULT 'pending'::text NOT NULL,
    ran_at timestamp with time zone,
    ran_by text,
    exit_code integer,
    duration_s integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    CONSTRAINT kura_task_owner_action_check_text_check CHECK (((length(btrim(check_text)) >= 1) AND (length(btrim(check_text)) <= 300))),
    CONSTRAINT kura_task_owner_action_command_check CHECK (((command IS NULL) OR ((length(btrim(command)) >= 1) AND (length(btrim(command)) <= 1000)))),
    CONSTRAINT kura_task_owner_action_created_by_check CHECK (((length(btrim(created_by)) >= 1) AND (length(btrim(created_by)) <= 80))),
    CONSTRAINT kura_task_owner_action_cwd_check CHECK (((cwd IS NULL) OR ((length(btrim(cwd)) >= 1) AND (length(btrim(cwd)) <= 300)))),
    CONSTRAINT kura_task_owner_action_duration_s_check CHECK (((duration_s IS NULL) OR (duration_s >= 0))),
    CONSTRAINT kura_task_owner_action_kind_check CHECK ((kind = ANY (ARRAY['command'::text, 'physical'::text]))),
    CONSTRAINT kura_task_owner_action_line CHECK (((kind = 'command'::text) = (command IS NOT NULL))),
    CONSTRAINT kura_task_owner_action_node_check CHECK ((node ~ '^[a-z][a-z0-9_-]{0,63}$'::text)),
    CONSTRAINT kura_task_owner_action_ord_check CHECK (((ord >= 1) AND (ord <= 99))),
    CONSTRAINT kura_task_owner_action_ran CHECK ((((state = 'pending'::text) = (ran_at IS NULL)) AND ((ran_at IS NULL) = (ran_by IS NULL)))),
    CONSTRAINT kura_task_owner_action_ran_by_check CHECK (((ran_by IS NULL) OR ((length(btrim(ran_by)) >= 1) AND (length(btrim(ran_by)) <= 80)))),
    CONSTRAINT kura_task_owner_action_requires_path_check CHECK (((requires_path IS NULL) OR ((requires_path ~ '^[A-Za-z0-9_][A-Za-z0-9_./-]*$'::text) AND (length(requires_path) <= 300)))),
    CONSTRAINT kura_task_owner_action_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'ran'::text, 'failed'::text, 'skipped'::text])))
);


ALTER TABLE public.kura_task_owner_action OWNER TO kura;

--
-- Name: kura_task_owner_action_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_task_owner_action_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_task_owner_action_id_seq OWNER TO kura;

--
-- Name: kura_task_owner_action_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_task_owner_action_id_seq OWNED BY public.kura_task_owner_action.id;


--
-- Name: kura_task_wait; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.kura_task_wait (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    on_kind text NOT NULL,
    on_ref text NOT NULL,
    on_task bigint,
    on_at timestamp with time zone,
    what text DEFAULT ''::text NOT NULL,
    standing text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    settled_at timestamp with time zone,
    settled_by text,
    settled_via text,
    CONSTRAINT kura_task_wait_at CHECK (((on_kind = 'at'::text) = (on_at IS NOT NULL))),
    CONSTRAINT kura_task_wait_created_by_check CHECK (((length(btrim(created_by)) >= 1) AND (length(btrim(created_by)) <= 80))),
    CONSTRAINT kura_task_wait_not_itself CHECK ((on_task IS DISTINCT FROM task_id)),
    CONSTRAINT kura_task_wait_on_kind_check CHECK ((on_kind = ANY (ARRAY['task'::text, 'agent'::text, 'owner'::text, 'at'::text, 'event'::text]))),
    CONSTRAINT kura_task_wait_on_ref_check CHECK (((length(btrim(on_ref)) >= 1) AND (length(btrim(on_ref)) <= 120))),
    CONSTRAINT kura_task_wait_settled CHECK ((((standing = 'pending'::text) = (settled_at IS NULL)) AND ((settled_at IS NULL) = (settled_via IS NULL)))),
    CONSTRAINT kura_task_wait_settled_by_check CHECK (((settled_by IS NULL) OR ((length(btrim(settled_by)) >= 1) AND (length(btrim(settled_by)) <= 80)))),
    CONSTRAINT kura_task_wait_settled_via_check CHECK (((settled_via IS NULL) OR (settled_via = ANY (ARRAY['rule'::text, 'token'::text, 'machine_key'::text])))),
    CONSTRAINT kura_task_wait_standing_check CHECK ((standing = ANY (ARRAY['pending'::text, 'satisfied'::text, 'failed'::text, 'retired'::text]))),
    CONSTRAINT kura_task_wait_task CHECK (((on_kind = 'task'::text) = (on_task IS NOT NULL))),
    CONSTRAINT kura_task_wait_what_check CHECK ((length(what) <= 300))
);


ALTER TABLE public.kura_task_wait OWNER TO kura;

--
-- Name: kura_task_wait_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.kura_task_wait_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.kura_task_wait_id_seq OWNER TO kura;

--
-- Name: kura_task_wait_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.kura_task_wait_id_seq OWNED BY public.kura_task_wait.id;


--
-- Name: link_kind; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.link_kind (
    kind text NOT NULL,
    level text NOT NULL,
    meaning text NOT NULL,
    CONSTRAINT link_kind_level_check CHECK ((level = ANY (ARRAY['work'::text, 'collection'::text])))
);


ALTER TABLE public.link_kind OWNER TO kura;

--
-- Name: lora_asset_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_asset_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_asset_id_seq OWNER TO kura;

--
-- Name: lora_asset_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_asset_id_seq OWNED BY public.lora_asset.id;


--
-- Name: lora_caption; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_caption (
    sha256 text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_caption_sha256_check CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.lora_caption OWNER TO kura;

--
-- Name: lora_concept; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_concept (
    id integer NOT NULL,
    lora_id integer NOT NULL,
    trigger text NOT NULL,
    description text
);


ALTER TABLE public.lora_concept OWNER TO kura;

--
-- Name: TABLE lora_concept; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.lora_concept IS 'Trigger words for a LoRA (multiple for multi-concept LoRAs, e.g. sekalistyle + daioostyle).';


--
-- Name: lora_concept_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_concept_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_concept_id_seq OWNER TO kura;

--
-- Name: lora_concept_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_concept_id_seq OWNED BY public.lora_concept.id;


--
-- Name: lora_deployment; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_deployment (
    id integer NOT NULL,
    asset_id integer NOT NULL,
    surface text NOT NULL,
    target text NOT NULL,
    weight real,
    action text NOT NULL,
    reason text NOT NULL,
    by text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_deployment_action_check CHECK ((action = ANY (ARRAY['add'::text, 'remove'::text]))),
    CONSTRAINT lora_deployment_surface_check CHECK ((surface = ANY (ARRAY['preset'::text, 'wildcard'::text, 'auto'::text])))
);


ALTER TABLE public.lora_deployment OWNER TO kura;

--
-- Name: lora_deployment_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_deployment_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_deployment_id_seq OWNER TO kura;

--
-- Name: lora_deployment_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_deployment_id_seq OWNED BY public.lora_deployment.id;


--
-- Name: lora_evaluation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_evaluation (
    id integer NOT NULL,
    asset_id integer NOT NULL,
    compared_asset_id integer,
    plan_sha256 text NOT NULL,
    verdict text NOT NULL,
    findings jsonb DEFAULT '{}'::jsonb NOT NULL,
    image_ref text NOT NULL,
    judged_by text NOT NULL,
    judged_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_evaluation_verdict_check CHECK ((verdict = ANY (ARRAY['better'::text, 'same'::text, 'worse'::text, 'not_better'::text])))
);


ALTER TABLE public.lora_evaluation OWNER TO kura;

--
-- Name: lora_evaluation_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_evaluation_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_evaluation_id_seq OWNER TO kura;

--
-- Name: lora_evaluation_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_evaluation_id_seq OWNED BY public.lora_evaluation.id;


--
-- Name: lora_file_digest; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_file_digest (
    file_sha256 text NOT NULL,
    content_sha256 text NOT NULL,
    asset_id integer,
    computed_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.lora_file_digest OWNER TO kura;

--
-- Name: lora_gate; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_gate (
    id integer NOT NULL,
    set_id integer NOT NULL,
    check_name text NOT NULL,
    passed boolean NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    checked_by text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.lora_gate OWNER TO kura;

--
-- Name: lora_gate_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_gate_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_gate_id_seq OWNER TO kura;

--
-- Name: lora_gate_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_gate_id_seq OWNED BY public.lora_gate.id;


--
-- Name: lora_generation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_generation (
    id bigint NOT NULL,
    request_id text NOT NULL,
    params_sha256 text NOT NULL,
    pool_id integer NOT NULL,
    asset_id integer,
    run_id integer,
    name text NOT NULL,
    base_model text DEFAULT 'anima'::text NOT NULL,
    host text NOT NULL,
    state text DEFAULT 'building_dataset'::text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    teachers_count integer,
    excluded_counts jsonb,
    dataset_dir text,
    dataset_sha256 text,
    policy_version text,
    check_pool_id integer,
    check_facts jsonb,
    error text,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_generation_state_check CHECK ((state = ANY (ARRAY['building_dataset'::text, 'awaiting_training'::text, 'training'::text, 'checking'::text, 'ready'::text, 'failed'::text, 'cancelled'::text])))
);


ALTER TABLE public.lora_generation OWNER TO kura;

--
-- Name: lora_generation_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_generation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_generation_id_seq OWNER TO kura;

--
-- Name: lora_generation_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_generation_id_seq OWNED BY public.lora_generation.id;


--
-- Name: lora_judgment; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_judgment (
    id bigint NOT NULL,
    post_id integer,
    external_ref text,
    derivation text DEFAULT ''::text NOT NULL,
    derived_ref text DEFAULT ''::text NOT NULL,
    question text NOT NULL,
    model text NOT NULL,
    prompt_sha256 text,
    answer jsonb NOT NULL,
    judged_by text NOT NULL,
    judged_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_judgment_check CHECK (((post_id IS NULL) <> (external_ref IS NULL))),
    CONSTRAINT lora_judgment_derivation_check CHECK ((derivation = ANY (ARRAY[''::text, 'crop'::text, 'frame'::text, 'pose'::text, 'composite'::text])))
);


ALTER TABLE public.lora_judgment OWNER TO kura;

--
-- Name: lora_judgment_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_judgment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_judgment_id_seq OWNER TO kura;

--
-- Name: lora_judgment_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_judgment_id_seq OWNED BY public.lora_judgment.id;


--
-- Name: lora_training_run; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_training_run (
    id integer NOT NULL,
    asset_id integer NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    cur_step integer,
    total_steps integer,
    cur_epoch integer,
    eta_seconds integer,
    progress_at timestamp with time zone,
    final_loss real,
    params jsonb,
    job_spec jsonb,
    exit_code integer,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    resume_state_path text,
    resume_count integer DEFAULT 0 NOT NULL,
    backfilled boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_lora_training_run_state CHECK ((state = ANY (ARRAY['queued'::text, 'admitted'::text, 'running'::text, 'held'::text, 'yielded'::text, 'done'::text, 'failed'::text, 'cancelled'::text])))
);


ALTER TABLE public.lora_training_run OWNER TO kura;

--
-- Name: COLUMN lora_training_run.job_spec; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.lora_training_run.job_spec IS 'Schemaless run state (attempt/started_at/pid/container_id/mount_snapshot/log_path/output_dir/completed_at/exit_code/warnings[]/gate_event/queue{...}). Notable optional key: dataset_dir (HOST-absolute kohya dataset path) -- when the launcher passes it to /start, lora_post/lora_concept auto-populate from the dataset (api/lora_post_resolve.py); unresolved files surface as a lora_post_unresolved warning in warnings[], not a training failure.';


--
-- Name: lora_model; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.lora_model AS
 SELECT a.id,
    a.name,
        CASE
            WHEN (a.status = ANY (ARRAY['available'::text, 'retired'::text])) THEN a.status
            WHEN (r.state = ANY (ARRAY['running'::text, 'held'::text, 'yielded'::text])) THEN 'training'::text
            WHEN (r.state = ANY (ARRAY['failed'::text, 'cancelled'::text])) THEN 'failed'::text
            ELSE 'queued'::text
        END AS status,
    a.origin,
    a.kind,
    a.base_model,
    a.canonical_path,
    a.comfy_ref,
    a.sha256,
    a.size_bytes,
    a.created_by,
    a.source_url,
    a.preview_post_id,
    r.params,
    r.job_spec,
    r.final_loss,
    r.cur_step,
    r.total_steps,
    r.cur_epoch,
    r.eta_seconds,
    r.progress_at,
    a.created_at,
    a.imported_at,
    GREATEST(a.updated_at, COALESCE(r.updated_at, a.updated_at)) AS updated_at,
    a.notes
   FROM (public.lora_asset a
     LEFT JOIN LATERAL ( SELECT t.id,
            t.asset_id,
            t.state,
            t.cur_step,
            t.total_steps,
            t.cur_epoch,
            t.eta_seconds,
            t.progress_at,
            t.final_loss,
            t.params,
            t.job_spec,
            t.exit_code,
            t.started_at,
            t.completed_at,
            t.resume_state_path,
            t.resume_count,
            t.backfilled,
            t.created_at,
            t.updated_at
           FROM public.lora_training_run t
          WHERE (t.asset_id = a.id)
          ORDER BY t.id DESC
         LIMIT 1) r ON (true));


ALTER VIEW public.lora_model OWNER TO kura;

--
-- Name: lora_policy; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_policy (
    version integer NOT NULL,
    rules jsonb NOT NULL,
    file_sha256 text NOT NULL,
    git_commit text NOT NULL,
    decided_by text NOT NULL,
    rationale text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lora_policy_version_check CHECK ((version > 0))
);


ALTER TABLE public.lora_policy OWNER TO kura;

--
-- Name: lora_post; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_post (
    id integer NOT NULL,
    lora_id integer NOT NULL,
    concept_id integer,
    post_id integer NOT NULL
);


ALTER TABLE public.lora_post OWNER TO kura;

--
-- Name: TABLE lora_post; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.lora_post IS 'Authoritative LoRA training provenance: the exact kura posts (per concept) a LoRA was trained on. AUTO-POPULATED at training start when POST /loras/{id}/start receives an optional dataset_dir (HOST-absolute kohya dataset path) -- see api/lora_post_resolve.py for the resolution ladder (filename fast-path p{id}/sk_{id} -> direct md5 vs post.checksum_md5 -> ASIN/pixel backtrace vs char-bins*/). Omitting dataset_dir (still the default for most callers) leaves rows empty for that asset; scripts/lora_register_posts.py --apply is the manual backfill path for pre-existing gaps. lora_pool is a VIEW derived FROM this table (post -> pool rollup), never write it directly.';


--
-- Name: pool_post; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_post (
    pool_id integer NOT NULL,
    post_id integer NOT NULL,
    ord integer NOT NULL,
    added_by text
);


ALTER TABLE public.pool_post OWNER TO kura;

--
-- Name: lora_pool; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.lora_pool AS
 SELECT lp.lora_id,
    lp.concept_id,
    pp.pool_id,
    (count(*))::integer AS image_count
   FROM (public.lora_post lp
     JOIN public.pool_post pp ON ((pp.post_id = lp.post_id)))
  GROUP BY lp.lora_id, lp.concept_id, pp.pool_id;


ALTER VIEW public.lora_pool OWNER TO kura;

--
-- Name: VIEW lora_pool; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON VIEW public.lora_pool IS 'Derived rollup of lora_post → pools (via pool_post). Powers the pool-list trained? badge + card source chips. Do not write; edit lora_post.';


--
-- Name: lora_post_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_post_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_post_id_seq OWNER TO kura;

--
-- Name: lora_post_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_post_id_seq OWNED BY public.lora_post.id;


--
-- Name: lora_recipe; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_recipe (
    id integer NOT NULL,
    family text NOT NULL,
    version_label text NOT NULL,
    parent_recipe_id integer,
    asset_id integer,
    body jsonb NOT NULL,
    file_path text NOT NULL,
    file_sha256 text NOT NULL,
    git_commit text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.lora_recipe OWNER TO kura;

--
-- Name: lora_recipe_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_recipe_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_recipe_id_seq OWNER TO kura;

--
-- Name: lora_recipe_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_recipe_id_seq OWNED BY public.lora_recipe.id;


--
-- Name: lora_run_metric; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_run_metric (
    run_id integer NOT NULL,
    step integer NOT NULL,
    epoch integer,
    loss real,
    avr_loss real,
    lr real,
    at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.lora_run_metric OWNER TO kura;

--
-- Name: lora_scope_stat; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_scope_stat (
    scope_kind text NOT NULL,
    scope_key text NOT NULL,
    policy_version integer NOT NULL,
    counts jsonb NOT NULL,
    breakdown jsonb NOT NULL,
    computed_at timestamp with time zone NOT NULL,
    compute_ms integer NOT NULL,
    CONSTRAINT lora_scope_stat_scope_kind_check CHECK ((scope_kind = ANY (ARRAY['tag'::text, 'pool'::text])))
);


ALTER TABLE public.lora_scope_stat OWNER TO kura;

--
-- Name: lora_teacher_member; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_teacher_member (
    id bigint NOT NULL,
    set_id integer NOT NULL,
    post_id integer,
    external_ref text,
    derivation text DEFAULT ''::text NOT NULL,
    derived_ref text DEFAULT ''::text NOT NULL,
    subset text,
    included boolean NOT NULL,
    reasons text[] DEFAULT '{}'::text[] NOT NULL,
    judgment_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    image_sha256 text,
    caption_sha256 text,
    license text,
    replaces_post_id integer,
    age_basis text,
    state text,
    CONSTRAINT lora_teacher_member_check CHECK (((post_id IS NULL) <> (external_ref IS NULL))),
    CONSTRAINT lora_teacher_member_check1 CHECK ((included = (reasons = '{}'::text[]))),
    CONSTRAINT lora_teacher_member_check2 CHECK (((NOT included) OR (age_basis IS NOT NULL))),
    CONSTRAINT lora_teacher_member_derivation_check CHECK ((derivation = ANY (ARRAY[''::text, 'crop'::text, 'frame'::text, 'pose'::text, 'composite'::text]))),
    CONSTRAINT lora_teacher_member_state CHECK (((state IS NULL) OR (state = 'adopted'::text) OR (NOT included))),
    CONSTRAINT lora_teacher_member_state_check CHECK ((state = ANY (ARRAY['seen'::text, 'adopted'::text, 'rejected'::text])))
);


ALTER TABLE public.lora_teacher_member OWNER TO kura;

--
-- Name: lora_teacher_member_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_teacher_member_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_teacher_member_id_seq OWNER TO kura;

--
-- Name: lora_teacher_member_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_teacher_member_id_seq OWNED BY public.lora_teacher_member.id;


--
-- Name: lora_teacher_set; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.lora_teacher_set (
    id integer NOT NULL,
    recipe_id integer,
    policy_version integer NOT NULL,
    sha256 text NOT NULL,
    counts jsonb NOT NULL,
    built_by text NOT NULL,
    built_at timestamp with time zone DEFAULT now() NOT NULL,
    frozen_at timestamp with time zone,
    asset_id integer,
    source_pool_id integer,
    teacher_ids_sha256 text,
    CONSTRAINT lora_teacher_set_origin CHECK (((recipe_id IS NOT NULL) OR ((asset_id IS NOT NULL) AND (source_pool_id IS NOT NULL) AND (teacher_ids_sha256 IS NOT NULL)))),
    CONSTRAINT lora_teacher_set_teacher_ids_sha256_check CHECK ((teacher_ids_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.lora_teacher_set OWNER TO kura;

--
-- Name: lora_teacher_set_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_teacher_set_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_teacher_set_id_seq OWNER TO kura;

--
-- Name: lora_teacher_set_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_teacher_set_id_seq OWNED BY public.lora_teacher_set.id;


--
-- Name: lora_training_run_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.lora_training_run_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.lora_training_run_id_seq OWNER TO kura;

--
-- Name: lora_training_run_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.lora_training_run_id_seq OWNED BY public.lora_training_run.id;


--
-- Name: pool; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool (
    id integer NOT NULL,
    version integer NOT NULL,
    description text,
    category_id integer NOT NULL,
    creation_time timestamp without time zone NOT NULL,
    last_edit_time timestamp without time zone,
    meta_tagging_status text DEFAULT 'pending'::text NOT NULL,
    meta_tagging_locked_until timestamp with time zone,
    meta_tagging_attempts integer DEFAULT 0 NOT NULL,
    meta_tagging_last_error text,
    cover_post_id integer,
    verify_status text,
    tagger_source text,
    hidden boolean DEFAULT false NOT NULL,
    membership_criteria jsonb,
    CONSTRAINT pool_meta_tagging_status_chk CHECK ((meta_tagging_status = ANY (ARRAY['pending'::text, 'done'::text, 'failed'::text, 'skipped'::text])))
);


ALTER TABLE public.pool OWNER TO kura;

--
-- Name: pool_category; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_category (
    id integer CONSTRAINT pool_category_id_not_null1 NOT NULL,
    version integer NOT NULL,
    name character varying(32) NOT NULL,
    color character varying(32) NOT NULL,
    "default" boolean NOT NULL
);


ALTER TABLE public.pool_category OWNER TO kura;

--
-- Name: pool_category_gap; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_category_gap (
    category_id integer NOT NULL,
    pool_id integer NOT NULL,
    posts integer NOT NULL,
    missing integer NOT NULL,
    refreshed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT pool_category_gap_check CHECK (((missing >= 0) AND (missing <= posts))),
    CONSTRAINT pool_category_gap_posts_check CHECK ((posts >= 0))
);


ALTER TABLE public.pool_category_gap OWNER TO kura;

--
-- Name: pool_category_gap_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_category_gap_pass (
    id boolean DEFAULT true NOT NULL,
    completed_at timestamp with time zone NOT NULL,
    pools integer NOT NULL,
    seconds real NOT NULL,
    CONSTRAINT pool_category_gap_pass_id_check CHECK (id)
);


ALTER TABLE public.pool_category_gap_pass OWNER TO kura;

--
-- Name: pool_category_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.pool_category_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.pool_category_id_seq OWNER TO kura;

--
-- Name: pool_category_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.pool_category_id_seq OWNED BY public.pool_category.id;


--
-- Name: pool_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.pool_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.pool_id_seq OWNER TO kura;

--
-- Name: pool_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.pool_id_seq OWNED BY public.pool.id;


--
-- Name: pool_name; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_name (
    pool_name_id integer NOT NULL,
    pool_id integer NOT NULL,
    name character varying(256) NOT NULL,
    ord integer NOT NULL
);


ALTER TABLE public.pool_name OWNER TO kura;

--
-- Name: pool_name_pool_name_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.pool_name_pool_name_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.pool_name_pool_name_id_seq OWNER TO kura;

--
-- Name: pool_name_pool_name_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.pool_name_pool_name_id_seq OWNED BY public.pool_name.pool_name_id;


--
-- Name: pool_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_state (
    pool_id integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    scope text
);


ALTER TABLE public.pool_state OWNER TO kura;

--
-- Name: pool_url; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.pool_url (
    pool_id integer NOT NULL,
    url text NOT NULL,
    is_primary boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expected_count integer,
    observed_count integer,
    last_observed_at timestamp with time zone
);


ALTER TABLE public.pool_url OWNER TO kura;

--
-- Name: post; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post (
    id integer NOT NULL,
    user_id integer,
    creation_time timestamp without time zone NOT NULL,
    last_edit_time timestamp without time zone,
    safety character varying(32) NOT NULL,
    type character varying(32) NOT NULL,
    checksum character varying(64) NOT NULL,
    source character varying(2048),
    file_size bigint,
    image_width integer,
    image_height integer,
    "mime-type" character varying(32) NOT NULL,
    version integer NOT NULL,
    flags character varying(32),
    checksum_md5 character varying(32),
    primary_pool_id integer,
    original_filename text,
    data bytea,
    sha256 bytea,
    perceptual_hash bytea,
    duplicate_of integer,
    status text DEFAULT 'pending'::text,
    tags text[],
    tags_search text[],
    perceptual_hash_bands integer[],
    perceptual_distance smallint,
    thumbnail bytea,
    media_location text,
    creation_at timestamp with time zone GENERATED ALWAYS AS ((creation_time AT TIME ZONE 'UTC'::text)),
    CONSTRAINT ck_post_media_location CHECK (((media_location IS NULL) OR (media_location = ANY (ARRAY['pg'::text, 'hdd'::text])))),
    CONSTRAINT ck_post_status CHECK (((status IS NULL) OR (status = ANY (ARRAY['pending'::text, 'ok'::text, 'exact_dup'::text, 'pixel_dup'::text, 'near_dup'::text, 'corrupt'::text, 'lost'::text]))))
)
WITH (autovacuum_vacuum_scale_factor='0.02', autovacuum_analyze_scale_factor='0.01');
ALTER TABLE ONLY public.post ALTER COLUMN data SET STORAGE EXTERNAL;
ALTER TABLE ONLY public.post ALTER COLUMN tags_search SET STATISTICS 10000;
ALTER TABLE ONLY public.post ALTER COLUMN thumbnail SET STORAGE EXTERNAL;


ALTER TABLE public.post OWNER TO kura;

--
-- Name: COLUMN post.data; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.data IS 'Web-delivery media bytes: WebP transcode (long-edge cap 1600, q82) of the original. WebP chosen over AVIF for fast decode under manga infinite-scroll. Non-NULL only for status=ok images stored in PG (media_location=pg). Videos/oversize keep data NULL (media_location=hdd); the full-fidelity original always lives on the HDD backup.';


--
-- Name: COLUMN post.sha256; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.sha256 IS 'SHA-256 (32 raw bytes) of the ORIGINAL SOURCE image — the sole identity key for dedup / collision. NOT the hash of post.data (a re-compressed WebP transcode). Distinct from legacy checksum (SHA-1) / checksum_md5 (MD5).';


--
-- Name: COLUMN post.perceptual_hash; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.perceptual_hash IS '64-bit dHash (difference hash: 9x8 grayscale, adjacent-pixel sign). Scale-invariant near-duplicate detection. NOT cryptographic, NOT a DCT pHash. Candidate lookup via perceptual_hash_bands (GIN).';


--
-- Name: COLUMN post.duplicate_of; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.duplicate_of IS 'When status in (exact_dup, near_dup): the kept representative post this row was deduped into. data is NULL for dup rows; the original stays recoverable from the HDD backup.';


--
-- Name: COLUMN post.status; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.status IS 'pg-native media lifecycle: pending|ok|exact_dup|near_dup|corrupt|lost. ok = displayable representative (data present). Distinct from the legacy szurubooru tagging_status column.';


--
-- Name: COLUMN post.tags; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.tags IS 'Denormalized direct tag membership (primary tag-name per post_tag row). Authoritative once post_tag is dropped in Phase 6.';


--
-- Name: COLUMN post.tags_search; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.tags_search IS 'tags plus implication closure; GIN-indexed for tags_search @> ARRAY[...] multi-tag search.';


--
-- Name: COLUMN post.perceptual_hash_bands; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.perceptual_hash_bands IS 'Position-encoded bands of perceptual_hash for multi-index hashing: each element = (band_index << 16) | band_value16 (band_index 0..3, value = one 16-bit slice of the 64-bit dHash). GIN array_ops makes bands && ARRAY[...] position-AWARE (a shared element implies same index AND value), so it yields true MIH candidates; verify with Hamming distance on perceptual_hash. Backfill MUST encode this way.';


--
-- Name: COLUMN post.perceptual_distance; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.perceptual_distance IS 'Hamming distance between perceptual_hash and duplicate_of at cull time (audit / threshold tuning). NULL unless status=near_dup.';


--
-- Name: COLUMN post.thumbnail; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.thumbnail IS 'Grid/list thumbnail: WebP (~320px long edge, q75, ~12KB). Set for every displayable (status=ok) post including video (poster frame).';


--
-- Name: COLUMN post.media_location; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.media_location IS 'For status=ok posts, where the full-resolution body lives: pg = in post.data (AVIF); hdd = on the HDD backup (video / oversize), post.data NULL. The serving layer reads this to choose the byte source.';


--
-- Name: COLUMN post.creation_at; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post.creation_at IS 'creation_time (naive UTC, szurubooru 由来) を timestamptz として読む口。now() と直接比べてよい。creation_time を now() と比べると session TimeZone で 暗黙キャストされ 9 時間ずれる (2026-09-02、423 件入った直後に 0 が返った)。';


--
-- Name: post_archive; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_archive (
    post_id integer NOT NULL,
    archived_as text NOT NULL,
    twin_post_id integer NOT NULL,
    pair_id integer,
    batch text,
    decided_by text NOT NULL,
    always boolean DEFAULT false NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT post_archive_archived_as_check CHECK ((archived_as = 'censored_twin'::text)),
    CONSTRAINT post_archive_check CHECK ((twin_post_id <> post_id))
);


ALTER TABLE public.post_archive OWNER TO kura;

--
-- Name: post_category_count; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_category_count (
    post_id integer NOT NULL,
    category_id integer NOT NULL,
    n integer NOT NULL,
    CONSTRAINT post_category_count_n_check CHECK ((n > 0))
);


ALTER TABLE public.post_category_count OWNER TO kura;

--
-- Name: post_category_count_category; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_category_count_category (
    category_id integer NOT NULL
);


ALTER TABLE public.post_category_count_category OWNER TO kura;

--
-- Name: post_category_count_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_category_count_pass (
    id smallint CONSTRAINT post_character_count_pass_id_not_null NOT NULL,
    started_at timestamp with time zone DEFAULT now() CONSTRAINT post_character_count_pass_started_at_not_null NOT NULL,
    next_post_id integer DEFAULT 0 CONSTRAINT post_character_count_pass_next_post_id_not_null NOT NULL,
    completed_at timestamp with time zone,
    drift integer DEFAULT 0 CONSTRAINT post_character_count_pass_drift_not_null NOT NULL,
    drift_by_category jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT post_character_count_pass_id_check CHECK ((id = 1))
);


ALTER TABLE public.post_category_count_pass OWNER TO kura;

--
-- Name: post_censor_review; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_censor_review (
    id integer NOT NULL,
    post_id integer NOT NULL,
    image_sha256 bytea,
    post_version_seen integer,
    state text DEFAULT 'partial'::text NOT NULL,
    has_no_censor boolean DEFAULT false NOT NULL,
    reviewed_by integer,
    reviewed_at timestamp with time zone,
    teacher_excluded boolean DEFAULT false NOT NULL
);


ALTER TABLE public.post_censor_review OWNER TO kura;

--
-- Name: post_censor_review_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.post_censor_review_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.post_censor_review_id_seq OWNER TO kura;

--
-- Name: post_censor_review_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.post_censor_review_id_seq OWNED BY public.post_censor_review.id;


--
-- Name: tag_category; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_category (
    id integer CONSTRAINT tag_category_id_not_null1 NOT NULL,
    name character varying(32) NOT NULL,
    color character varying(32) NOT NULL,
    "default" boolean NOT NULL,
    version integer NOT NULL,
    "order" integer NOT NULL
);


ALTER TABLE public.tag_category OWNER TO kura;

--
-- Name: post_character_count; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_character_count AS
 SELECT post_id,
    n
   FROM public.post_category_count p
  WHERE (category_id = ( SELECT c.id
           FROM public.tag_category c
          WHERE ((c.name)::text = 'character'::text)));


ALTER VIEW public.post_character_count OWNER TO kura;

--
-- Name: post_character_count_0247; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_character_count_0247 (
    post_id integer CONSTRAINT post_character_count_post_id_not_null NOT NULL,
    n integer CONSTRAINT post_character_count_n_not_null NOT NULL,
    CONSTRAINT post_character_count_n_check CHECK ((n > 0))
);


ALTER TABLE public.post_character_count_0247 OWNER TO kura;

--
-- Name: post_character_count_pass; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_character_count_pass AS
 SELECT id,
    started_at,
    next_post_id,
    completed_at,
    drift
   FROM public.post_category_count_pass;


ALTER VIEW public.post_character_count_pass OWNER TO kura;

--
-- Name: post_collection; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_collection (
    post_id integer NOT NULL,
    collection_id integer NOT NULL
);


ALTER TABLE public.post_collection OWNER TO kura;

--
-- Name: post_source_declaration; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_source_declaration (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    site text NOT NULL,
    work_ref text NOT NULL,
    key text NOT NULL,
    value text NOT NULL,
    raw text,
    observed_at timestamp with time zone DEFAULT now() NOT NULL,
    read_from text NOT NULL,
    CONSTRAINT post_source_declaration_key_check CHECK ((key = 'ai_generated'::text)),
    CONSTRAINT post_source_declaration_raw_check CHECK (((raw IS NULL) OR (length(raw) <= 64))),
    CONSTRAINT post_source_declaration_read_from_check CHECK ((read_from = ANY (ARRAY['ingest'::text, 'refetch'::text]))),
    CONSTRAINT post_source_declaration_site_check CHECK ((site ~ '^[a-z][a-z0-9_]{0,31}$'::text)),
    CONSTRAINT post_source_declaration_value CHECK (((key = 'ai_generated'::text) AND (value = ANY (ARRAY['ai'::text, 'not_ai'::text, 'unstated'::text])))),
    CONSTRAINT post_source_declaration_work_ref_check CHECK (((length(btrim(work_ref)) >= 1) AND (length(btrim(work_ref)) <= 64)))
);


ALTER TABLE public.post_source_declaration OWNER TO kura;

--
-- Name: post_source_declaration_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_source_declaration_current AS
 SELECT DISTINCT ON (post_id, site, key) id,
    post_id,
    site,
    work_ref,
    key,
    value,
    raw,
    observed_at,
    read_from
   FROM public.post_source_declaration
  ORDER BY post_id, site, key, id DESC;


ALTER VIEW public.post_source_declaration_current OWNER TO kura;

--
-- Name: post_declared_ai; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_declared_ai AS
 SELECT post_id,
    site,
    value
   FROM public.post_source_declaration_current
  WHERE (key = 'ai_generated'::text);


ALTER VIEW public.post_declared_ai OWNER TO kura;

--
-- Name: post_displayable; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_displayable AS
 SELECT id,
    "mime-type" AS mime,
    image_width,
    image_height,
    file_size,
    tags,
    tags_search,
    sha256,
    perceptual_hash,
    media_location,
    (thumbnail IS NOT NULL) AS has_thumbnail,
    (data IS NOT NULL) AS body_in_pg
   FROM public.post
  WHERE (status = 'ok'::text);


ALTER VIEW public.post_displayable OWNER TO kura;

--
-- Name: post_favorite; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_favorite (
    post_id integer NOT NULL,
    user_id integer NOT NULL,
    "time" timestamp without time zone NOT NULL
);


ALTER TABLE public.post_favorite OWNER TO kura;

--
-- Name: post_generation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_generation (
    post_id integer NOT NULL,
    model text,
    prompt text,
    preset text,
    seed bigint,
    loras text[] DEFAULT '{}'::text[] NOT NULL,
    derived_from integer,
    reference_post_id integer,
    batch text,
    note text,
    read_from text NOT NULL
);


ALTER TABLE public.post_generation OWNER TO kura;

--
-- Name: post_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.post_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.post_id_seq OWNER TO kura;

--
-- Name: post_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.post_id_seq OWNED BY public.post.id;


--
-- Name: post_learning_exclusion; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_learning_exclusion (
    post_id integer NOT NULL
);


ALTER TABLE public.post_learning_exclusion OWNER TO kura;

--
-- Name: post_link; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_link (
    post_id integer NOT NULL,
    kind text NOT NULL,
    key text NOT NULL
);


ALTER TABLE public.post_link OWNER TO kura;

--
-- Name: post_listing; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_listing (
    post_id integer NOT NULL,
    safety character varying(32),
    file_size bigint,
    hidden_only boolean DEFAULT false NOT NULL,
    hidden_by_tag boolean DEFAULT false NOT NULL,
    archived boolean DEFAULT false NOT NULL
)
WITH (parallel_workers='8');


ALTER TABLE public.post_listing OWNER TO kura;

--
-- Name: post_original_problem; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_original_problem (
    post_id integer NOT NULL,
    kind text NOT NULL,
    observed_sha1 text,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    detected_by text NOT NULL,
    note text NOT NULL,
    resolved_at timestamp with time zone,
    resolved_by text,
    CONSTRAINT post_original_problem_check CHECK (((resolved_at IS NULL) = (resolved_by IS NULL))),
    CONSTRAINT post_original_problem_check1 CHECK (((kind <> 'bytes_mismatch'::text) OR (observed_sha1 IS NOT NULL))),
    CONSTRAINT post_original_problem_detected_by_check CHECK ((length(detected_by) > 0)),
    CONSTRAINT post_original_problem_kind_check CHECK ((kind = ANY (ARRAY['bytes_mismatch'::text, 'file_missing'::text, 'corrupt'::text, 'encrypted'::text]))),
    CONSTRAINT post_original_problem_note_check CHECK ((length(note) > 0)),
    CONSTRAINT post_original_problem_observed_sha1_check CHECK ((observed_sha1 ~ '^[0-9a-f]{40}$'::text))
);


ALTER TABLE public.post_original_problem OWNER TO kura;

--
-- Name: post_rendition; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_rendition (
    post_id integer NOT NULL,
    kind text NOT NULL,
    sha256 bytea NOT NULL,
    recipe text NOT NULL,
    attached_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT post_rendition_kind_check CHECK ((kind = ANY (ARRAY['view'::text, 'thumb'::text]))),
    CONSTRAINT post_rendition_recipe_check CHECK (((length(recipe) >= 1) AND (length(recipe) <= 64)))
);


ALTER TABLE public.post_rendition OWNER TO kura;

--
-- Name: post_source_declaration_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

ALTER TABLE public.post_source_declaration ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.post_source_declaration_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: post_tag_actor_claim; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_tag_actor_claim AS
 SELECT c.post_id,
    c.tag_id,
    a.actor_id,
    c.claimed_at
   FROM (claim_storage.claim c
     JOIN claim_storage.actor a ON ((a.id = c.actor_key)));


ALTER VIEW public.post_tag_actor_claim OWNER TO kura;

--
-- Name: post_tag_audit; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_tag_audit (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    actor_type text NOT NULL,
    actor_id text NOT NULL,
    source text NOT NULL,
    added_tags text[] DEFAULT '{}'::text[] NOT NULL,
    removed_tags text[] DEFAULT '{}'::text[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    host text,
    release_id integer,
    execution_receipt_sha256 text,
    CONSTRAINT ck_post_tag_audit_actor_id_len CHECK ((length(actor_id) <= 500)),
    CONSTRAINT ck_post_tag_audit_actor_type CHECK ((actor_type = ANY (ARRAY['release'::text, 'human'::text, 'script'::text]))),
    CONSTRAINT ck_post_tag_audit_arrays_bounded CHECK (((cardinality(added_tags) <= 500) AND (cardinality(removed_tags) <= 500)))
)
WITH (autovacuum_vacuum_scale_factor='0.02', autovacuum_analyze_scale_factor='0.01');


ALTER TABLE public.post_tag_audit OWNER TO kura;

--
-- Name: TABLE post_tag_audit; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.post_tag_audit IS 'One row per tagging run (machine or human) that touched a post''s tags. added_tags/removed_tags are point-in-time tag NAMES (not FKs) -- a later tag rename does not retroactively change history. Append-only: see trg_post_tag_audit_append_only. Phase A (task 4328fb0e) only writes source=auto_tag; later phases (kura-tagger-audit-and-remediation, fact fe46c5fa) add manual/backfill/remediation/implication via their own migrations.';


--
-- Name: COLUMN post_tag_audit.host; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post_tag_audit.host IS 'Worker-reported hostname for this run (nodec/primary/trainer/...). NULL for older workers that predate this column.';


--
-- Name: COLUMN post_tag_audit.release_id; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.post_tag_audit.release_id IS 'tagger_release.id this run''s tags came from, when the actor is a release-registry-backed worker. NULL for patch-head-only workers, human edits, or scripts with no corresponding release row.';


--
-- Name: post_tag_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.post_tag_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.post_tag_audit_id_seq OWNER TO kura;

--
-- Name: post_tag_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.post_tag_audit_id_seq OWNED BY public.post_tag_audit.id;


--
-- Name: post_tag_pin; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_tag_pin (
    post_id integer NOT NULL,
    tag_id integer NOT NULL,
    state text NOT NULL,
    pinned_by text NOT NULL,
    audit_id bigint,
    pinned_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_post_tag_pin_state CHECK ((state = ANY (ARRAY['present'::text, 'absent'::text])))
);


ALTER TABLE public.post_tag_pin OWNER TO kura;

--
-- Name: TABLE post_tag_pin; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.post_tag_pin IS 'INV-M registry (plan fe46c5fa Step C): one row per (post,tag) a human explicitly added (state=present) or removed (state=absent) via the tag-edit API. Machine writes to post_tag are blocked against these rows by 01_post_tag_pin_guard_{ins,del} unless the transaction sets kura.tag_actor=human. audit_id is a soft pointer to the post_tag_audit row recording the same human edit (not an FK, see migration 0057 docstring). A later human edit that reverses the decision flips state in place.';


--
-- Name: post_tag_pin_machine; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_tag_pin_machine (
    post_id integer NOT NULL,
    tag_id integer NOT NULL
);


ALTER TABLE public.post_tag_pin_machine OWNER TO kura;

--
-- Name: tag_name; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_name (
    tag_name_id integer NOT NULL,
    tag_id integer NOT NULL,
    name character varying(128) NOT NULL,
    ord integer NOT NULL
);


ALTER TABLE public.tag_name OWNER TO kura;

--
-- Name: post_tagger_disagreement; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.post_tagger_disagreement AS
 SELECT t.post_id,
    u.tag,
    'tagger_added_person_said_no'::text AS kind,
    t.created_at AS at,
    t.id AS audit_id,
    t.release_id
   FROM (public.post_tag_audit t
     CROSS JOIN LATERAL unnest(t.added_tags) u(tag))
  WHERE ((t.source = 'auto_tag'::text) AND COALESCE(( SELECT (x.state = 'absent'::text)
           FROM (public.post_tag_pin x
             JOIN public.tag_name tn ON (((tn.tag_id = x.tag_id) AND ((tn.name)::text = u.tag))))
          WHERE (x.post_id = t.post_id)
         LIMIT 1), ( SELECT (u.tag = ANY (h.removed_tags))
           FROM public.post_tag_audit h
          WHERE ((h.post_id = t.post_id) AND (h.actor_type = 'human'::text) AND (split_part(h.source, ':'::text, 1) = ANY (ARRAY['manual'::text, 'bulk_remove'::text])) AND ((u.tag = ANY (h.added_tags)) OR (u.tag = ANY (h.removed_tags))))
          ORDER BY h.created_at DESC, h.id DESC
         LIMIT 1), false))
UNION ALL
 SELECT t.post_id,
    a.tag,
    'tagger_missed_person_added'::text AS kind,
    t.created_at AS at,
    t.id AS audit_id,
    t.release_id
   FROM (( SELECT h.post_id,
            u.tag,
            min(h.created_at) AS first_add
           FROM (public.post_tag_audit h
             CROSS JOIN LATERAL unnest(h.added_tags) u(tag))
          WHERE ((h.actor_type = 'human'::text) AND (split_part(h.source, ':'::text, 1) = ANY (ARRAY['manual'::text, 'bulk_remove'::text])))
          GROUP BY h.post_id, u.tag) a
     JOIN public.post_tag_audit t ON (((t.post_id = a.post_id) AND (t.source = 'auto_tag'::text) AND (t.created_at < a.first_add) AND (NOT (a.tag = ANY (t.added_tags))))))
  WHERE COALESCE(( SELECT (x.state = 'present'::text)
           FROM (public.post_tag_pin x
             JOIN public.tag_name tn ON (((tn.tag_id = x.tag_id) AND ((tn.name)::text = a.tag))))
          WHERE (x.post_id = a.post_id)
         LIMIT 1), ( SELECT (a.tag = ANY (h.added_tags))
           FROM public.post_tag_audit h
          WHERE ((h.post_id = a.post_id) AND (h.actor_type = 'human'::text) AND (split_part(h.source, ':'::text, 1) = ANY (ARRAY['manual'::text, 'bulk_remove'::text])) AND ((a.tag = ANY (h.added_tags)) OR (a.tag = ANY (h.removed_tags))))
          ORDER BY h.created_at DESC, h.id DESC
         LIMIT 1), false);


ALTER VIEW public.post_tagger_disagreement OWNER TO kura;

--
-- Name: post_tagging_work; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.post_tagging_work (
    post_id integer NOT NULL,
    status text NOT NULL,
    lease_until timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    priority integer DEFAULT 0 NOT NULL,
    CONSTRAINT post_tagging_work_priority_range CHECK (((priority >= 0) AND (priority <= 100))),
    CONSTRAINT post_tagging_work_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'done'::text, 'failed'::text, 'skipped'::text])))
);


ALTER TABLE public.post_tagging_work OWNER TO kura_reconciler;

--
-- Name: post_variant; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_variant (
    id integer NOT NULL,
    post_id integer NOT NULL,
    kind text NOT NULL,
    source_sha256 bytea,
    source_version_seen integer,
    mime_type text DEFAULT 'image/webp'::text NOT NULL,
    canvas_width integer,
    canvas_height integer,
    file_size bigint,
    variant_sha256 bytea,
    data bytea,
    thumbnail bytea,
    model text,
    params jsonb,
    review_state text DEFAULT 'unreviewed'::text NOT NULL,
    region_version integer DEFAULT 1 NOT NULL,
    created_by integer,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
ALTER TABLE ONLY public.post_variant ALTER COLUMN data SET STORAGE EXTERNAL;
ALTER TABLE ONLY public.post_variant ALTER COLUMN thumbnail SET STORAGE EXTERNAL;


ALTER TABLE public.post_variant OWNER TO kura;

--
-- Name: post_variant_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.post_variant_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.post_variant_id_seq OWNER TO kura;

--
-- Name: post_variant_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.post_variant_id_seq OWNED BY public.post_variant.id;


--
-- Name: post_work; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_work (
    post_id integer NOT NULL,
    work_id integer NOT NULL,
    group_id integer NOT NULL
);


ALTER TABLE public.post_work OWNER TO kura;

--
-- Name: post_work_dirty; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.post_work_dirty (
    post_id integer NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.post_work_dirty OWNER TO kura;

--
-- Name: rendition_object; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.rendition_object (
    sha256 bytea NOT NULL,
    mime text NOT NULL,
    byte_size bigint NOT NULL,
    width integer NOT NULL,
    height integer NOT NULL,
    CONSTRAINT rendition_object_byte_size_check CHECK ((byte_size > 0)),
    CONSTRAINT rendition_object_height_check CHECK ((height > 0)),
    CONSTRAINT rendition_object_sha256_check CHECK ((octet_length(sha256) = 32)),
    CONSTRAINT rendition_object_width_check CHECK ((width > 0))
);


ALTER TABLE public.rendition_object OWNER TO kura;

--
-- Name: ruling; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.ruling (
    id bigint NOT NULL,
    topic text NOT NULL,
    subject_kind text NOT NULL,
    subject_ref text,
    rule jsonb DEFAULT '{}'::jsonb NOT NULL,
    text text NOT NULL,
    decided_by text NOT NULL,
    via text NOT NULL,
    source_ref text,
    recorded_by_user_id integer,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    valid_until timestamp with time zone,
    supersedes bigint,
    revoked_at timestamp with time zone,
    revoked_by text,
    CONSTRAINT ruling_check CHECK (((subject_kind = 'global'::text) = (subject_ref IS NULL))),
    CONSTRAINT ruling_check1 CHECK (((via <> 'lead_transcribed'::text) OR (decided_by = 'owner'::text))),
    CONSTRAINT ruling_check2 CHECK (((via <> 'owner_screen'::text) OR (decided_by = 'owner'::text))),
    CONSTRAINT ruling_check3 CHECK (((revoked_at IS NULL) = (revoked_by IS NULL))),
    CONSTRAINT ruling_decided_by_check CHECK ((decided_by <> ''::text)),
    CONSTRAINT ruling_rule_check CHECK ((jsonb_typeof(rule) = 'object'::text)),
    CONSTRAINT ruling_subject_kind_check CHECK ((subject_kind = ANY (ARRAY['global'::text, 'tag'::text, 'pool'::text, 'post'::text, 'lora'::text, 'asset'::text, 'node'::text, 'character'::text, 'artist'::text, 'channel'::text]))),
    CONSTRAINT ruling_text_check CHECK ((text <> ''::text)),
    CONSTRAINT ruling_via_check CHECK ((via = ANY (ARRAY['owner_screen'::text, 'lead_transcribed'::text, 'agent'::text])))
);


ALTER TABLE public.ruling OWNER TO kura;

--
-- Name: ruling_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.ruling_current AS
 SELECT id,
    topic,
    subject_kind,
    subject_ref,
    rule,
    text,
    decided_by,
    via,
    source_ref,
    recorded_by_user_id,
    decided_at,
    valid_until,
    supersedes,
    revoked_at,
    revoked_by
   FROM public.ruling r
  WHERE ((revoked_at IS NULL) AND ((valid_until IS NULL) OR (valid_until > now())) AND (NOT (EXISTS ( SELECT 1
           FROM public.ruling n
          WHERE ((n.supersedes = r.id) AND (n.revoked_at IS NULL) AND ((n.valid_until IS NULL) OR (n.valid_until > now())))))));


ALTER VIEW public.ruling_current OWNER TO kura;

--
-- Name: ruling_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.ruling_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.ruling_id_seq OWNER TO kura;

--
-- Name: ruling_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.ruling_id_seq OWNED BY public.ruling.id;


--
-- Name: ruling_topic; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.ruling_topic (
    topic text NOT NULL,
    schema jsonb DEFAULT '{}'::jsonb NOT NULL,
    owner_only boolean NOT NULL,
    description text NOT NULL,
    CONSTRAINT ruling_topic_description_check CHECK ((description <> ''::text)),
    CONSTRAINT ruling_topic_schema_check CHECK (((jsonb_typeof(schema) = 'object'::text) AND ((NOT (schema ? 'required'::text)) OR (jsonb_typeof((schema -> 'required'::text)) = 'array'::text)))),
    CONSTRAINT ruling_topic_topic_check CHECK ((topic ~ '^[a-z][a-z0-9_]{0,63}$'::text))
);


ALTER TABLE public.ruling_topic OWNER TO kura;

--
-- Name: similar_cluster; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.similar_cluster (
    perceptual_hash bytea NOT NULL,
    members integer[] NOT NULL,
    n integer NOT NULL,
    max_post_id integer NOT NULL,
    has_censored boolean NOT NULL,
    has_uncensored boolean NOT NULL,
    trained boolean NOT NULL,
    change_pct real,
    refreshed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT similar_cluster_members_check CHECK ((cardinality(members) >= 2)),
    CONSTRAINT similar_cluster_n_check CHECK ((n >= 2))
);


ALTER TABLE public.similar_cluster OWNER TO kura;

--
-- Name: similar_cluster_dirty; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.similar_cluster_dirty (
    perceptual_hash bytea NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.similar_cluster_dirty OWNER TO kura;

--
-- Name: similar_cluster_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.similar_cluster_pass (
    id smallint NOT NULL,
    completed_at timestamp with time zone,
    clusters integer DEFAULT 0 NOT NULL,
    CONSTRAINT similar_cluster_pass_id_check CHECK ((id = 1))
);


ALTER TABLE public.similar_cluster_pass OWNER TO kura;

--
-- Name: snapshot_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.snapshot_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.snapshot_id_seq OWNER TO kura;

--
-- Name: tag; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag (
    id integer NOT NULL,
    category_id integer NOT NULL,
    creation_time timestamp without time zone NOT NULL,
    last_edit_time timestamp without time zone,
    description text,
    version integer NOT NULL,
    post_count integer DEFAULT 0 NOT NULL
);


ALTER TABLE public.tag OWNER TO kura;

--
-- Name: tag_category_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_category_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_category_id_seq OWNER TO kura;

--
-- Name: tag_category_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_category_id_seq OWNED BY public.tag_category.id;


--
-- Name: tag_description_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_description_event (
    id bigint NOT NULL,
    tag_id integer NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    kind text NOT NULL,
    description text,
    source_url text,
    source_revision text,
    source_sha256 text,
    writer text NOT NULL,
    verification text,
    checks jsonb,
    actor_user_id integer,
    CONSTRAINT tag_description_event_check CHECK (((kind = 'written'::text) = ((description IS NOT NULL) AND (verification IS NOT NULL)))),
    CONSTRAINT tag_description_event_kind_check CHECK ((kind = ANY (ARRAY['written'::text, 'reported_wrong'::text, 'audited'::text, 'stale'::text]))),
    CONSTRAINT tag_description_event_source_sha256_check CHECK (((source_sha256 IS NULL) OR (source_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT tag_description_event_verification_check CHECK ((verification = ANY (ARRAY['verified'::text, 'excerpt'::text, 'human'::text, 'unverified'::text]))),
    CONSTRAINT tag_description_event_writer_check CHECK ((length(writer) > 0))
);


ALTER TABLE public.tag_description_event OWNER TO kura;

--
-- Name: tag_description_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tag_description_current AS
 WITH w AS (
         SELECT DISTINCT ON (tag_description_event.tag_id) tag_description_event.id,
            tag_description_event.tag_id,
            tag_description_event.at,
            tag_description_event.kind,
            tag_description_event.description,
            tag_description_event.source_url,
            tag_description_event.source_revision,
            tag_description_event.source_sha256,
            tag_description_event.writer,
            tag_description_event.verification,
            tag_description_event.checks,
            tag_description_event.actor_user_id
           FROM public.tag_description_event
          WHERE (tag_description_event.kind = 'written'::text)
          ORDER BY tag_description_event.tag_id, tag_description_event.id DESC
        )
 SELECT tag_id,
    id AS event_id,
    description,
    verification,
    writer,
    source_url,
    source_revision,
    at AS written_at,
    (EXISTS ( SELECT 1
           FROM public.tag_description_event f
          WHERE ((f.tag_id = w.tag_id) AND (f.id > w.id) AND ((f.kind = ANY (ARRAY['reported_wrong'::text, 'stale'::text])) OR ((f.kind = 'audited'::text) AND (((f.checks ->> 'ok'::text))::boolean IS NOT TRUE)))))) AS flagged
   FROM w;


ALTER VIEW public.tag_description_current OWNER TO kura;

--
-- Name: tag_description_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_description_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_description_event_id_seq OWNER TO kura;

--
-- Name: tag_description_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_description_event_id_seq OWNED BY public.tag_description_event.id;


--
-- Name: tag_group; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_group (
    name text NOT NULL,
    description text NOT NULL,
    owner_only boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_group_description_check CHECK ((description <> ''::text)),
    CONSTRAINT tag_group_name_check CHECK ((name ~ '^[a-z][a-z0-9_]{0,63}$'::text))
);


ALTER TABLE public.tag_group OWNER TO kura;

--
-- Name: tag_group_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_group_event (
    id bigint NOT NULL,
    group_name text NOT NULL,
    tag_id integer NOT NULL,
    op text NOT NULL,
    by_name text NOT NULL,
    via text NOT NULL,
    why text NOT NULL,
    recorded_by_user_id integer,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_group_event_op_check CHECK ((op = ANY (ARRAY['add'::text, 'remove'::text])))
);


ALTER TABLE public.tag_group_event OWNER TO kura;

--
-- Name: tag_group_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_group_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_group_event_id_seq OWNER TO kura;

--
-- Name: tag_group_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_group_event_id_seq OWNED BY public.tag_group_event.id;


--
-- Name: tag_group_member; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_group_member (
    group_name text NOT NULL,
    tag_id integer NOT NULL,
    added_by text NOT NULL,
    via text NOT NULL,
    why text NOT NULL,
    recorded_by_user_id integer,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_group_member_added_by_check CHECK ((added_by <> ''::text)),
    CONSTRAINT tag_group_member_via_check CHECK ((via = ANY (ARRAY['owner_screen'::text, 'lead_transcribed'::text, 'agent'::text, 'migration'::text, 'tag_merge'::text]))),
    CONSTRAINT tag_group_member_why_check CHECK ((why <> ''::text))
);


ALTER TABLE public.tag_group_member OWNER TO kura;

--
-- Name: tag_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_id_seq OWNER TO kura;

--
-- Name: tag_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_id_seq OWNED BY public.tag.id;


--
-- Name: tag_implication; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_implication (
    parent_id integer NOT NULL,
    child_id integer NOT NULL
);


ALTER TABLE public.tag_implication OWNER TO kura;

--
-- Name: tag_link; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_link (
    id bigint NOT NULL,
    tag_id integer NOT NULL,
    platform text NOT NULL,
    url text NOT NULL,
    handle text,
    uncensored smallint,
    verified boolean DEFAULT false NOT NULL,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    pool_id integer,
    CONSTRAINT ck_tag_link_uncensored CHECK ((uncensored = ANY (ARRAY[0, 1])))
);


ALTER TABLE public.tag_link OWNER TO kura;

--
-- Name: CONSTRAINT ck_tag_link_uncensored ON tag_link; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON CONSTRAINT ck_tag_link_uncensored ON public.tag_link IS 'NULL IS DELIBERATE. uncensored is tri-state: 1 = uncensored, 0 = censored, NULL = unknown (api/routers/tags.py:_validate_uncensored accepts all three). NULL passing this CHECK is the intent, not the NULL-hole bug that IS NOT DISTINCT FROM exists to close elsewhere. Do not tighten it: every link whose status is honestly unknown would be rejected.';


--
-- Name: tag_link_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_link_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_link_id_seq OWNER TO kura;

--
-- Name: tag_link_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_link_id_seq OWNED BY public.tag_link.id;


--
-- Name: tag_localization; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_localization (
    tag_id integer NOT NULL,
    locale character varying(35) NOT NULL,
    name character varying(128) NOT NULL,
    CONSTRAINT tag_localization_locale CHECK (((locale)::text ~ '^[a-z]{2,8}(-[a-z0-9]{1,8})*$'::text)),
    CONSTRAINT tag_localization_name CHECK ((((name)::text = btrim((name)::text)) AND (length((name)::text) > 0) AND ((name)::text !~ '[[:cntrl:]]'::text)))
);


ALTER TABLE public.tag_localization OWNER TO kura;

--
-- Name: tag_merge_identity; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_merge_identity (
    source_id integer NOT NULL,
    target_id integer NOT NULL,
    source_name text NOT NULL,
    target_name text NOT NULL,
    actor_user_id integer NOT NULL,
    recorded_at timestamp with time zone DEFAULT transaction_timestamp() NOT NULL,
    CONSTRAINT tag_merge_identity_actor_user_id_check CHECK ((actor_user_id > 0)),
    CONSTRAINT tag_merge_identity_check CHECK (((target_id > 0) AND (target_id <> source_id))),
    CONSTRAINT tag_merge_identity_source_id_check CHECK ((source_id > 0)),
    CONSTRAINT tag_merge_identity_source_name_check CHECK ((length(source_name) > 0)),
    CONSTRAINT tag_merge_identity_target_name_check CHECK ((length(target_name) > 0))
);


ALTER TABLE public.tag_merge_identity OWNER TO kura;

--
-- Name: tag_name_tag_name_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_name_tag_name_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_name_tag_name_id_seq OWNER TO kura;

--
-- Name: tag_name_tag_name_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_name_tag_name_id_seq OWNED BY public.tag_name.tag_name_id;


--
-- Name: tag_pin_count; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_pin_count (
    tag_id integer NOT NULL,
    present integer DEFAULT 0 NOT NULL,
    absent integer DEFAULT 0 NOT NULL,
    machine_present integer DEFAULT 0 NOT NULL,
    machine_absent integer DEFAULT 0 NOT NULL
);


ALTER TABLE public.tag_pin_count OWNER TO kura;

--
-- Name: tag_pin_inventory; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_pin_inventory (
    id bigint NOT NULL,
    post_id integer NOT NULL,
    tag text NOT NULL,
    source text NOT NULL,
    evidence text,
    snapshot_at timestamp with time zone DEFAULT now() NOT NULL,
    coverage_verified boolean DEFAULT false NOT NULL,
    CONSTRAINT ck_tag_pin_inventory_source CHECK ((source = ANY (ARRAY['judged_labels'::text, 'db_update_meta'::text, 'reconcile_flag'::text])))
);


ALTER TABLE public.tag_pin_inventory OWNER TO kura;

--
-- Name: TABLE tag_pin_inventory; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tag_pin_inventory IS 'Legacy (pre-0057) provenance bootstrap: reconciles historical (post,tag) pairs found in an implemented source into human-confirmed (coverage_verified=true). A pair NOT present in this table has not been reconciled by any implemented source -- absence is not evidence either way, and must never be read as human-confirmed. coverage_verified=false is reserved for a future source that positively flags a pair as checked-but-unconfirmed (e.g. Step D''s unimplemented source (c), reconcile_flag) -- as of migration 0067, no implemented source produces that value; only source (a) (judged_labels) is implemented and it only ever writes coverage_verified=true. post_tag_pin (0057) is the separate FORWARD-LOOKING enforcement table for pins created after 2026-07-15 -- this table does not feed into it automatically; a promotion step (not yet built) would consume verified rows here into post_tag_pin explicitly.';


--
-- Name: tag_pin_inventory_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_pin_inventory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_pin_inventory_id_seq OWNER TO kura;

--
-- Name: tag_pin_inventory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_pin_inventory_id_seq OWNED BY public.tag_pin_inventory.id;


--
-- Name: tag_policy; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_policy (
    tag_id integer NOT NULL,
    hide_from_listing boolean DEFAULT false NOT NULL,
    note text NOT NULL,
    exclude_from_learning boolean DEFAULT false NOT NULL
);


ALTER TABLE public.tag_policy OWNER TO kura;

--
-- Name: tag_policy_current; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_policy_current (
    tag_id integer NOT NULL,
    hold_reason text NOT NULL,
    hold_since timestamp with time zone NOT NULL,
    event_id bigint NOT NULL,
    CONSTRAINT tag_policy_current_hold_reason_check CHECK ((hold_reason = ANY (ARRAY['quarantine'::text, 'quality_hold'::text])))
);


ALTER TABLE public.tag_policy_current OWNER TO kura;

--
-- Name: tag_policy_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_policy_event (
    id bigint NOT NULL,
    tag_id integer NOT NULL,
    kind text NOT NULL,
    value jsonb DEFAULT '{}'::jsonb NOT NULL,
    decided_by text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_policy_event_check CHECK (((kind <> 'machine_hold'::text) OR ((value ->> 'reason'::text) = ANY (ARRAY['quarantine'::text, 'quality_hold'::text])))),
    CONSTRAINT tag_policy_event_check1 CHECK (((kind <> ALL (ARRAY['implies'::text, 'implies_removed'::text])) OR ((value ->> 'child_tag_id'::text) ~ '^[0-9]+$'::text))),
    CONSTRAINT tag_policy_event_kind_check CHECK ((kind = ANY (ARRAY['machine_hold'::text, 'machine_hold_release'::text, 'implies'::text, 'implies_removed'::text])))
);


ALTER TABLE public.tag_policy_event OWNER TO kura;

--
-- Name: tag_policy_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_policy_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_policy_event_id_seq OWNER TO kura;

--
-- Name: tag_policy_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_policy_event_id_seq OWNED BY public.tag_policy_event.id;


--
-- Name: tag_policy_name_rule; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_policy_name_rule (
    name text NOT NULL,
    exclude_from_learning boolean DEFAULT false NOT NULL,
    note text NOT NULL
);


ALTER TABLE public.tag_policy_name_rule OWNER TO kura;

--
-- Name: tag_quarantine; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_quarantine (
    id bigint NOT NULL,
    tag text NOT NULL,
    reason text NOT NULL,
    since timestamp with time zone DEFAULT now() NOT NULL,
    evidence_pools integer[] DEFAULT '{}'::integer[] NOT NULL,
    active boolean DEFAULT true NOT NULL,
    tag_id integer NOT NULL
);


ALTER TABLE public.tag_quarantine OWNER TO kura;

--
-- Name: TABLE tag_quarantine; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tag_quarantine IS 'Tag suppression set as DATA (rev2 decision), replacing three duplicated QUARANTINE_TAGS code constants (primary tagger/infer.py, desk kura-tagger-worker/tagger/infer.py, nodec kura_autotag_worker.py). NO WORKER READS THIS TABLE YET as of migration 0068 -- the three code constants remain the live suppression source. A future revision (plan kura-tagger-audit-and-remediation rev5, not yet drafted) will make workers fetch from here and retire the code constants; that is a live-behavior change to three production taggers and deliberately was not bundled with this additive schema migration. active=false is reserved for un-quarantining a tag once its model head is fixed, without losing the historical reason/evidence_pools row.';


--
-- Name: tag_quarantine_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tag_quarantine_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tag_quarantine_id_seq OWNER TO kura;

--
-- Name: tag_quarantine_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tag_quarantine_id_seq OWNED BY public.tag_quarantine.id;


--
-- Name: tag_relation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_relation (
    a_tag_id integer NOT NULL,
    b_tag_id integer NOT NULL,
    kind text NOT NULL,
    note text,
    creation_time timestamp without time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_relation_check CHECK ((a_tag_id < b_tag_id)),
    CONSTRAINT tag_relation_kind_check CHECK ((kind = ANY (ARRAY['related'::text, 'exclusive'::text])))
);


ALTER TABLE public.tag_relation OWNER TO kura;

--
-- Name: tag_representative; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_representative (
    tag_id integer NOT NULL,
    post_ids integer[] NOT NULL,
    colored boolean NOT NULL,
    refreshed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_representative_post_ids_check CHECK (((cardinality(post_ids) >= 1) AND (cardinality(post_ids) <= 4)))
);


ALTER TABLE public.tag_representative OWNER TO kura;

--
-- Name: tag_representative_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_representative_pass (
    id smallint NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    CONSTRAINT tag_representative_pass_id_check CHECK ((id = 1))
);


ALTER TABLE public.tag_representative_pass OWNER TO kura;

--
-- Name: tag_docs_source; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tag_docs_source (
    tag_id integer NOT NULL,
    page_name text NOT NULL,
    source_url text NOT NULL,
    body text NOT NULL,
    docs_version text,
    docs_updated_at timestamp with time zone,
    body_sha256 text NOT NULL,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tag_docs_source_body_sha256_check CHECK ((body_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tag_docs_source OWNER TO kura;

--
-- Name: tagger_allowed_executor; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_allowed_executor (
    db_role text NOT NULL,
    scope text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    added_by text
);


ALTER TABLE public.tagger_allowed_executor OWNER TO kura;

--
-- Name: TABLE tagger_allowed_executor; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_allowed_executor IS 'db_role must equal session_user (the real login role -- immune to
        SECURITY DEFINER''s identity collapse, where current_user inside such
        a function is always the function OWNER, never the caller; round4
        BLOCKING finding). scope is either a fixed name (backlog-sweep,
        reconciler-control, worker-heartbeat, release-build,
        release-publish) or lifecycle:<tag> (per-tag, seeded by
        tagger/transitions.py::ensure_tag_executor_allowed on first use by
        an already-allowed general role -- this does NOT let an arbitrary
        caller mint new scopes, since inserting the allowlist row itself
        goes through the same kura_reconciler-owned governed path in a
        later migration once release-build/publish functions exist).';


--
-- Name: tagger_artifact; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_artifact (
    content_sha256 text NOT NULL,
    byte_size bigint NOT NULL,
    kind text,
    kind_checked_at timestamp with time zone,
    CONSTRAINT tagger_artifact_byte_size_check CHECK ((byte_size >= 0)),
    CONSTRAINT tagger_artifact_content_sha256_check CHECK ((content_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_artifact_kind_check CHECK (((kind IS NULL) OR (kind = ANY (ARRAY['content_head_bundle'::text, 'probe_safetensors'::text, 'measurement_json'::text, 'release_model'::text, 'opaque'::text])))),
    CONSTRAINT tagger_artifact_kind_needs_bytes CHECK (((kind IS NULL) OR (byte_size > 0))),
    CONSTRAINT tagger_artifact_kind_stamped CHECK (((kind IS NULL) = (kind_checked_at IS NULL)))
);


ALTER TABLE public.tagger_artifact OWNER TO kura;

--
-- Name: tagger_auto_exclude_pool; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_auto_exclude_pool (
    pool_id integer NOT NULL,
    excluded boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text,
    reason text,
    reason_text text,
    decided_by text,
    CONSTRAINT tagger_auto_exclude_pool_other_text CHECK (((reason IS DISTINCT FROM 'other'::text) OR (reason_text IS NOT NULL))),
    CONSTRAINT tagger_auto_exclude_pool_reason_check CHECK (((reason IS NULL) OR (reason = ANY (ARRAY['not_useful'::text, 'quality'::text, 'ai_generated'::text, 'other'::text])))),
    CONSTRAINT tagger_auto_exclude_pool_reason_needed CHECK (((NOT excluded) OR (reason IS NOT NULL)))
);


ALTER TABLE public.tagger_auto_exclude_pool OWNER TO kura;

--
-- Name: tagger_auto_exclude_pool_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_auto_exclude_pool_event (
    id bigint NOT NULL,
    pool_id integer NOT NULL,
    excluded boolean NOT NULL,
    reason text,
    reason_text text,
    decided_by text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    note text,
    CONSTRAINT tagger_auto_exclude_pool_event_reason_check CHECK (((reason IS NULL) OR (reason = ANY (ARRAY['not_useful'::text, 'quality'::text, 'ai_generated'::text, 'other'::text]))))
);


ALTER TABLE public.tagger_auto_exclude_pool_event OWNER TO kura;

--
-- Name: tagger_auto_exclude_pool_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_auto_exclude_pool_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_auto_exclude_pool_event_id_seq OWNER TO kura;

--
-- Name: tagger_auto_exclude_pool_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_auto_exclude_pool_event_id_seq OWNED BY public.tagger_auto_exclude_pool_event.id;


--
-- Name: tagger_candidate_disposition; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_candidate_disposition (
    seq bigint NOT NULL,
    tag text NOT NULL,
    tag_id integer NOT NULL,
    disposition text NOT NULL,
    reason_class text NOT NULL,
    reason text NOT NULL,
    decided_by text NOT NULL,
    actor_type text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    valid_until timestamp with time zone,
    release_condition jsonb,
    cond_version integer,
    supersedes_seq bigint,
    CONSTRAINT ck_tcd_cond_versioned CHECK (((release_condition IS NULL) = (cond_version IS NULL))),
    CONSTRAINT ck_tcd_defer_needs_expiry CHECK (((disposition <> 'defer'::text) OR (valid_until IS NOT NULL) OR (release_condition IS NOT NULL))),
    CONSTRAINT tagger_candidate_disposition_actor_type_check CHECK ((actor_type = ANY (ARRAY['human'::text, 'policy'::text, 'automation'::text]))),
    CONSTRAINT tagger_candidate_disposition_decided_by_check CHECK ((length(btrim(decided_by)) > 0)),
    CONSTRAINT tagger_candidate_disposition_disposition_check CHECK ((disposition = ANY (ARRAY['proceed'::text, 'defer'::text, 'dismiss'::text, 'block'::text, 'supersede'::text]))),
    CONSTRAINT tagger_candidate_disposition_reason_check CHECK ((length(btrim(reason)) > 0)),
    CONSTRAINT tagger_candidate_disposition_reason_class_check CHECK ((length(btrim(reason_class)) > 0))
);


ALTER TABLE public.tagger_candidate_disposition OWNER TO kura;

--
-- Name: TABLE tagger_candidate_disposition; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_candidate_disposition IS 'issue #55 P1 disposition ledger (append-only; current = per-tag latest seq). defer=not-now (expiry required), dismiss=needs a new decision row to overturn, block=machine-diagnosed structural obstacle, supersede=void the prior row. Writes only via tagger_governed_record/expire_candidate_disposition.';


--
-- Name: tagger_candidate_disposition_current; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_candidate_disposition_current AS
 SELECT DISTINCT ON (tag_id) seq,
    tag,
    tag_id,
    disposition,
    reason_class,
    reason,
    decided_by,
    actor_type,
    decided_at,
    valid_until,
    release_condition,
    cond_version,
    supersedes_seq
   FROM public.tagger_candidate_disposition
  ORDER BY tag_id, seq DESC;


ALTER VIEW public.tagger_candidate_disposition_current OWNER TO kura;

--
-- Name: tagger_candidate_disposition_seq_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_candidate_disposition_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_candidate_disposition_seq_seq OWNER TO kura;

--
-- Name: tagger_candidate_disposition_seq_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_candidate_disposition_seq_seq OWNED BY public.tagger_candidate_disposition.seq;


--
-- Name: tagger_candidate_evaluation; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_candidate_evaluation (
    receipt_sha256 text NOT NULL,
    registration_id bigint NOT NULL,
    queue_sha256 text NOT NULL,
    answers_sha256 text NOT NULL,
    document bytea NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT tagger_candidate_evaluation_answers_sha256_check CHECK ((answers_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_candidate_evaluation_check CHECK ((receipt_sha256 = encode(sha256(document), 'hex'::text))),
    CONSTRAINT tagger_candidate_evaluation_document_check CHECK (((octet_length(document) >= 1) AND (octet_length(document) <= 1048576))),
    CONSTRAINT tagger_candidate_evaluation_receipt_sha256_check CHECK ((receipt_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_candidate_evaluation OWNER TO kura_reconciler;

--
-- Name: tagger_candidate_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_candidate_event (
    seq bigint NOT NULL,
    tag text NOT NULL,
    tag_id integer NOT NULL,
    kind text NOT NULL,
    hold_reason_class text,
    detail text NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    candidate_id bigint,
    to_status text,
    CONSTRAINT ck_tce_held_has_class CHECK (((kind = 'held'::text) <= (hold_reason_class IS NOT NULL))),
    CONSTRAINT tagger_candidate_event_detail_check CHECK ((length(btrim(detail)) > 0)),
    CONSTRAINT tagger_candidate_event_kind_check CHECK ((kind = ANY (ARRAY['held'::text, 'released'::text, 'dismissed'::text, 'reopened_headless'::text, 'reopened_overdetection'::text, 'added'::text, 'promoted'::text, 'reopened'::text, 'baseline'::text]))),
    CONSTRAINT tagger_candidate_event_to_status_check CHECK (((to_status IS NULL) OR (to_status = ANY (ARRAY['candidate'::text, 'promoted'::text, 'dismissed'::text, 'held'::text]))))
);


ALTER TABLE public.tagger_candidate_event OWNER TO kura;

--
-- Name: TABLE tagger_candidate_event; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_candidate_event IS 'candidate 行の status 遷移の append-only 台帳 (issue #55 の T)。0155 以前の遷移履歴は head_candidate.reason 内の [released:…] 等の凍結 legacy テキストにのみ残る (時刻情報が無く event 化しない)';


--
-- Name: tagger_candidate_event_seq_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_candidate_event_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_candidate_event_seq_seq OWNER TO kura;

--
-- Name: tagger_candidate_event_seq_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_candidate_event_seq_seq OWNED BY public.tagger_candidate_event.seq;


--
-- Name: tagger_candidate_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_candidate_state (
    tag text NOT NULL,
    tag_id integer,
    disposition text NOT NULL,
    reason text,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    decided_at timestamp with time zone NOT NULL,
    last_checked_at timestamp with time zone NOT NULL
);


ALTER TABLE public.tagger_candidate_state OWNER TO kura;

--
-- Name: tagger_candidate_state_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_candidate_state_event (
    id bigint NOT NULL,
    tag text NOT NULL,
    disposition text NOT NULL,
    reason text,
    detail jsonb NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.tagger_candidate_state_event OWNER TO kura;

--
-- Name: tagger_candidate_state_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_candidate_state_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_candidate_state_event_id_seq OWNER TO kura;

--
-- Name: tagger_candidate_state_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_candidate_state_event_id_seq OWNED BY public.tagger_candidate_state_event.id;


--
-- Name: tagger_candidate_state_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_candidate_state_pass (
    id boolean DEFAULT true NOT NULL,
    checked_at timestamp with time zone NOT NULL,
    min_gt_positive integer NOT NULL,
    min_gt_negative integer NOT NULL,
    min_gt_labels integer NOT NULL,
    CONSTRAINT tagger_candidate_state_pass_id_check CHECK (id)
);


ALTER TABLE public.tagger_candidate_state_pass OWNER TO kura;

--
-- Name: tagger_config; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_config (
    key text NOT NULL,
    value numeric NOT NULL,
    description text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text
);


ALTER TABLE public.tagger_config OWNER TO kura;

--
-- Name: tagger_content_head_execution; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_content_head_execution (
    receipt_sha256 text NOT NULL,
    worker_id text NOT NULL,
    tag text NOT NULL,
    artifact_sha256 text NOT NULL,
    threshold double precision NOT NULL,
    apply_mode text NOT NULL,
    policy_epoch timestamp with time zone NOT NULL,
    post_id integer NOT NULL,
    completed_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT tagger_content_head_execution_apply_mode_check CHECK ((apply_mode = ANY (ARRAY['replace'::text, 'add_only'::text]))),
    CONSTRAINT tagger_content_head_execution_artifact_sha256_check CHECK ((artifact_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_content_head_execution_post_id_check CHECK ((post_id > 0)),
    CONSTRAINT tagger_content_head_execution_receipt_sha256_check CHECK ((receipt_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_content_head_execution_tag_check CHECK (((length(tag) >= 1) AND (length(tag) <= 256))),
    CONSTRAINT tagger_content_head_execution_threshold_check CHECK (((threshold >= (0)::double precision) AND (threshold <= (1)::double precision))),
    CONSTRAINT tagger_content_head_execution_worker_id_check CHECK (((length(worker_id) >= 1) AND (length(worker_id) <= 256)))
);


ALTER TABLE public.tagger_content_head_execution OWNER TO kura_reconciler;

--
-- Name: TABLE tagger_content_head_execution; Type: COMMENT; Schema: public; Owner: kura_reconciler
--

COMMENT ON TABLE public.tagger_content_head_execution IS 'First successful worker-reported inference per execution receipt, head identity and publication epoch.';


--
-- Name: tagger_head_policy; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_head_policy (
    tag text NOT NULL,
    patch_version integer NOT NULL,
    content_sha256 text NOT NULL,
    operating_point text NOT NULL,
    threshold double precision NOT NULL,
    measured_recall double precision NOT NULL,
    measured_fpr double precision NOT NULL,
    apply_mode text NOT NULL,
    gate_tags text[] DEFAULT '{}'::text[] NOT NULL,
    registration_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    tag_id integer NOT NULL,
    CONSTRAINT tagger_head_policy_apply_mode_check CHECK ((apply_mode = ANY (ARRAY['add_only'::text, 'replace'::text]))),
    CONSTRAINT tagger_head_policy_measured_fpr_check CHECK (((measured_fpr >= (0.0)::double precision) AND (measured_fpr <= (1.0)::double precision))),
    CONSTRAINT tagger_head_policy_measured_recall_check CHECK (((measured_recall >= (0.0)::double precision) AND (measured_recall <= (1.0)::double precision))),
    CONSTRAINT tagger_head_policy_threshold_check CHECK (((threshold > (0.0)::double precision) AND (threshold <= (1.0)::double precision)))
);


ALTER TABLE public.tagger_head_policy OWNER TO kura;

--
-- Name: tagger_patch; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_patch (
    id integer NOT NULL,
    tag text NOT NULL,
    version integer NOT NULL,
    status text NOT NULL,
    patch_sha256 text NOT NULL,
    why text,
    why_rejected text,
    metrics jsonb,
    base_repo text,
    base_revision text,
    logit_index integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text,
    gt jsonb,
    head_type text DEFAULT 'wd14_logit_patch'::text NOT NULL,
    first_release_id integer,
    model_data bytea,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tag_id integer NOT NULL,
    CONSTRAINT ck_tagger_patch_head_type CHECK ((head_type = ANY (ARRAY['wd14_logit_patch'::text, 'content_head'::text, 'anatomy_multihead'::text]))),
    CONSTRAINT ck_tagger_patch_status CHECK ((status = ANY (ARRAY['approved'::text, 'rejected'::text, 'superseded'::text])))
);


ALTER TABLE public.tagger_patch OWNER TO kura;

--
-- Name: TABLE tagger_patch; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_patch IS 'Mirrors tagger/patches/<tag>/v<N>.json (git repo is SoT for why/why_rejected prose); one row per patch, approved+rejected both kept (INV-Q).';


--
-- Name: COLUMN tagger_patch.gt; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_patch.gt IS 'ground truth {pools,n_train,n_val}. metrics へ畳んでいた band-aid を 0070 で専用列へ昇格。';


--
-- Name: COLUMN tagger_patch.head_type; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_patch.head_type IS 'wd14_logit_patch | content_head (chastity_cage/belt 等 WD14語彙外) | anatomy_multihead (skin-state)。';


--
-- Name: COLUMN tagger_patch.first_release_id; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_patch.first_release_id IS 'The tagger_release this patch was first baked into (wd14_logit_patch
        heads only; content_head patches are distributed out-of-band and stay
        NULL here by design, see head-artifact distribution, Step 19).';


--
-- Name: COLUMN tagger_patch.model_data; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_patch.model_data IS 'Content-head checkpoint bytes (head_type=content_head rows only --
        wd14_logit_patch rows have no standalone model file and stay NULL
        here). Populated opportunistically by sync_patch_registry.py when
        the local checkpoint exists on primary. No fetch client consumes this
        yet (Step 19 follow-up) -- storage only, for now.';


--
-- Name: COLUMN tagger_patch.updated_at; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_patch.updated_at IS 'Refreshed on every governed upsert (tagger_governed_upsert_patch),
        unlike created_at which is set once at first INSERT and never
        touched again. This is the real "last touched" signal for the
        dashboard; created_at answers a different question ("when did
        this tag/version first exist").';


--
-- Name: tagger_current_head_policy; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_current_head_policy AS
 SELECT DISTINCT ON (p.tag_id) p.tag_id,
    p.tag,
    p.patch_version,
    p.content_sha256,
    p.operating_point,
    p.threshold,
    p.measured_recall,
    p.measured_fpr,
    p.apply_mode,
    p.gate_tags,
    p.registration_id,
    p.created_at,
    a.kind AS artifact_kind
   FROM ((public.tagger_head_policy p
     JOIN public.tagger_patch t ON (((t.tag_id = p.tag_id) AND (t.version = p.patch_version))))
     LEFT JOIN public.tagger_artifact a ON ((a.content_sha256 = p.content_sha256)))
  WHERE (t.status = 'approved'::text)
  ORDER BY p.tag_id, p.patch_version DESC;


ALTER VIEW public.tagger_current_head_policy OWNER TO kura;

--
-- Name: tagger_release; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_release (
    id integer NOT NULL,
    commit_sha text NOT NULL,
    base_model_repo text NOT NULL,
    base_model_revision text NOT NULL,
    patch_set_digest text NOT NULL,
    model_sha256 text NOT NULL,
    model_data bytea NOT NULL,
    selected_tags_csv bytea NOT NULL,
    n_stock integer NOT NULL,
    n_out integer NOT NULL,
    patched jsonb NOT NULL,
    lockfile text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text,
    signed_digest text
);


ALTER TABLE public.tagger_release OWNER TO kura;

--
-- Name: TABLE tagger_release; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_release IS 'One row per built+freeze-validated wd14 merge. Immutable; identified by (commit_sha, patch_set_digest, model_sha256). model_data/selected_tags_csv are the pulled BYTEA payload.';


--
-- Name: COLUMN tagger_release.signed_digest; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_release.signed_digest IS 'sha256 of (commit_sha, patch_set_digest, model_sha256) concatenated,
        computed at publish time -- a lightweight integrity signature so a
        release row cannot be silently row-swapped without the digest
        visibly no longer matching. NULL for releases published before this
        column existed (id=2); backfilled opportunistically, never enforced
        retroactively.';


--
-- Name: tagger_release_active; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_release_active (
    id integer NOT NULL,
    release_id integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text,
    generation bigint DEFAULT 1 NOT NULL,
    required_worker_generation integer NOT NULL,
    CONSTRAINT tagger_release_active_id_check CHECK ((id = 1)),
    CONSTRAINT tagger_release_active_required_worker_generation_check CHECK ((required_worker_generation >= 1))
);


ALTER TABLE public.tagger_release_active OWNER TO kura;

--
-- Name: TABLE tagger_release_active; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_release_active IS 'Singleton (id=1) CAS pointer to the current tagger_release. Only ever updated in the same transaction as the release insert it names -- no partial release is ever active (INV-R/atomicity).';


--
-- Name: COLUMN tagger_release_active.generation; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_release_active.generation IS 'Publication epoch: increments on every active release change; sweep TOCTOU token, never worker code compatibility.';


--
-- Name: COLUMN tagger_release_active.required_worker_generation; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_release_active.required_worker_generation IS 'Minimum worker CODE generation; unchanged by ordinary model publication. Raise only with a reviewed compatibility change.';


--
-- Name: tagger_deployable_head; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_deployable_head AS
 SELECT c.tag_id,
    c.tag,
    'content_head'::text AS lane
   FROM public.tagger_current_head_policy c
  WHERE (c.artifact_kind = 'content_head_bundle'::text)
UNION
 SELECT DISTINCT t.tag_id,
    t.tag,
    'wd14_logit_patch'::text AS lane
   FROM ((public.tagger_patch t
     JOIN public.tagger_release_active ra ON (true))
     JOIN public.tagger_release r ON ((r.id = ra.release_id)))
  WHERE ((t.status = 'approved'::text) AND (t.head_type = 'wd14_logit_patch'::text) AND (r.patched ? t.tag));


ALTER VIEW public.tagger_deployable_head OWNER TO kura;

--
-- Name: tagger_evaluation_audit; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_evaluation_audit (
    event_id bigint NOT NULL,
    audit_id bigint NOT NULL
);


ALTER TABLE public.tagger_evaluation_audit OWNER TO kura;

--
-- Name: tagger_execution_receipt; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_execution_receipt (
    receipt_sha256 text NOT NULL,
    canonical_body text NOT NULL,
    body jsonb NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tagger_execution_receipt_body_check CHECK ((jsonb_typeof(body) = 'object'::text)),
    CONSTRAINT tagger_execution_receipt_canonical_body_check CHECK ((octet_length(canonical_body) <= 4096)),
    CONSTRAINT tagger_execution_receipt_check CHECK (((canonical_body)::jsonb = body)),
    CONSTRAINT tagger_execution_receipt_check1 CHECK ((receipt_sha256 = encode(sha256(convert_to(canonical_body, 'UTF8'::name)), 'hex'::text))),
    CONSTRAINT tagger_execution_receipt_receipt_sha256_check CHECK ((receipt_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_execution_receipt OWNER TO kura;

--
-- Name: TABLE tagger_execution_receipt; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_execution_receipt IS 'Canonical-only immutable worker self-report, not attestation. API validates restricted canonical JSON and context. Replicated references have no FK; NULL means unknown.';


--
-- Name: tagger_expected_worker; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_expected_worker (
    host text NOT NULL,
    description text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    added_by text,
    profile text NOT NULL,
    expected_provider text,
    opportunistic boolean DEFAULT false NOT NULL
);


ALTER TABLE public.tagger_expected_worker OWNER TO kura;

--
-- Name: TABLE tagger_expected_worker; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_expected_worker IS 'Explicit, manually-maintained registry of hosts that are supposed to run a tagger worker continuously. Joined against tagger_node_state in the dashboard to positively flag a registered-but-never-reported or registered-but-stale host, instead of silently omitting it -- this is the direct fix for the 2026-06-20..2026-07-20 incident where primary''s kura-tagger.service was fully built but never enabled and nobody noticed for a month. Membership is deliberately manual, not auto-discovered from node_state reports (auto-discovery cannot flag a host that has NEVER reported, which is exactly the failure mode this table exists to catch).';


--
-- Name: COLUMN tagger_expected_worker.profile; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_expected_worker.profile IS 'Expected worker profile for this host (e.g. full, wd14,
        training-only, canonical). Checked against
        tagger_worker_heartbeat.profile at claim time (api/routers/
        tagging.py::claim) -- a worker reporting a profile that does not
        match its own host''s expected row is refused the claim (409).
        NULL until Step 21 backfills each fleet host explicitly.';


--
-- Name: COLUMN tagger_expected_worker.expected_provider; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_expected_worker.expected_provider IS '期待する onnxruntime execution provider (例 CPUExecutionProvider / CUDAExecutionProvider / ROCMExecutionProvider)。tagger_fleet.degraded_reason は この値と実報告の不一致だけを degraded にする。NULL = 期待未設定 = provider に ついて意見を持たない (そのホストの provider 退行は検出されない — 恒久的な 状態にしないこと)。migration 0120';


--
-- Name: COLUMN tagger_expected_worker.opportunistic; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_expected_worker.opportunistic IS 'true = no uptime SLA (e.g. a laptop that comes and goes -- see CLAUDE.md node-role table). health.py excludes a merely-stale (no degraded_reason) opportunistic host from paging; a genuine degraded_reason (provider mismatch etc) still pages. migration 0126';


--
-- Name: tagger_fencing_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_fencing_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_fencing_seq OWNER TO kura;

--
-- Name: tagger_node_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_node_state (
    host text NOT NULL,
    release_id integer,
    verified boolean DEFAULT false NOT NULL,
    detail text,
    reported_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.tagger_node_state OWNER TO kura;

--
-- Name: TABLE tagger_node_state; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_node_state IS 'Per-host last-reported release + verification result. Plain SELECT reveals fleet drift (replaces the ad-hoc ssh audit that caught the 2026-07-14 incident).';


--
-- Name: tagger_worker_heartbeat; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_worker_heartbeat (
    worker_id text NOT NULL,
    host text NOT NULL,
    profile text NOT NULL,
    generation bigint NOT NULL,
    release_id integer,
    provider text NOT NULL,
    model_sha256 text,
    reported_at timestamp with time zone DEFAULT now() NOT NULL,
    execution_receipt_sha256 text
);


ALTER TABLE public.tagger_worker_heartbeat OWNER TO kura;

--
-- Name: TABLE tagger_worker_heartbeat; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_worker_heartbeat IS 'What a worker actually reports about itself (profile/generation/
        release/provider/model hash), checked at claim time against the
        active release and the expected profile for its host
        (tagger_expected_worker) -- an incompatible worker is refused the
        claim (409), not silently allowed to tag with a stale/wrong model.
        This is the direct fix for nodec/desk silently running CPU while
        reporting GPU capability was assumed: it now has to report the
        provider it actually initialized, not what its unit name claims.';


--
-- Name: tagger_fleet; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_fleet AS
 SELECT ew.host,
    ew.description AS expected_description,
    hb.worker_id,
    hb.profile AS reported_profile,
    hb.generation AS reported_generation,
    hb.release_id AS reported_release_id,
    hb.provider AS reported_provider,
    hb.model_sha256 AS reported_model_sha256,
    hb.reported_at AS heartbeat_at,
    ns.release_id AS node_state_release_id,
    ns.verified AS node_state_verified,
    ns.reported_at AS node_state_at,
    ( SELECT tagger_release_active.release_id
           FROM public.tagger_release_active
          WHERE (tagger_release_active.id = 1)) AS active_release_id,
        CASE
            WHEN (hb.worker_id IS NULL) THEN 'missing'::text
            WHEN (hb.reported_at < (now() - '01:00:00'::interval)) THEN 'stale'::text
            WHEN (hb.release_id IS DISTINCT FROM ( SELECT tagger_release_active.release_id
               FROM public.tagger_release_active
              WHERE (tagger_release_active.id = 1))) THEN 'off-release'::text
            ELSE 'active'::text
        END AS liveness,
        CASE
            WHEN (hb.worker_id IS NULL) THEN NULL::text
            WHEN (ew.expected_provider IS NULL) THEN NULL::text
            WHEN (hb.provider IS DISTINCT FROM ew.expected_provider) THEN (((('provider mismatch: expected '::text || ew.expected_provider) || ' but reporting '::text) || COALESCE(hb.provider, '(none)'::text)) || ' -- accelerator regression or an out-of-date expectation'::text)
            ELSE NULL::text
        END AS degraded_reason,
    ew.expected_provider,
    ew.opportunistic,
    ew.profile AS expected_profile
   FROM ((public.tagger_expected_worker ew
     LEFT JOIN public.tagger_worker_heartbeat hb ON (((hb.host = ew.host) AND (hb.profile = ew.profile) AND (hb.worker_id !~~ '%smoketest%'::text))))
     LEFT JOIN public.tagger_node_state ns ON ((ns.host = ew.host)));


ALTER VIEW public.tagger_fleet OWNER TO kura;

--
-- Name: VIEW tagger_fleet; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON VIEW public.tagger_fleet IS 'Read-only projection over tagger_expected_worker (role SoT, 0071/0074)
        joined against tagger_worker_heartbeat (0077, what a worker actually
        reports about itself) and tagger_node_state (0052, legacy last-beat).
        degraded_reason flags e.g. a full-profile worker reporting a CPU
        provider -- the exact silent-regression pattern this session found on
        nodec and desk 15 days after their GPU deployment plan completed with
        nobody re-checking. Heartbeats whose worker_id contains "smoketest"
        are excluded (0119): they are test fixtures, never real workers, and
        their frozen reported_at otherwise pollutes liveness=stale forever.';


--
-- Name: tagger_found_error; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_found_error (
    id bigint NOT NULL,
    found_at timestamp with time zone DEFAULT now() NOT NULL,
    run_id text NOT NULL,
    kind text NOT NULL,
    tag_id integer NOT NULL,
    context_tag_id integer,
    suspect_rows integer NOT NULL,
    evidence jsonb NOT NULL,
    found_by text NOT NULL,
    CONSTRAINT tagger_found_error_found_by_check CHECK ((length(found_by) > 0)),
    CONSTRAINT tagger_found_error_kind_check CHECK ((kind ~ '^[a-z][a-z_]*$'::text)),
    CONSTRAINT tagger_found_error_run_id_check CHECK ((length(run_id) > 0)),
    CONSTRAINT tagger_found_error_suspect_rows_check CHECK ((suspect_rows >= 0))
);


ALTER TABLE public.tagger_found_error OWNER TO kura;

--
-- Name: tagger_found_error_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_found_error_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_found_error_id_seq OWNER TO kura;

--
-- Name: tagger_found_error_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_found_error_id_seq OWNED BY public.tagger_found_error.id;


--
-- Name: tagger_gt_label; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_gt_label (
    id bigint NOT NULL,
    tag text NOT NULL,
    post_id integer NOT NULL,
    verdict text NOT NULL,
    source_pool_id integer,
    derived_from text NOT NULL,
    verified_at timestamp with time zone DEFAULT now() NOT NULL,
    tag_id integer NOT NULL,
    CONSTRAINT tagger_gt_label_derived_from_check CHECK ((derived_from = ANY (ARRAY['human_correction'::text, 'implicit_review'::text, 'pool_seed'::text, 'owner_age_answer'::text]))),
    CONSTRAINT tagger_gt_label_verdict_check CHECK ((verdict = ANY (ARRAY['positive'::text, 'negative'::text])))
);


ALTER TABLE public.tagger_gt_label OWNER TO kura;

--
-- Name: TABLE tagger_gt_label; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_gt_label IS 'Derived training labels -- NOT hand-entered. See tagger/gt_sync.py.
        human_correction rows come from post_tag_audit (actor_type=human)
        add/remove events, the strongest signal. implicit_review rows come
        from posts in a verify_status=verified pool that were never
        touched for that tag -- the human saw them and did not object, so
        the current tag state (present/absent) is taken as correct. This
        table is a read model for training data selection; post_tag_audit
        remains the canonical record of what actually happened.';


--
-- Name: tagger_gt_label_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_gt_label_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_gt_label_id_seq OWNER TO kura;

--
-- Name: tagger_gt_label_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_gt_label_id_seq OWNED BY public.tagger_gt_label.id;


--
-- Name: tagger_gt_tag_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_gt_tag_state (
    tag_id integer NOT NULL,
    positive integer DEFAULT 0 NOT NULL,
    negative integer DEFAULT 0 NOT NULL,
    human_positive integer DEFAULT 0 NOT NULL,
    human_negative integer DEFAULT 0 NOT NULL,
    label_hash bigint DEFAULT 0 NOT NULL,
    changed_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.tagger_gt_tag_state OWNER TO kura;

--
-- Name: tagger_gt_withheld; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_gt_withheld (
    tag_id integer NOT NULL,
    post_id integer NOT NULL,
    reasons text[] NOT NULL,
    CONSTRAINT tagger_gt_withheld_reasons_check CHECK ((cardinality(reasons) > 0))
);


ALTER TABLE public.tagger_gt_withheld OWNER TO kura;

--
-- Name: tagger_head_candidate; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_head_candidate (
    id bigint NOT NULL,
    tag text NOT NULL,
    source_pool_id integer,
    reason text NOT NULL,
    status text DEFAULT 'candidate'::text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    added_by text,
    promoted_patch_id integer,
    hold_reason_class text,
    hold_evidence jsonb,
    tag_id integer NOT NULL,
    CONSTRAINT tagger_head_candidate_held_mutual_check CHECK (((status = 'held'::text) = (hold_reason_class IS NOT NULL))),
    CONSTRAINT tagger_head_candidate_hold_reason_class_check CHECK (((hold_reason_class IS NULL) OR (hold_reason_class = ANY (ARRAY['prevalence_ceiling'::text, 'label_definition_conflict'::text, 'inert_serving_path'::text, 'vocab_absent_routing'::text, 'insufficient_gt'::text, 'migration_quarantine'::text])))),
    CONSTRAINT tagger_head_candidate_status_check CHECK ((status = ANY (ARRAY['candidate'::text, 'promoted'::text, 'dismissed'::text, 'held'::text])))
);


ALTER TABLE public.tagger_head_candidate OWNER TO kura;

--
-- Name: TABLE tagger_head_candidate; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_head_candidate IS 'Concepts flagged during verify-pool review as worth a dedicated tagger head (wd14_logit_patch or content_head), tracked so the idea is not lost between the review and someone actually building it. Populated automatically by PATCH /pools/{id}/verify-status when the caller includes head_candidate in the body alongside status=verified -- not a separate manual step. status promoted once a matching row lands in tagger_patch; dismissed if judged not worth it.';


--
-- Name: COLUMN tagger_head_candidate.reason; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_head_candidate.reason IS '初回検出の理由 (検出時に一度だけ書かれる)。0155 で遷移の追記を廃止 — 遷移は tagger_candidate_event が正。[dismissed:…]/[released:…]/[reopened…:…] を含む行は 0155 以前の凍結 legacy';


--
-- Name: COLUMN tagger_head_candidate.promoted_patch_id; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_head_candidate.promoted_patch_id IS 'Set once this candidate has an actual tagger_patch row (status
        promotes from candidate to promoted, 0075). NULLABLE: pre-existing
        candidates predate this link and match by tag-name string only until
        opportunistically backfilled -- never enforced retroactively.';


--
-- Name: COLUMN tagger_head_candidate.hold_reason_class; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_head_candidate.hold_reason_class IS '3-axis blocking reason (INV-E / INV-D / data); NOT NULL iff status=held';


--
-- Name: COLUMN tagger_head_candidate.hold_evidence; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_head_candidate.hold_evidence IS 'append-only {"history":[{measured_at,pi,fpr,p_deploy,...}]}; the arithmetic behind the hold';


--
-- Name: tagger_head_candidate_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_head_candidate_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_head_candidate_id_seq OWNER TO kura;

--
-- Name: tagger_head_candidate_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_head_candidate_id_seq OWNED BY public.tagger_head_candidate.id;


--
-- Name: tagger_hold_rule; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_hold_rule (
    reason_class text NOT NULL,
    released_by text NOT NULL,
    release_terms text[] NOT NULL,
    note text NOT NULL,
    CONSTRAINT tagger_hold_rule_check CHECK (((released_by = 'person'::text) = (cardinality(release_terms) = 0))),
    CONSTRAINT tagger_hold_rule_release_terms_check CHECK ((release_terms <@ ARRAY['label_set_changed'::text, 'gt_grew'::text, 'regrouped'::text])),
    CONSTRAINT tagger_hold_rule_released_by_check CHECK ((released_by = ANY (ARRAY['gt_growth'::text, 'person'::text])))
);


ALTER TABLE public.tagger_hold_rule OWNER TO kura;

--
-- Name: tagger_human_review_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_human_review_event (
    id bigint NOT NULL,
    actor_id integer NOT NULL,
    actor_name text NOT NULL,
    request_id uuid NOT NULL,
    request_sha256 text NOT NULL,
    queue_sha256 text NOT NULL,
    post_id integer NOT NULL,
    decision text NOT NULL,
    source_context jsonb NOT NULL,
    previous_event_id bigint,
    audit_id bigint,
    received_at timestamp with time zone DEFAULT transaction_timestamp() NOT NULL,
    CONSTRAINT tagger_human_review_event_actor_id_check CHECK ((actor_id > 0)),
    CONSTRAINT tagger_human_review_event_actor_name_check CHECK (((length(actor_name) >= 1) AND (length(actor_name) <= 500))),
    CONSTRAINT tagger_human_review_event_decision_check CHECK ((decision = ANY (ARRAY['present'::text, 'absent'::text, 'uncertain'::text]))),
    CONSTRAINT tagger_human_review_event_post_id_check CHECK ((post_id > 0)),
    CONSTRAINT tagger_human_review_event_queue_sha256_check CHECK ((queue_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_human_review_event_request_sha256_check CHECK ((request_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_human_review_event_source_context_check CHECK (((jsonb_typeof(source_context) = 'object'::text) AND (octet_length((source_context)::text) <= 262144)))
);


ALTER TABLE public.tagger_human_review_event OWNER TO kura;

--
-- Name: TABLE tagger_human_review_event; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_human_review_event IS 'Canonical-only authenticated explicit user responses. Uncertain leaves archive/pin/GT unchanged. Review completion is not quality or independent data. Historical source context immutable. API derives actor; not cryptographic human attestation.';


--
-- Name: tagger_human_review_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

ALTER TABLE public.tagger_human_review_event ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.tagger_human_review_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tagger_learning_execution_event; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_learning_execution_event (
    event_id bigint NOT NULL,
    revision bigint NOT NULL,
    state text NOT NULL,
    reason text NOT NULL,
    failure_count integer NOT NULL,
    retry_after timestamp with time zone,
    payload_sha256 text,
    fencing_token bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    detail jsonb
);


ALTER TABLE public.tagger_learning_execution_event OWNER TO kura_reconciler;

--
-- Name: tagger_learning_forgiveness; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_learning_forgiveness (
    event_id bigint NOT NULL,
    revision bigint NOT NULL,
    forgiven integer NOT NULL,
    why text NOT NULL,
    at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT tagger_learning_forgiveness_forgiven_check CHECK ((forgiven >= 0)),
    CONSTRAINT tagger_learning_forgiveness_why_check CHECK ((length(why) >= 8))
);


ALTER TABLE public.tagger_learning_forgiveness OWNER TO kura_reconciler;

--
-- Name: tagger_lifecycle_event; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_lifecycle_event (
    id bigint NOT NULL,
    tag text NOT NULL,
    from_stage text,
    to_stage text NOT NULL,
    reason text NOT NULL,
    actor_db_role text NOT NULL,
    fencing_token bigint,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    tag_id integer NOT NULL
);


ALTER TABLE public.tagger_lifecycle_event OWNER TO kura;

--
-- Name: TABLE tagger_lifecycle_event; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_lifecycle_event IS 'Append-only, canonical: the CURRENT stage of a tag/head concept is
        "to_stage of the latest row for this tag", nothing else. tagger_lifecycle
        (0078) is a read-only VIEW derived from this table -- it is a
        projection, never a second source of truth. Insert-only: no UPDATE/
        DELETE grant exists on this table for any role except during
        migration; production writes go through 0079''s governed functions.';


--
-- Name: tagger_stage; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_stage (
    stage text NOT NULL,
    rank integer NOT NULL
);


ALTER TABLE public.tagger_stage OWNER TO kura;

--
-- Name: tagger_lifecycle; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_lifecycle AS
 WITH latest_event AS (
         SELECT DISTINCT ON (tagger_lifecycle_event.tag_id) tagger_lifecycle_event.tag_id,
            tagger_lifecycle_event.tag,
            tagger_lifecycle_event.to_stage,
            tagger_lifecycle_event.actor_db_role,
            tagger_lifecycle_event.occurred_at,
            tagger_lifecycle_event.reason
           FROM public.tagger_lifecycle_event
          ORDER BY tagger_lifecycle_event.tag_id, tagger_lifecycle_event.occurred_at DESC, tagger_lifecycle_event.id DESC
        ), latest_candidate AS (
         SELECT DISTINCT ON (tagger_head_candidate.tag_id) tagger_head_candidate.tag_id,
            tagger_head_candidate.id AS candidate_id,
            tagger_head_candidate.status AS candidate_status,
            tagger_head_candidate.promoted_patch_id
           FROM public.tagger_head_candidate
          ORDER BY tagger_head_candidate.tag_id, tagger_head_candidate.added_at DESC, tagger_head_candidate.id DESC
        ), latest_patch AS (
         SELECT DISTINCT ON (tagger_patch.tag_id) tagger_patch.tag_id,
            tagger_patch.id AS patch_id,
            tagger_patch.version AS patch_version,
            tagger_patch.status AS patch_status,
            tagger_patch.head_type,
            tagger_patch.first_release_id,
            tagger_patch.created_at AS patch_created_at
           FROM public.tagger_patch
          ORDER BY tagger_patch.tag_id, tagger_patch.version DESC
        )
 SELECT public.tagger_tag_name_of(COALESCE(le.tag_id, lc.tag_id, lp.tag_id)) AS tag,
    le.to_stage AS lifecycle_stage,
    le.occurred_at AS lifecycle_updated_at,
    lc.candidate_id,
    lc.candidate_status,
    lp.patch_id,
    lp.patch_version,
    lp.patch_status,
    lp.head_type,
    lp.first_release_id,
    ((lp.first_release_id IS NOT NULL) AND (lp.first_release_id = ( SELECT tagger_release_active.release_id
           FROM public.tagger_release_active
          WHERE (tagger_release_active.id = 1)))) AS on_active_release,
        CASE
            WHEN ((lp.patch_status = 'approved'::text) AND (le.to_stage IS NULL)) THEN 'patch approved but no lifecycle_event recorded -- possible bypass of governed path'::text
            WHEN ((lp.patch_status = 'approved'::text) AND (NOT (EXISTS ( SELECT 1
               FROM public.tagger_lifecycle_event e
              WHERE ((e.tag_id = lp.tag_id) AND (e.to_stage = 'approved'::text)))))) THEN 'patch approved but no lifecycle_event ever reached approved -- possible bypass of governed path'::text
            WHEN ((lp.patch_status = 'approved'::text) AND (( SELECT tagger_stage.rank
               FROM public.tagger_stage
              WHERE (tagger_stage.stage = le.to_stage)) < ( SELECT tagger_stage.rank
               FROM public.tagger_stage
              WHERE (tagger_stage.stage = 'approved'::text))) AND (le.occurred_at < lp.patch_created_at)) THEN 'patch approved but latest lifecycle_event predates the approved patch -- stale ledger or bypass'::text
            WHEN ((lc.candidate_status = 'promoted'::text) AND (lc.promoted_patch_id IS NULL)) THEN 'candidate marked promoted but no promoted_patch_id link -- inconsistent'::text
            ELSE NULL::text
        END AS consistency,
    COALESCE(le.tag_id, lc.tag_id, lp.tag_id) AS tag_id
   FROM ((latest_event le
     FULL JOIN latest_candidate lc ON ((lc.tag_id = le.tag_id)))
     FULL JOIN latest_patch lp ON ((lp.tag_id = COALESCE(le.tag_id, lc.tag_id))))
  WHERE (public.tagger_tag_name_of(COALESCE(le.tag_id, lc.tag_id, lp.tag_id)) IS NOT NULL);


ALTER VIEW public.tagger_lifecycle OWNER TO kura;

--
-- Name: VIEW tagger_lifecycle; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON VIEW public.tagger_lifecycle IS 'Read-only projection, NOT canonical (canonical = tagger_lifecycle_event
        + tagger_head_candidate + tagger_patch). consistency IS NULL means no
        known contradiction; a non-NULL value surfaces a state that should be
        impossible under the governed-function-only write path (0079) and
        needs human/reconciler attention, never silently resolved by this
        view picking a side. Since 0119, an approved tag whose LATEST event is
        candidate/training is NOT a violation when an approved event exists
        and the latest event postdates the approved patch: that is the normal
        living cycle of regression re-candidacy (user directive 2026-07-20,
        health.py check_regressions). Violations are limited to a truly
        unrecorded approval (no approved event / no event at all) or a ledger
        frozen before the approved patch existed.';


--
-- Name: tagger_lifecycle_event_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_lifecycle_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_lifecycle_event_id_seq OWNER TO kura;

--
-- Name: tagger_lifecycle_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_lifecycle_event_id_seq OWNED BY public.tagger_lifecycle_event.id;


--
-- Name: tagger_lifecycle_lock; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_lifecycle_lock (
    scope text NOT NULL,
    holder_agent_id text NOT NULL,
    acquired_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    fencing_token bigint NOT NULL
);


ALTER TABLE public.tagger_lifecycle_lock OWNER TO kura;

--
-- Name: TABLE tagger_lifecycle_lock; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_lifecycle_lock IS 'Scope-exclusive lease (scope examples: backlog-sweep, release-build,
        release-publish, patch-registration:<tag>). fencing_token is issued
        ONLY via nextval(tagger_fencing_seq) by the acquire path -- a caller
        never generates, specifies, or replays one; it can only present the
        exact token it was handed. A mutating governed function (0079) locks
        this row FOR UPDATE and requires scope+holder_agent_id+fencing_token
        to match EXACTLY (not "not older than") and expires_at > now() before
        proceeding. A crashed holder is reclaimed once expires_at passes --
        the next acquirer gets a strictly higher token from the sequence.
        This is the direct structural fix for the 2026-07-20 incident where
        primary-cc-primary and primary-cc-2 independently mutated the same backlog
        scope with no shared lease at all.';


--
-- Name: tagger_measurement_anchor; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_measurement_anchor (
    measurement_sha256 text NOT NULL,
    canonical_body text NOT NULL,
    body jsonb NOT NULL,
    submitted_by integer NOT NULL,
    received_at timestamp with time zone DEFAULT transaction_timestamp() NOT NULL,
    CONSTRAINT tagger_measurement_anchor_body_check CHECK ((jsonb_typeof(body) = 'object'::text)),
    CONSTRAINT tagger_measurement_anchor_body_check1 CHECK (((((body ->> 'schema'::text) = 'original-measurement/1'::text) AND ((body ->> 'provenance'::text) = 'caller_assertion'::text) AND ((body ->> 'measurement_scope'::text) = 'internal_training'::text) AND ((body -> 'quality_claim'::text) = 'false'::jsonb) AND (jsonb_typeof((body -> 'tag_id'::text)) = 'number'::text) AND ((body ->> 'tag_id'::text) ~ '^[1-9][0-9]*$'::text) AND (jsonb_typeof((body -> 'tag'::text)) = 'string'::text) AND ((length((body ->> 'tag'::text)) >= 1) AND (length((body ->> 'tag'::text)) <= 200)) AND ((body ->> 'artifact_sha256'::text) ~ '^[0-9a-f]{64}$'::text) AND (jsonb_typeof((body -> 'threshold'::text)) = 'number'::text)) IS TRUE)),
    CONSTRAINT tagger_measurement_anchor_body_check2 CHECK ((((((body ->> 'threshold'::text))::numeric > (0)::numeric) AND (((body ->> 'threshold'::text))::numeric < (1)::numeric)) IS TRUE)),
    CONSTRAINT tagger_measurement_anchor_canonical_body_check CHECK ((octet_length(canonical_body) <= 262144)),
    CONSTRAINT tagger_measurement_anchor_check CHECK (((canonical_body)::jsonb = body)),
    CONSTRAINT tagger_measurement_anchor_check1 CHECK ((measurement_sha256 = encode(sha256(convert_to(canonical_body, 'UTF8'::name)), 'hex'::text))),
    CONSTRAINT tagger_measurement_anchor_measurement_sha256_check CHECK ((measurement_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_measurement_anchor_submitted_by_check CHECK ((submitted_by > 0))
);


ALTER TABLE public.tagger_measurement_anchor OWNER TO kura;

--
-- Name: TABLE tagger_measurement_anchor; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_measurement_anchor IS 'Canonical-only immutable original internal measurement assertions. Not registration, training event, current GT baseline, authenticated human review or admission. Tag identity is historical and never rewritten. First submitter/time survive replay.';


--
-- Name: tagger_measurement_evidence; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_measurement_evidence (
    receipt_sha256 text NOT NULL,
    measurement_sha256 text NOT NULL,
    canonical_body text NOT NULL,
    body jsonb NOT NULL,
    submitted_by integer NOT NULL,
    received_at timestamp with time zone DEFAULT transaction_timestamp() NOT NULL,
    CONSTRAINT tagger_measurement_evidence_body_check CHECK ((jsonb_typeof(body) = 'object'::text)),
    CONSTRAINT tagger_measurement_evidence_canonical_body_check CHECK ((octet_length(canonical_body) <= 524288)),
    CONSTRAINT tagger_measurement_evidence_check CHECK (((canonical_body)::jsonb = body)),
    CONSTRAINT tagger_measurement_evidence_check1 CHECK ((receipt_sha256 = encode(sha256(convert_to(canonical_body, 'UTF8'::name)), 'hex'::text))),
    CONSTRAINT tagger_measurement_evidence_check2 CHECK (((((body ->> 'schema'::text) = 'measurement-qualification-evidence/1'::text) AND ((body ->> 'provenance'::text) = 'caller_assertion'::text) AND ((body ->> 'measurement_sha256'::text) = measurement_sha256) AND ((body ->> 'kind'::text) = ANY (ARRAY['human_sample'::text, 'runtime'::text, 'independent_review'::text])) AND (jsonb_typeof((body -> 'report'::text)) = 'object'::text)) IS TRUE)),
    CONSTRAINT tagger_measurement_evidence_receipt_sha256_check CHECK ((receipt_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_measurement_evidence_submitted_by_check CHECK ((submitted_by > 0))
);


ALTER TABLE public.tagger_measurement_evidence OWNER TO kura;

--
-- Name: TABLE tagger_measurement_evidence; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_measurement_evidence IS 'Canonical-only immutable caller assertions bound to original measurement content hashes. Never changes registration, lifecycle, candidates, holds, GT, policy, release or human-review events. Not admission or publication authority.';


--
-- Name: tagger_node_head; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_node_head (
    host text NOT NULL,
    tag_id integer NOT NULL,
    tag text NOT NULL,
    content_sha256 text NOT NULL,
    loaded boolean NOT NULL,
    detail text NOT NULL,
    reported_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tagger_node_head_detail_check CHECK ((length(btrim(detail)) > 0))
);


ALTER TABLE public.tagger_node_head OWNER TO kura;

--
-- Name: tagger_node_reap_authority; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_node_reap_authority AS
 SELECT n.host,
    p.tag_id,
    p.tag,
    p.content_sha256
   FROM ((public.tagger_head_policy p
     JOIN public.tagger_patch t ON (((t.tag_id = p.tag_id) AND (t.version = p.patch_version))))
     JOIN public.tagger_node_head n ON (((n.tag_id = p.tag_id) AND (n.content_sha256 = p.content_sha256))))
  WHERE ((t.status = 'approved'::text) AND (p.apply_mode = 'replace'::text) AND n.loaded);


ALTER VIEW public.tagger_node_reap_authority OWNER TO kura;

--
-- Name: tagger_operation; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_operation (
    idempotency_key text NOT NULL,
    scope text NOT NULL,
    target_id text NOT NULL,
    operation_type text NOT NULL,
    fencing_token bigint NOT NULL,
    requested_by text NOT NULL,
    result text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.tagger_operation OWNER TO kura;

--
-- Name: TABLE tagger_operation; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_operation IS 'idempotency_key is computed SERVER-SIDE by the governed function
        performing the operation (from scope+target_id+operation_type),
        never trusted from the caller -- callers do not need to agree on how
        to derive it. The composite UNIQUE(scope, target_id, operation_type)
        is what actually blocks a double-injection: even if two callers
        somehow produced two different idempotency_key values for what is
        logically the same operation, this constraint still rejects the
        second one.';


--
-- Name: tagger_patch_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_patch_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_patch_id_seq OWNER TO kura;

--
-- Name: tagger_patch_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_patch_id_seq OWNED BY public.tagger_patch.id;


--
-- Name: tagger_producer_threshold; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_producer_threshold (
    producer text NOT NULL,
    category smallint NOT NULL,
    threshold double precision NOT NULL,
    evidence text NOT NULL,
    CONSTRAINT tagger_producer_threshold_evidence_check CHECK ((length(btrim(evidence)) >= 10)),
    CONSTRAINT tagger_producer_threshold_threshold_check CHECK (((threshold > (0.0)::double precision) AND (threshold <= (1.0)::double precision)))
);


ALTER TABLE public.tagger_producer_threshold OWNER TO kura;

--
-- Name: tagger_qualification_evidence; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_qualification_evidence (
    receipt_sha256 text NOT NULL,
    registration_id bigint NOT NULL,
    context_sha256 text NOT NULL,
    context_canonical text NOT NULL,
    context jsonb NOT NULL,
    canonical_body text NOT NULL,
    body jsonb NOT NULL,
    submitted_by integer NOT NULL,
    received_at timestamp with time zone DEFAULT transaction_timestamp() NOT NULL,
    CONSTRAINT tagger_qualification_evidence_body_check CHECK ((jsonb_typeof(body) = 'object'::text)),
    CONSTRAINT tagger_qualification_evidence_canonical_body_check CHECK ((octet_length(canonical_body) <= 524288)),
    CONSTRAINT tagger_qualification_evidence_check CHECK (((context_canonical)::jsonb = context)),
    CONSTRAINT tagger_qualification_evidence_check1 CHECK ((context_sha256 = encode(sha256(convert_to(context_canonical, 'UTF8'::name)), 'hex'::text))),
    CONSTRAINT tagger_qualification_evidence_check2 CHECK (((canonical_body)::jsonb = body)),
    CONSTRAINT tagger_qualification_evidence_check3 CHECK ((receipt_sha256 = encode(sha256(convert_to(canonical_body, 'UTF8'::name)), 'hex'::text))),
    CONSTRAINT tagger_qualification_evidence_check4 CHECK (((((body ->> 'schema'::text) = 'qualification-evidence/1'::text) AND ((body ->> 'provenance'::text) = 'caller_assertion'::text) AND ((body ->> 'registration_id'::text) = (registration_id)::text) AND ((body ->> 'registration_context_sha256'::text) = context_sha256) AND ((body ->> 'kind'::text) = ANY (ARRAY['human_sample'::text, 'runtime'::text, 'independent_review'::text])) AND (((body -> 'report'::text) ->> 'artifact_sha256'::text) = (context ->> 'artifact_sha256'::text)) AND (((body -> 'report'::text) -> 'threshold'::text) = ((context -> 'metrics'::text) -> 'threshold'::text))) IS TRUE)),
    CONSTRAINT tagger_qualification_evidence_context_canonical_check CHECK ((octet_length(context_canonical) <= 262144)),
    CONSTRAINT tagger_qualification_evidence_context_check CHECK ((jsonb_typeof(context) = 'object'::text)),
    CONSTRAINT tagger_qualification_evidence_context_sha256_check CHECK ((context_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_qualification_evidence_receipt_sha256_check CHECK ((receipt_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_qualification_evidence_submitted_by_check CHECK ((submitted_by > 0))
);


ALTER TABLE public.tagger_qualification_evidence OWNER TO kura;

--
-- Name: TABLE tagger_qualification_evidence; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_qualification_evidence IS 'Canonical-only DML-immutable caller assertions; owner can alter schema. API validates closed report shapes and authenticated submitter. Does not approve, reopen, retrain, publish or change holds. First submitter/time survive identical replay.';


--
-- Name: tagger_reconciler_state; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_reconciler_state (
    id boolean DEFAULT true NOT NULL,
    paused boolean DEFAULT false NOT NULL,
    halt_reason text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text,
    CONSTRAINT tagger_reconciler_state_id_check CHECK (id)
);


ALTER TABLE public.tagger_reconciler_state OWNER TO kura;

--
-- Name: TABLE tagger_reconciler_state; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_reconciler_state IS 'Singleton (CHECK(id) forces exactly one row). paused=true stops
        every automatic transition the reconciler drives; the health timer
        sets it (with halt_reason) on a detected breach, a human clears it.
        This is the manual override the fail-closed design still preserves.';


--
-- Name: tagger_registration_request; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_registration_request (
    id bigint NOT NULL,
    tag text NOT NULL,
    source_host text NOT NULL,
    artifact_ref text NOT NULL,
    artifact_sha256 text NOT NULL,
    metrics jsonb,
    gt jsonb,
    status text DEFAULT 'pending'::text NOT NULL,
    rejected_reason text,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    validated_at timestamp with time zone,
    promoted_patch_id integer,
    lifecycle_event_id bigint,
    tag_id integer NOT NULL,
    review_class text,
    CONSTRAINT ck_trr_review_class CHECK (((review_class IS NULL) OR (review_class = ANY (ARRAY['deployable'::text, 'not_needed'::text, 'unmeasurable'::text, 'owner_decision'::text, 'floor_rejected'::text])))),
    CONSTRAINT tagger_registration_request_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'validated'::text, 'rejected'::text])))
);


ALTER TABLE public.tagger_registration_request OWNER TO kura;

--
-- Name: TABLE tagger_registration_request; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_registration_request IS 'The ONLY thing a training node (trainer) may write directly --
        canonical-writer invariant means trainer is a read-only replica of
        kura proper and must never INSERT into tagger_patch itself. A
        privileged primary-side service validates (schema, content-hash,
        provenance, dedup, compat) and only then creates the tagger_patch
        candidate row, recording it back here via promoted_patch_id.
        Registration (this table) and active-promotion (tagger_patch status
        flip) are two separate transitions, never combined into one.';


--
-- Name: COLUMN tagger_registration_request.review_class; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON COLUMN public.tagger_registration_request.review_class IS 'auto_review の判定 5 分類 (issue #55: status 2 値への潰し込みの解消)。NULL = 未判定 (pending)。unmeasurable = 測れなかった (GT 不足 — not now)、not_needed = 測った上で不要、owner_decision = 人間の決裁待ち、floor_rejected = 実際の基準未達/根拠欠落。rejected_reason の前置 prose は rendering に降格 — 機械はこの列を読む';


--
-- Name: tagger_registration_request_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_registration_request_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_registration_request_id_seq OWNER TO kura;

--
-- Name: tagger_registration_request_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_registration_request_id_seq OWNED BY public.tagger_registration_request.id;


--
-- Name: tagger_release_admissibility; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_release_admissibility (
    seq bigint NOT NULL,
    release_digest text NOT NULL,
    node text,
    admissible boolean NOT NULL,
    reason text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_by text NOT NULL
);


ALTER TABLE public.tagger_release_admissibility OWNER TO kura;

--
-- Name: tagger_release_admissibility_seq_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_release_admissibility_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_release_admissibility_seq_seq OWNER TO kura;

--
-- Name: tagger_release_admissibility_seq_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_release_admissibility_seq_seq OWNED BY public.tagger_release_admissibility.seq;


--
-- Name: tagger_release_component; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_release_component (
    release_digest text NOT NULL,
    role text NOT NULL,
    ordinal integer NOT NULL,
    content_sha256 text NOT NULL,
    deriver_sha256 text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT tagger_release_component_deriver_sha256_check CHECK ((deriver_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_release_component OWNER TO kura;

--
-- Name: tagger_release_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_release_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_release_id_seq OWNER TO kura;

--
-- Name: tagger_release_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_release_id_seq OWNED BY public.tagger_release.id;


--
-- Name: tagger_release_manifest; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_release_manifest (
    release_digest text NOT NULL,
    provenance jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    release_id integer,
    CONSTRAINT tagger_release_manifest_release_digest_check CHECK ((release_digest ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_release_manifest OWNER TO kura;

--
-- Name: tagger_review_catalog_receipt; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_catalog_receipt (
    revision text NOT NULL,
    inventory jsonb NOT NULL,
    verified_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.tagger_review_catalog_receipt OWNER TO kura_reconciler;

--
-- Name: tagger_review_cohort; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_cohort (
    snapshot_sha256 text NOT NULL,
    kind text NOT NULL,
    CONSTRAINT tagger_review_cohort_kind_check CHECK ((kind = ANY (ARRAY['base_switch'::text, 'independent_holdout'::text]))),
    CONSTRAINT tagger_review_cohort_snapshot_sha256_check CHECK ((snapshot_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_review_cohort OWNER TO kura_reconciler;

--
-- Name: tagger_review_set; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_set (
    queue_sha256 text NOT NULL,
    document bytea NOT NULL,
    tag_id integer NOT NULL,
    purpose text NOT NULL,
    frame_sha256 text NOT NULL,
    model_sha256 text,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    schema_version smallint NOT NULL,
    frozen_tag_name text NOT NULL,
    origin text NOT NULL,
    lane text NOT NULL,
    review_kind text NOT NULL,
    adjudication boolean NOT NULL,
    supersedes_queue_sha256 text,
    provenance_kind text,
    declared_origin text,
    artifact_sha256 text,
    snapshot_sha256 text,
    measurement_sha256 text,
    blind boolean GENERATED ALWAYS AS ((schema_version = 3)) STORED,
    CONSTRAINT review_kind_known CHECK ((review_kind = ANY (ARRAY['adjudication'::text, 'blind_comparison'::text, 'prepublication'::text, 'training_support'::text, 'age_check'::text, 'findings'::text, 'recheck'::text]))),
    CONSTRAINT review_lane_matches_origin CHECK ((lane =
CASE
    WHEN (origin = 'lora_findings'::text) THEN 'lora_findings'::text
    ELSE 'lifecycle'::text
END)),
    CONSTRAINT review_origin_known CHECK ((origin = ANY (ARRAY['legacy'::text, 'lifecycle'::text, 'lora_findings'::text]))),
    CONSTRAINT review_schema_known CHECK (((schema_version >= 1) AND (schema_version <= 3))),
    CONSTRAINT tagger_review_set_check CHECK ((queue_sha256 = encode(sha256(document), 'hex'::text))),
    CONSTRAINT tagger_review_set_document_check CHECK (((octet_length(document) >= 1) AND (octet_length(document) <= 131072))),
    CONSTRAINT tagger_review_set_frame_sha256_check CHECK ((frame_sha256 ~ '^[a-f0-9]{64}$'::text)),
    CONSTRAINT tagger_review_set_model_sha256_check CHECK ((model_sha256 ~ '^[a-f0-9]{64}$'::text)),
    CONSTRAINT tagger_review_set_purpose_check CHECK ((purpose = ANY (ARRAY['fixed_evaluation'::text, 'production_precision'::text, 'training_support'::text, 'boundary_recheck'::text, 'candidate_evaluation'::text, 'historical_label_recheck'::text, 'base_comparison'::text]))),
    CONSTRAINT tagger_review_set_queue_sha256_check CHECK ((queue_sha256 ~ '^[a-f0-9]{64}$'::text))
);


ALTER TABLE public.tagger_review_set OWNER TO kura_reconciler;

--
-- Name: TABLE tagger_review_set; Type: COMMENT; Schema: public; Owner: kura_reconciler
--

COMMENT ON TABLE public.tagger_review_set IS 'Canonical review request identity. Original bytes preserve existing response/score references. Not labels, independent evaluation proof or publication authority.';


--
-- Name: tagger_review_set_retirement; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_set_retirement (
    queue_sha256 text NOT NULL,
    actor_id integer NOT NULL,
    retired_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL
);


ALTER TABLE public.tagger_review_set_retirement OWNER TO kura_reconciler;

--
-- Name: tagger_review_current_set; Type: VIEW; Schema: public; Owner: kura_reconciler
--

CREATE VIEW public.tagger_review_current_set AS
 WITH direct AS (
         SELECT DISTINCT ON (tagger_review_set.tag_id, tagger_review_set.purpose) tagger_review_set.queue_sha256
           FROM public.tagger_review_set
          WHERE (tagger_review_set.schema_version = 3)
          ORDER BY tagger_review_set.tag_id, tagger_review_set.purpose, tagger_review_set.created_at DESC, tagger_review_set.queue_sha256
        )
 SELECT queue_sha256,
    tag_id,
    purpose,
    frame_sha256,
    model_sha256,
    created_at,
    schema_version,
    blind,
    origin,
    lane,
    review_kind,
    adjudication,
    snapshot_sha256
   FROM public.tagger_review_set q
  WHERE (((schema_version <> 3) OR (queue_sha256 IN ( SELECT direct.queue_sha256
           FROM direct))) AND (NOT (EXISTS ( SELECT
           FROM public.tagger_review_set replacement
          WHERE (replacement.supersedes_queue_sha256 = q.queue_sha256)))) AND (NOT (EXISTS ( SELECT
           FROM public.tagger_review_set_retirement r
          WHERE (r.queue_sha256 = q.queue_sha256)))));


ALTER VIEW public.tagger_review_current_set OWNER TO kura_reconciler;

--
-- Name: tagger_review_member_answer; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_member_answer (
    queue_sha256 text NOT NULL,
    post_id integer NOT NULL,
    event_id bigint NOT NULL,
    decision text NOT NULL,
    CONSTRAINT tagger_review_member_answer_decision_check CHECK ((decision = ANY (ARRAY['present'::text, 'absent'::text, 'uncertain'::text])))
);


ALTER TABLE public.tagger_review_member_answer OWNER TO kura_reconciler;

--
-- Name: tagger_review_set_member; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_set_member (
    queue_sha256 text NOT NULL,
    ordinal integer NOT NULL,
    post_id integer NOT NULL,
    display_sha256 text,
    CONSTRAINT tagger_review_set_member_display_sha256_check CHECK ((display_sha256 ~ '^[a-f0-9]{64}$'::text)),
    CONSTRAINT tagger_review_set_member_ordinal_check CHECK (((ordinal >= 0) AND (ordinal <= 499))),
    CONSTRAINT tagger_review_set_member_post_id_check CHECK ((post_id > 0))
);


ALTER TABLE public.tagger_review_set_member OWNER TO kura_reconciler;

--
-- Name: tagger_review_dashboard_counts; Type: VIEW; Schema: public; Owner: kura_reconciler
--

CREATE VIEW public.tagger_review_dashboard_counts WITH (security_invoker='true') AS
 WITH active AS MATERIALIZED (
         SELECT q.queue_sha256,
            q.tag_id,
            q.purpose,
            q.frame_sha256,
            q.model_sha256,
            q.created_at,
            q.schema_version,
            q.blind,
            q.origin,
            q.lane,
            q.review_kind,
            q.adjudication,
            q.snapshot_sha256,
            n.name AS tag,
            c.kind AS cohort_kind
           FROM ((public.tagger_review_current_set q
             JOIN public.tag_name n ON (((n.tag_id = q.tag_id) AND (n.ord = 0))))
             LEFT JOIN public.tagger_review_cohort c USING (snapshot_sha256))
        ), catalog_members AS MATERIALIZED (
         SELECT m.queue_sha256,
            m.post_id,
            m.ordinal
           FROM (active a
             JOIN public.tagger_review_set_member m USING (queue_sha256))
        ), settled AS MATERIALIZED (
         SELECT a.queue_sha256,
            count(*) AS total
           FROM ((active a
             JOIN catalog_members m USING (queue_sha256))
             LEFT JOIN public.tagger_review_member_answer answer ON (((answer.queue_sha256 = m.queue_sha256) AND (answer.post_id = m.post_id))))
          WHERE ((a.schema_version <> 1) AND (NOT a.adjudication))
          GROUP BY a.queue_sha256
         HAVING (count(*) = count(answer.event_id))
        ), open_members AS MATERIALIZED (
         SELECT m.queue_sha256,
            m.post_id,
            m.ordinal
           FROM catalog_members m
          WHERE (NOT (EXISTS ( SELECT 1
                   FROM settled s
                  WHERE (s.queue_sha256 = m.queue_sha256))))
        ), population_ids AS MATERIALIZED (
         SELECT DISTINCT open_members.post_id
           FROM open_members
        ), exclusion_tags AS MATERIALIZED (
         SELECT DISTINCT tag_name.tag_id
           FROM public.tag_name
          WHERE ((tag_name.name)::text = ANY (ARRAY[('tagger-training-exclude'::character varying)::text, ('loli'::character varying)::text, ('shota'::character varying)::text, ('child'::character varying)::text, ('female_child'::character varying)::text, ('male_child'::character varying)::text, ('aged_down'::character varying)::text, ('toddler'::character varying)::text, ('oppai_loli'::character varying)::text, ('kindergarten_uniform'::character varying)::text, ('randoseru'::character varying)::text, ('baby'::character varying)::text, ('onee-shota'::character varying)::text, ('onii-shota'::character varying)::text, ('lolidom'::character varying)::text, ('toddlercon'::character varying)::text, ('onee-loli'::character varying)::text, ('child_on_child'::character varying)::text]))
        ), post_facts AS MATERIALIZED (
         SELECT p.id,
            p.status,
            COALESCE((membership.hidden AND (NOT membership.visible)), false) AS hidden,
            COALESCE(membership.training, false) AS pool_excluded,
            (EXISTS ( SELECT 1
                   FROM public.post_tag ex
                  WHERE ((ex.post_id = p.id) AND (ex.tag_id = ANY (ARRAY( SELECT exclusion_tags.tag_id
                           FROM exclusion_tags)))))) AS tag_excluded
           FROM ((population_ids ids
             JOIN public.post p ON ((p.id = ids.post_id)))
             LEFT JOIN LATERAL ( SELECT bool_or(pl.hidden) AS hidden,
                    bool_or((NOT pl.hidden)) AS visible,
                    bool_or(ex.excluded) AS training
                   FROM ((public.pool_post pp
                     JOIN public.pool pl ON ((pl.id = pp.pool_id)))
                     LEFT JOIN public.tagger_auto_exclude_pool ex ON ((ex.pool_id = pp.pool_id)))
                  WHERE (pp.post_id = p.id)) membership ON (true))
        ), members AS (
         SELECT a.queue_sha256,
            a.tag_id,
            a.purpose,
            a.frame_sha256,
            a.model_sha256,
            a.created_at,
            a.schema_version,
            a.blind,
            a.origin,
            a.lane,
            a.review_kind,
            a.adjudication,
            a.snapshot_sha256,
            a.tag,
            a.cohort_kind,
            m.post_id,
            m.ordinal,
            answer.decision,
            pin.state AS pin
           FROM ((((active a
             JOIN open_members m USING (queue_sha256))
             JOIN post_facts p ON ((p.id = m.post_id)))
             LEFT JOIN public.tagger_review_member_answer answer ON (((answer.queue_sha256 = m.queue_sha256) AND (answer.post_id = m.post_id))))
             LEFT JOIN LATERAL ( SELECT ppin.state
                   FROM public.post_tag_pin ppin
                  WHERE ((a.schema_version = 1) AND (ppin.post_id = m.post_id) AND (ppin.tag_id = a.tag_id))
                 LIMIT 1) pin ON (true))
          WHERE ((NOT p.hidden) AND ((a.purpose <> ALL (ARRAY['historical_label_recheck'::text, 'training_support'::text])) OR a.adjudication OR ((p.status = 'ok'::text) AND (NOT p.pool_excluded) AND (NOT p.tag_excluded) AND ((answer.decision IS NOT NULL) OR ((a.tag)::text = ANY (ARRAY[('censored'::character varying)::text, ('uncensored'::character varying)::text, ('mosaic_censoring'::character varying)::text, ('bar_censor'::character varying)::text, ('censor'::character varying)::text])) OR (NOT (EXISTS ( SELECT pair.uncensored_post_id
                   FROM (public.censor_pair pair
                     JOIN public.post alt ON ((alt.id = pair.uncensored_post_id)))
                  WHERE ((pair.censored_post_id = p.id) AND pair.confirmed AND (pair.uncensored_post_id <> pair.censored_post_id) AND (alt.status = 'ok'::text) AND ((alt.type)::text = 'image'::text) AND (NOT (EXISTS ( SELECT 1
                           FROM (public.post_tag ex
                             JOIN public.tag_name name ON ((name.tag_id = ex.tag_id)))
                          WHERE ((ex.post_id = alt.id) AND ((name.name)::text = ANY (ARRAY[('tagger-training-exclude'::character varying)::text, ('loli'::character varying)::text, ('shota'::character varying)::text, ('child'::character varying)::text, ('female_child'::character varying)::text, ('male_child'::character varying)::text, ('aged_down'::character varying)::text, ('toddler'::character varying)::text, ('oppai_loli'::character varying)::text, ('kindergarten_uniform'::character varying)::text, ('randoseru'::character varying)::text, ('baby'::character varying)::text, ('onee-shota'::character varying)::text, ('onii-shota'::character varying)::text, ('lolidom'::character varying)::text, ('toddlercon'::character varying)::text, ('onee-loli'::character varying)::text, ('child_on_child'::character varying)::text])))))) AND (NOT (EXISTS ( SELECT 1
                           FROM (public.pool_post ex_pp
                             JOIN public.tagger_auto_exclude_pool ex_pool ON ((ex_pool.pool_id = ex_pp.pool_id)))
                          WHERE ((ex_pp.post_id = alt.id) AND ex_pool.excluded)))) AND ((NOT (EXISTS ( SELECT pool_post.post_id
                           FROM (public.pool_post
                             JOIN public.pool ON ((pool.id = pool_post.pool_id)))
                          WHERE (pool_post.post_id = alt.id)))) OR (EXISTS ( SELECT pool_post.post_id
                           FROM (public.pool_post
                             JOIN public.pool ON ((pool.id = pool_post.pool_id)))
                          WHERE ((pool_post.post_id = alt.id) AND (pool.hidden IS FALSE))))) AND (EXISTS ( SELECT 1
                           FROM (public.post_tag pt
                             JOIN public.tag_name n USING (tag_id))
                          WHERE ((pt.post_id = pair.censored_post_id) AND ((n.name)::text = ANY (ARRAY[('censored'::character varying)::text, ('mosaic_censoring'::character varying)::text, ('bar_censor'::character varying)::text, ('censor'::character varying)::text]))))) AND (NOT (EXISTS ( SELECT 1
                           FROM (public.post_tag pt
                             JOIN public.tag_name n USING (tag_id))
                          WHERE ((pt.post_id = alt.id) AND ((n.name)::text = ANY (ARRAY[('censored'::character varying)::text, ('mosaic_censoring'::character varying)::text, ('bar_censor'::character varying)::text, ('censor'::character varying)::text])))))) AND (((alt.media_location = 'pg'::text) AND (alt.data IS NOT NULL)) OR (EXISTS ( SELECT 1
                           FROM public.post_rendition r
                          WHERE ((r.post_id = alt.id) AND (r.kind = 'view'::text)))))))))))))
        )
 SELECT members.queue_sha256,
    members.tag,
    members.purpose,
    members.schema_version,
    members.lane,
    members.review_kind,
    members.cohort_kind,
    members.created_at,
    count(*) AS total,
    count(*) FILTER (WHERE
        CASE
            WHEN (members.schema_version = 1) THEN (members.pin = ANY (ARRAY['present'::text, 'absent'::text]))
            WHEN members.adjudication THEN (members.decision = ANY (ARRAY['present'::text, 'absent'::text]))
            ELSE (members.decision IS NOT NULL)
        END) AS answered
   FROM members
  GROUP BY members.queue_sha256, members.tag, members.purpose, members.schema_version, members.lane, members.review_kind, members.cohort_kind, members.created_at
UNION ALL
 SELECT a.queue_sha256,
    a.tag,
    a.purpose,
    a.schema_version,
    a.lane,
    a.review_kind,
    a.cohort_kind,
    a.created_at,
    s.total,
    s.total AS answered
   FROM (active a
     JOIN settled s USING (queue_sha256));


ALTER VIEW public.tagger_review_dashboard_counts OWNER TO kura_reconciler;

--
-- Name: tagger_review_lora_origin; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_lora_origin (
    queue_sha256 text NOT NULL
);


ALTER TABLE public.tagger_review_lora_origin OWNER TO kura_reconciler;

--
-- Name: tagger_review_need; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_review_need AS
 WITH pass AS (
         SELECT tagger_candidate_state_pass.checked_at,
            tagger_candidate_state_pass.min_gt_positive,
            tagger_candidate_state_pass.min_gt_negative,
            tagger_candidate_state_pass.min_gt_labels
           FROM public.tagger_candidate_state_pass
          WHERE tagger_candidate_state_pass.id
        ), s AS (
         SELECT c.tag,
            c.tag_id,
            c.reason,
            c.last_checked_at,
            COALESCE(((c.detail ->> 'gt_pos'::text))::integer, 0) AS gt_pos,
            COALESCE(((c.detail ->> 'gt_neg'::text))::integer, 0) AS gt_neg,
            ((c.detail ->> 'need_positives'::text))::integer AS need_positives,
            p.checked_at,
            p.min_gt_positive,
            p.min_gt_negative,
            p.min_gt_labels
           FROM (public.tagger_candidate_state c
             CROSS JOIN pass p)
          WHERE (((c.last_checked_at >= p.checked_at) OR (c.disposition = 'held'::text)) AND (c.reason = ANY (ARRAY['need_positives'::text, 'insufficient_labels'::text, 'insufficient_gt'::text])))
        ), latest_reg AS (
         SELECT DISTINCT ON (tagger_registration_request.tag_id) tagger_registration_request.tag_id,
            (tagger_registration_request.metrics -> 'serving_qualification'::text) AS q
           FROM public.tagger_registration_request
          ORDER BY tagger_registration_request.tag_id, tagger_registration_request.requested_at DESC, tagger_registration_request.id DESC
        ), from_state AS (
         SELECT s.tag_id,
            s.tag,
                CASE
                    WHEN (s.reason = 'need_positives'::text) THEN 'positive'::text
                    WHEN (s.reason = 'insufficient_labels'::text) THEN 'labels'::text
                    WHEN (s.gt_pos < s.min_gt_positive) THEN 'positive'::text
                    WHEN (s.gt_neg < s.min_gt_negative) THEN 'negative'::text
                    WHEN (((lr.q -> 'quality_floor'::text) -> 'reasons'::text) ? 'precision'::text) THEN 'positive'::text
                    WHEN (((lr.q -> 'quality_floor'::text) -> 'reasons'::text) ? 'recall'::text) THEN 'recall'::text
                    ELSE 'split'::text
                END AS need,
                CASE
                    WHEN (s.reason = 'need_positives'::text) THEN GREATEST(COALESCE(s.need_positives, (s.min_gt_positive - s.gt_pos)), 1)
                    WHEN (s.reason = 'insufficient_labels'::text) THEN GREATEST(((s.min_gt_labels - s.gt_pos) - s.gt_neg), 1)
                    WHEN (s.gt_pos < s.min_gt_positive) THEN (s.min_gt_positive - s.gt_pos)
                    WHEN (s.gt_neg < s.min_gt_negative) THEN (s.min_gt_negative - s.gt_neg)
                    ELSE NULL::integer
                END AS deficit,
            s.reason AS source_reason,
            s.gt_pos,
            s.gt_neg,
            s.last_checked_at AS recorded_at,
                CASE
                    WHEN (lr.q ? 'heldout'::text) THEN jsonb_build_object('recall', ((lr.q -> 'heldout'::text) -> 'recall'::text), 'precision', ((lr.q -> 'heldout'::text) -> 'precision'::text), 'auc', ((lr.q -> 'heldout'::text) -> 'auc'::text), 'heldout_positives', (COALESCE((((lr.q -> 'heldout'::text) ->> 'tp'::text))::integer, 0) + COALESCE((((lr.q -> 'heldout'::text) ->> 'fn'::text))::integer, 0)), 'failed', ((lr.q -> 'quality_floor'::text) -> 'reasons'::text))
                    ELSE NULL::jsonb
                END AS quality
           FROM (s
             LEFT JOIN latest_reg lr ON ((lr.tag_id = s.tag_id)))
        ), latest_run AS (
         SELECT DISTINCT ON (tagger_found_error.kind) tagger_found_error.kind,
            tagger_found_error.run_id
           FROM public.tagger_found_error
          ORDER BY tagger_found_error.kind, tagger_found_error.id DESC
        ), found AS (
         SELECT f.tag_id,
            min(f.kind) AS kind,
            max(f.found_at) AS found_at
           FROM (public.tagger_found_error f
             JOIN latest_run r_1 ON (((r_1.kind = f.kind) AND (r_1.run_id = f.run_id))))
          WHERE (NOT (EXISTS ( SELECT 1
                   FROM from_state x
                  WHERE (x.tag_id = f.tag_id))))
          GROUP BY f.tag_id
        ), from_found AS (
         SELECT f.tag_id,
            n.name AS tag,
            'negative'::text AS need,
            (GREATEST((fl.floor - g.neg), (1)::bigint))::integer AS deficit,
            ('found_error:'::text || f.kind) AS source_reason,
            (g.pos)::integer AS gt_pos,
            (g.neg)::integer AS gt_neg,
            f.found_at AS recorded_at,
            NULL::jsonb AS quality
           FROM (((found f
             CROSS JOIN ( SELECT COALESCE(( SELECT pass.min_gt_negative
                           FROM pass), ( SELECT (ceil(tagger_config.value))::integer AS ceil
                           FROM public.tagger_config
                          WHERE (tagger_config.key = 'min_gt_negative'::text)), 50) AS floor) fl)
             JOIN public.tag_name n ON (((n.tag_id = f.tag_id) AND (n.ord = 0))))
             CROSS JOIN LATERAL ( SELECT count(*) FILTER (WHERE (l.verdict = 'positive'::text)) AS pos,
                    count(*) FILTER (WHERE (l.verdict = 'negative'::text)) AS neg
                   FROM public.tagger_gt_label l
                  WHERE (l.tag_id = f.tag_id)) g)
          WHERE (g.neg < fl.floor)
        ), rows AS (
         SELECT from_state.tag_id,
            from_state.tag,
            from_state.need,
            from_state.deficit,
            from_state.source_reason,
            from_state.gt_pos,
            from_state.gt_neg,
            from_state.recorded_at,
            from_state.quality
           FROM from_state
        UNION ALL
         SELECT from_found.tag_id,
            from_found.tag,
            from_found.need,
            from_found.deficit,
            from_found.source_reason,
            from_found.gt_pos,
            from_found.gt_neg,
            from_found.recorded_at,
            from_found.quality
           FROM from_found
        )
 SELECT r.tag_id,
    r.tag,
    r.need,
    r.deficit,
    r.source_reason,
    r.gt_pos,
    r.gt_neg,
    r.recorded_at,
    COALESCE(((d.verification = ANY (ARRAY['verified'::text, 'excerpt'::text, 'human'::text])) AND (NOT d.flagged) AND (d.description ~ '(出典|https?://)'::text) AND (d.description !~ '^[^。]*のキャラクター[。]?\s*(（出典[^）]*）)?\s*$'::text) AND (((k.name)::text <> 'character'::text) OR (d.description ~* '(髪|目|瞳|服|衣装|肌|角|耳|尻尾|翼|眼鏡|帽子|hair|eyes|eye|outfit|wear|dress|uniform|skin|horn|ears|tail|wings|glasses|hat)'::text))), false) AS described,
    r.quality
   FROM (((rows r
     JOIN public.tag t ON ((t.id = r.tag_id)))
     JOIN public.tag_category k ON ((k.id = t.category_id)))
     LEFT JOIN public.tag_description_current d ON ((d.tag_id = r.tag_id)));


ALTER VIEW public.tagger_review_need OWNER TO kura;

--
-- Name: tagger_review_registry_activation; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_review_registry_activation (
    singleton boolean NOT NULL,
    inventory_sha256 text NOT NULL,
    initial_sets integer NOT NULL,
    activated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT tagger_review_registry_activation_initial_sets_check CHECK ((initial_sets > 0)),
    CONSTRAINT tagger_review_registry_activation_inventory_sha256_check CHECK ((inventory_sha256 ~ '^[a-f0-9]{64}$'::text)),
    CONSTRAINT tagger_review_registry_activation_singleton_check CHECK (singleton)
);


ALTER TABLE public.tagger_review_registry_activation OWNER TO kura_reconciler;

--
-- Name: tagger_review_set_completion; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_review_set_completion (
    queue_sha256 text NOT NULL,
    members integer NOT NULL,
    completed_at timestamp with time zone NOT NULL,
    CONSTRAINT tagger_review_set_completion_members_check CHECK ((members > 0))
);


ALTER TABLE public.tagger_review_set_completion OWNER TO kura;

--
-- Name: tagger_review_set_progress; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_review_set_progress (
    queue_sha256 text NOT NULL,
    members integer NOT NULL,
    answered integer NOT NULL,
    completed_at timestamp with time zone,
    open boolean GENERATED ALWAYS AS ((answered < members)) STORED,
    recounted_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tagger_review_set_progress_check CHECK (((answered >= 0) AND (answered <= members))),
    CONSTRAINT tagger_review_set_progress_members_check CHECK ((members > 0))
);


ALTER TABLE public.tagger_review_set_progress OWNER TO kura;

--
-- Name: tagger_stage_transition; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_stage_transition (
    id bigint NOT NULL,
    from_stage text,
    to_stage text NOT NULL,
    kind text NOT NULL,
    CONSTRAINT tagger_stage_transition_kind_check CHECK ((kind = ANY (ARRAY['advance'::text, 'rollback'::text])))
);


ALTER TABLE public.tagger_stage_transition OWNER TO kura;

--
-- Name: TABLE tagger_stage_transition; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_stage_transition IS 'The allowed-edge graph for tagger_lifecycle_event. advance rows
        must have to_stage.rank > from_stage.rank (enforced by the
        trg_tagger_lifecycle_event_edge trigger below, not just convention);
        rollback rows are the only way to move to a lower rank, and each one
        is an explicit, reviewed edge -- a bare rank decrease is otherwise
        structurally unexpressable.';


--
-- Name: tagger_stage_transition_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_stage_transition_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_stage_transition_id_seq OWNER TO kura;

--
-- Name: tagger_stage_transition_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_stage_transition_id_seq OWNED BY public.tagger_stage_transition.id;


--
-- Name: tagger_sweep_run; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_sweep_run (
    id bigint NOT NULL,
    release_id integer NOT NULL,
    release_generation bigint NOT NULL,
    requested_ceiling integer NOT NULL,
    flipped_count integer DEFAULT 0 NOT NULL,
    dry_run boolean DEFAULT false NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT tagger_sweep_run_status_check CHECK ((status = ANY (ARRAY['running'::text, 'completed'::text, 'aborted_toctou'::text, 'failed'::text])))
);


ALTER TABLE public.tagger_sweep_run OWNER TO kura;

--
-- Name: TABLE tagger_sweep_run; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON TABLE public.tagger_sweep_run IS 'One row per backlog-sweep invocation, pinned to the exact
        (release_id, generation) it targeted at start. A sweep whose
        generation no longer matches tagger_release_active.generation by
        commit time aborts as aborted_toctou rather than flipping posts
        against a target that is no longer the active release.';


--
-- Name: tagger_sweep_run_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.tagger_sweep_run_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_sweep_run_id_seq OWNER TO kura;

--
-- Name: tagger_sweep_run_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.tagger_sweep_run_id_seq OWNED BY public.tagger_sweep_run.id;


--
-- Name: tagger_tag_condition; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_tag_condition (
    name text NOT NULL,
    all_tags text[] DEFAULT '{}'::text[] NOT NULL,
    any_tags text[] DEFAULT '{}'::text[] NOT NULL,
    none_tags text[] DEFAULT '{}'::text[] NOT NULL,
    evidence text NOT NULL,
    CONSTRAINT tagger_tag_condition_evidence_check CHECK ((length(btrim(evidence)) >= 10))
);


ALTER TABLE public.tagger_tag_condition OWNER TO kura;

--
-- Name: tagger_tag_rule; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_tag_rule (
    producer text NOT NULL,
    tag_id integer NOT NULL,
    tag text NOT NULL,
    threshold double precision NOT NULL,
    remove_below double precision NOT NULL,
    may_add boolean NOT NULL,
    may_remove boolean NOT NULL,
    condition text DEFAULT 'always'::text NOT NULL,
    evidence text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT tagger_tag_rule_check CHECK ((remove_below <= threshold)),
    CONSTRAINT tagger_tag_rule_check1 CHECK ((may_add OR may_remove)),
    CONSTRAINT tagger_tag_rule_evidence_check CHECK ((length(btrim(evidence)) >= 10)),
    CONSTRAINT tagger_tag_rule_remove_below_check CHECK ((remove_below > (0.0)::double precision)),
    CONSTRAINT tagger_tag_rule_threshold_check CHECK (((threshold > (0.0)::double precision) AND (threshold <= (1.0)::double precision)))
);


ALTER TABLE public.tagger_tag_rule OWNER TO kura;

--
-- Name: tagger_tag_application; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_tag_application AS
 SELECT r.producer,
    r.tag_id,
    r.tag,
    r.threshold,
    r.remove_below,
    r.may_add,
    r.may_remove,
    c.all_tags,
    c.any_tags,
    c.none_tags
   FROM (public.tagger_tag_rule r
     JOIN public.tagger_tag_condition c ON ((c.name = r.condition)))
UNION ALL
 SELECT 'head'::text AS producer,
    p.tag_id,
    p.tag,
    p.threshold,
    p.threshold AS remove_below,
    true AS may_add,
    (p.apply_mode = 'replace'::text) AS may_remove,
    p.gate_tags AS all_tags,
    '{}'::text[] AS any_tags,
    '{}'::text[] AS none_tags
   FROM (public.tagger_head_policy p
     JOIN ( SELECT tagger_head_policy.tag_id,
            max(tagger_head_policy.patch_version) AS v
           FROM public.tagger_head_policy
          GROUP BY tagger_head_policy.tag_id) latest ON (((latest.tag_id = p.tag_id) AND (latest.v = p.patch_version))));


ALTER VIEW public.tagger_tag_application OWNER TO kura;

--
-- Name: tagger_tag_exclusion; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.tagger_tag_exclusion (
    tag_a_id integer NOT NULL,
    tag_b_id integer NOT NULL,
    condition text DEFAULT 'always'::text NOT NULL,
    evidence text NOT NULL,
    CONSTRAINT tagger_tag_exclusion_check CHECK ((tag_a_id < tag_b_id)),
    CONSTRAINT tagger_tag_exclusion_evidence_check CHECK ((length(btrim(evidence)) >= 10))
);


ALTER TABLE public.tagger_tag_exclusion OWNER TO kura;

--
-- Name: tagger_tag_source; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagger_tag_source (
    seq bigint NOT NULL,
    tag text NOT NULL,
    tag_id integer NOT NULL,
    source text NOT NULL,
    source_model_sha256 text,
    threshold numeric,
    verdict_sha256 text,
    evidence jsonb,
    reason text NOT NULL,
    decided_by text NOT NULL,
    actor_type text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    supersedes_seq bigint,
    CONSTRAINT ck_tts_incumbent_is_bare CHECK (((source <> 'incumbent'::text) OR ((source_model_sha256 IS NULL) AND (threshold IS NULL)))),
    CONSTRAINT ck_tts_routed_has_evidence CHECK (((source = 'incumbent'::text) OR ((source_model_sha256 IS NOT NULL) AND (threshold IS NOT NULL) AND (verdict_sha256 IS NOT NULL) AND (evidence IS NOT NULL)))),
    CONSTRAINT tagger_tag_source_actor_type_check CHECK ((actor_type = ANY (ARRAY['human'::text, 'policy'::text, 'automation'::text]))),
    CONSTRAINT tagger_tag_source_decided_by_check CHECK ((length(btrim(decided_by)) > 0)),
    CONSTRAINT tagger_tag_source_reason_check CHECK ((length(btrim(reason)) > 0)),
    CONSTRAINT tagger_tag_source_source_check CHECK ((source ~ '^[a-z0-9][a-z0-9._-]*$'::text)),
    CONSTRAINT tagger_tag_source_source_model_sha256_check CHECK ((source_model_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT tagger_tag_source_threshold_check CHECK (((threshold > (0)::numeric) AND (threshold < (1)::numeric))),
    CONSTRAINT tagger_tag_source_verdict_sha256_check CHECK ((verdict_sha256 ~ '^[0-9a-f]{64}$'::text))
);


ALTER TABLE public.tagger_tag_source OWNER TO kura_reconciler;

--
-- Name: TABLE tagger_tag_source; Type: COMMENT; Schema: public; Owner: kura_reconciler
--

COMMENT ON TABLE public.tagger_tag_source IS 'Per-tag decision source of the release (EVA02 per tag, owner 2026-11-29). Append-only; current = latest seq per tag. Writes only via tagger_governed_record_tag_source, which re-checks ruling 3 on the verdict row.';


--
-- Name: tagger_tag_source_current; Type: VIEW; Schema: public; Owner: kura_reconciler
--

CREATE VIEW public.tagger_tag_source_current AS
 SELECT DISTINCT ON (tag_id) seq,
    tag,
    tag_id,
    source,
    source_model_sha256,
    threshold,
    verdict_sha256,
    evidence,
    reason,
    decided_by,
    actor_type,
    decided_at,
    supersedes_seq
   FROM public.tagger_tag_source
  ORDER BY tag_id, seq DESC;


ALTER VIEW public.tagger_tag_source_current OWNER TO kura_reconciler;

--
-- Name: tagger_tag_source_seq_seq; Type: SEQUENCE; Schema: public; Owner: kura_reconciler
--

CREATE SEQUENCE public.tagger_tag_source_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagger_tag_source_seq_seq OWNER TO kura_reconciler;

--
-- Name: tagger_tag_source_seq_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura_reconciler
--

ALTER SEQUENCE public.tagger_tag_source_seq_seq OWNED BY public.tagger_tag_source.seq;


--
-- Name: tagger_tag_state; Type: VIEW; Schema: public; Owner: kura
--

CREATE VIEW public.tagger_tag_state AS
 SELECT t.id AS tag_id,
    public.tagger_tag_name_of(t.id) AS tag,
    tc.name AS category,
    t.post_count,
    lc.lifecycle_stage,
    lc.patch_version,
    lc.patch_status,
    lc.head_type,
    lc.on_active_release,
    hp.threshold,
    hp.apply_mode,
    hp.gate_tags,
    hp.measured_recall,
    hp.operating_point,
    ((r.metrics -> 'classification'::text) ->> 'verdict'::text) AS verdict,
    (((r.metrics -> 'classification'::text) ->> 'lift'::text))::double precision AS lift,
    (((r.metrics -> 'classification'::text) ->> 'net_fp_removed_deploy'::text))::double precision AS net_fp_removed,
    ((r.gt ->> 'positive'::text))::integer AS gt_positive,
    ((r.gt ->> 'negative'::text))::integer AS gt_negative,
    COALESCE(q.active, false) AS quarantined
   FROM (((((public.tag t
     JOIN public.tag_category tc ON ((tc.id = t.category_id)))
     LEFT JOIN public.tagger_lifecycle lc ON ((lc.tag_id = t.id)))
     LEFT JOIN public.tagger_head_policy hp ON (((hp.tag_id = t.id) AND (hp.patch_version = lc.patch_version))))
     LEFT JOIN LATERAL ( SELECT rr.metrics,
            rr.gt
           FROM public.tagger_registration_request rr
          WHERE (rr.tag_id = t.id)
          ORDER BY rr.id DESC
         LIMIT 1) r ON (true))
     LEFT JOIN public.tag_quarantine q ON ((q.tag_id = t.id)));


ALTER VIEW public.tagger_tag_state OWNER TO kura;

--
-- Name: tagging_priority; Type: TABLE; Schema: public; Owner: kura_reconciler
--

CREATE TABLE public.tagging_priority (
    id bigint NOT NULL,
    selector jsonb NOT NULL,
    rank integer NOT NULL,
    reason text NOT NULL,
    decided_by text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    withdrawn_at timestamp with time zone,
    withdrawn_reason text,
    CONSTRAINT tagging_priority_check CHECK ((expires_at > decided_at)),
    CONSTRAINT tagging_priority_check1 CHECK (((withdrawn_at IS NULL) = (withdrawn_reason IS NULL))),
    CONSTRAINT tagging_priority_decided_by_check CHECK (((length(btrim(decided_by)) >= 1) AND (length(btrim(decided_by)) <= 80))),
    CONSTRAINT tagging_priority_rank_check CHECK (((rank >= 1) AND (rank <= 100))),
    CONSTRAINT tagging_priority_reason_check CHECK (((length(btrim(reason)) >= 3) AND (length(btrim(reason)) <= 300))),
    CONSTRAINT tagging_priority_selector_check CHECK (((jsonb_typeof(selector) = 'object'::text) AND ((selector ? 'tag'::text) OR (selector ? 'pool'::text) OR (selector ? 'post_ids'::text)) AND ((((selector - 'tag'::text) - 'pool'::text) - 'post_ids'::text) = '{}'::jsonb)))
);


ALTER TABLE public.tagging_priority OWNER TO kura_reconciler;

--
-- Name: tagging_priority_id_seq; Type: SEQUENCE; Schema: public; Owner: kura_reconciler
--

CREATE SEQUENCE public.tagging_priority_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tagging_priority_id_seq OWNER TO kura_reconciler;

--
-- Name: tagging_priority_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura_reconciler
--

ALTER SEQUENCE public.tagging_priority_id_seq OWNED BY public.tagging_priority.id;


--
-- Name: user; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public."user" (
    id integer NOT NULL,
    name character varying(50) NOT NULL,
    email character varying(64),
    rank character varying(32) NOT NULL,
    creation_time timestamp without time zone NOT NULL,
    last_login_time timestamp without time zone,
    avatar_style character varying(32) NOT NULL,
    version integer NOT NULL,
    password_revision smallint NOT NULL,
    broker_trust_tier character varying(32)
);


ALTER TABLE public."user" OWNER TO kura;

--
-- Name: user_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.user_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.user_id_seq OWNER TO kura;

--
-- Name: user_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.user_id_seq OWNED BY public."user".id;


--
-- Name: user_token; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.user_token (
    id integer NOT NULL,
    user_id integer NOT NULL,
    token character varying(36) NOT NULL,
    note character varying(128),
    enabled boolean NOT NULL,
    expiration_time timestamp without time zone,
    creation_time timestamp without time zone NOT NULL,
    last_edit_time timestamp without time zone,
    version integer NOT NULL
);


ALTER TABLE public.user_token OWNER TO kura;

--
-- Name: user_token_id_seq; Type: SEQUENCE; Schema: public; Owner: kura
--

CREATE SEQUENCE public.user_token_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.user_token_id_seq OWNER TO kura;

--
-- Name: user_token_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: kura
--

ALTER SEQUENCE public.user_token_id_seq OWNED BY public.user_token.id;


--
-- Name: work; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.work (
    id integer NOT NULL,
    split text NOT NULL,
    group_id integer NOT NULL,
    size integer NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT work_size_check CHECK ((size >= 1)),
    CONSTRAINT work_split_check CHECK ((split = ANY (ARRAY['single_author'::text, 'by_page_author'::text, 'unknown_split'::text])))
);


ALTER TABLE public.work OWNER TO kura;

--
-- Name: work_pass; Type: TABLE; Schema: public; Owner: kura
--

CREATE TABLE public.work_pass (
    id smallint NOT NULL,
    completed_at timestamp with time zone,
    works integer DEFAULT 0 NOT NULL,
    groups integer DEFAULT 0 NOT NULL,
    drift integer,
    CONSTRAINT work_pass_id_check CHECK ((id = 1))
);


ALTER TABLE public.work_pass OWNER TO kura;

--
-- Name: age_answer id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer ALTER COLUMN id SET DEFAULT nextval('public.age_answer_id_seq'::regclass);


--
-- Name: age_question id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question ALTER COLUMN id SET DEFAULT nextval('public.age_question_id_seq'::regclass);


--
-- Name: censor_annotation id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation ALTER COLUMN id SET DEFAULT nextval('public.censor_annotation_id_seq'::regclass);


--
-- Name: censor_pair id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair ALTER COLUMN id SET DEFAULT nextval('public.censor_pair_id_seq'::regclass);


--
-- Name: character_age_answer id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_answer ALTER COLUMN id SET DEFAULT nextval('public.character_age_answer_id_seq'::regclass);


--
-- Name: character_age_question id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_question ALTER COLUMN id SET DEFAULT nextval('public.character_age_question_id_seq'::regclass);


--
-- Name: character_candidate_move id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate_move ALTER COLUMN id SET DEFAULT nextval('public.character_candidate_move_id_seq'::regclass);


--
-- Name: character_words_family id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_words_family ALTER COLUMN id SET DEFAULT nextval('public.character_words_family_id_seq'::regclass);


--
-- Name: client_timing id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.client_timing ALTER COLUMN id SET DEFAULT nextval('public.client_timing_id_seq'::regclass);


--
-- Name: collection id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.collection ALTER COLUMN id SET DEFAULT nextval('public.collection_id_seq'::regclass);


--
-- Name: kura_character_lora id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character_lora ALTER COLUMN id SET DEFAULT nextval('public.kura_character_lora_id_seq'::regclass);


--
-- Name: kura_node_setting_history id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_setting_history ALTER COLUMN id SET DEFAULT nextval('public.kura_node_setting_history_id_seq'::regclass);


--
-- Name: kura_task id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task ALTER COLUMN id SET DEFAULT nextval('public.kura_task_id_seq'::regclass);


--
-- Name: kura_task_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_event ALTER COLUMN id SET DEFAULT nextval('public.kura_task_event_id_seq'::regclass);


--
-- Name: kura_task_owner_action id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_owner_action ALTER COLUMN id SET DEFAULT nextval('public.kura_task_owner_action_id_seq'::regclass);


--
-- Name: kura_task_wait id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_wait ALTER COLUMN id SET DEFAULT nextval('public.kura_task_wait_id_seq'::regclass);


--
-- Name: lora_asset id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_asset ALTER COLUMN id SET DEFAULT nextval('public.lora_asset_id_seq'::regclass);


--
-- Name: lora_concept id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_concept ALTER COLUMN id SET DEFAULT nextval('public.lora_concept_id_seq'::regclass);


--
-- Name: lora_deployment id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_deployment ALTER COLUMN id SET DEFAULT nextval('public.lora_deployment_id_seq'::regclass);


--
-- Name: lora_evaluation id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_evaluation ALTER COLUMN id SET DEFAULT nextval('public.lora_evaluation_id_seq'::regclass);


--
-- Name: lora_gate id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_gate ALTER COLUMN id SET DEFAULT nextval('public.lora_gate_id_seq'::regclass);


--
-- Name: lora_generation id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation ALTER COLUMN id SET DEFAULT nextval('public.lora_generation_id_seq'::regclass);


--
-- Name: lora_judgment id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_judgment ALTER COLUMN id SET DEFAULT nextval('public.lora_judgment_id_seq'::regclass);


--
-- Name: lora_model status; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_model ALTER COLUMN status SET DEFAULT 'available'::text;


--
-- Name: lora_model origin; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_model ALTER COLUMN origin SET DEFAULT 'trained'::text;


--
-- Name: lora_post id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_post ALTER COLUMN id SET DEFAULT nextval('public.lora_post_id_seq'::regclass);


--
-- Name: lora_recipe id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe ALTER COLUMN id SET DEFAULT nextval('public.lora_recipe_id_seq'::regclass);


--
-- Name: lora_teacher_member id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_member ALTER COLUMN id SET DEFAULT nextval('public.lora_teacher_member_id_seq'::regclass);


--
-- Name: lora_teacher_set id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set ALTER COLUMN id SET DEFAULT nextval('public.lora_teacher_set_id_seq'::regclass);


--
-- Name: lora_training_run id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_training_run ALTER COLUMN id SET DEFAULT nextval('public.lora_training_run_id_seq'::regclass);


--
-- Name: observation id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.observation ALTER COLUMN id SET DEFAULT nextval('public.human_observation_id_seq'::regclass);


--
-- Name: pool id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool ALTER COLUMN id SET DEFAULT nextval('public.pool_id_seq'::regclass);


--
-- Name: pool_category id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_category ALTER COLUMN id SET DEFAULT nextval('public.pool_category_id_seq'::regclass);


--
-- Name: pool_name pool_name_id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_name ALTER COLUMN pool_name_id SET DEFAULT nextval('public.pool_name_pool_name_id_seq'::regclass);


--
-- Name: post id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post ALTER COLUMN id SET DEFAULT nextval('public.post_id_seq'::regclass);


--
-- Name: post_censor_review id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_censor_review ALTER COLUMN id SET DEFAULT nextval('public.post_censor_review_id_seq'::regclass);


--
-- Name: post_tag_actor_claim claimed_at; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_actor_claim ALTER COLUMN claimed_at SET DEFAULT now();


--
-- Name: post_tag_audit id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_audit ALTER COLUMN id SET DEFAULT nextval('public.post_tag_audit_id_seq'::regclass);


--
-- Name: post_variant id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_variant ALTER COLUMN id SET DEFAULT nextval('public.post_variant_id_seq'::regclass);


--
-- Name: ruling id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling ALTER COLUMN id SET DEFAULT nextval('public.ruling_id_seq'::regclass);


--
-- Name: tag id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag ALTER COLUMN id SET DEFAULT nextval('public.tag_id_seq'::regclass);


--
-- Name: tag_category id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_category ALTER COLUMN id SET DEFAULT nextval('public.tag_category_id_seq'::regclass);


--
-- Name: tag_description_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_description_event ALTER COLUMN id SET DEFAULT nextval('public.tag_description_event_id_seq'::regclass);


--
-- Name: tag_group_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_event ALTER COLUMN id SET DEFAULT nextval('public.tag_group_event_id_seq'::regclass);


--
-- Name: tag_link id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_link ALTER COLUMN id SET DEFAULT nextval('public.tag_link_id_seq'::regclass);


--
-- Name: tag_name tag_name_id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_name ALTER COLUMN tag_name_id SET DEFAULT nextval('public.tag_name_tag_name_id_seq'::regclass);


--
-- Name: tag_pin_inventory id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_pin_inventory ALTER COLUMN id SET DEFAULT nextval('public.tag_pin_inventory_id_seq'::regclass);


--
-- Name: tag_policy_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy_event ALTER COLUMN id SET DEFAULT nextval('public.tag_policy_event_id_seq'::regclass);


--
-- Name: tag_quarantine id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_quarantine ALTER COLUMN id SET DEFAULT nextval('public.tag_quarantine_id_seq'::regclass);


--
-- Name: tagger_auto_exclude_pool_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_auto_exclude_pool_event ALTER COLUMN id SET DEFAULT nextval('public.tagger_auto_exclude_pool_event_id_seq'::regclass);


--
-- Name: tagger_candidate_disposition seq; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_disposition ALTER COLUMN seq SET DEFAULT nextval('public.tagger_candidate_disposition_seq_seq'::regclass);


--
-- Name: tagger_candidate_event seq; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_event ALTER COLUMN seq SET DEFAULT nextval('public.tagger_candidate_event_seq_seq'::regclass);


--
-- Name: tagger_candidate_state_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_state_event ALTER COLUMN id SET DEFAULT nextval('public.tagger_candidate_state_event_id_seq'::regclass);


--
-- Name: tagger_found_error id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_found_error ALTER COLUMN id SET DEFAULT nextval('public.tagger_found_error_id_seq'::regclass);


--
-- Name: tagger_gt_label id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label ALTER COLUMN id SET DEFAULT nextval('public.tagger_gt_label_id_seq'::regclass);


--
-- Name: tagger_head_candidate id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_candidate ALTER COLUMN id SET DEFAULT nextval('public.tagger_head_candidate_id_seq'::regclass);


--
-- Name: tagger_lifecycle_event id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_event ALTER COLUMN id SET DEFAULT nextval('public.tagger_lifecycle_event_id_seq'::regclass);


--
-- Name: tagger_patch id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_patch ALTER COLUMN id SET DEFAULT nextval('public.tagger_patch_id_seq'::regclass);


--
-- Name: tagger_registration_request id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_registration_request ALTER COLUMN id SET DEFAULT nextval('public.tagger_registration_request_id_seq'::regclass);


--
-- Name: tagger_release id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release ALTER COLUMN id SET DEFAULT nextval('public.tagger_release_id_seq'::regclass);


--
-- Name: tagger_release_admissibility seq; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_admissibility ALTER COLUMN seq SET DEFAULT nextval('public.tagger_release_admissibility_seq_seq'::regclass);


--
-- Name: tagger_stage_transition id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage_transition ALTER COLUMN id SET DEFAULT nextval('public.tagger_stage_transition_id_seq'::regclass);


--
-- Name: tagger_sweep_run id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_sweep_run ALTER COLUMN id SET DEFAULT nextval('public.tagger_sweep_run_id_seq'::regclass);


--
-- Name: tagger_tag_source seq; Type: DEFAULT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_tag_source ALTER COLUMN seq SET DEFAULT nextval('public.tagger_tag_source_seq_seq'::regclass);


--
-- Name: tagging_priority id; Type: DEFAULT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagging_priority ALTER COLUMN id SET DEFAULT nextval('public.tagging_priority_id_seq'::regclass);


--
-- Name: user id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public."user" ALTER COLUMN id SET DEFAULT nextval('public.user_id_seq'::regclass);


--
-- Name: user_token id; Type: DEFAULT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.user_token ALTER COLUMN id SET DEFAULT nextval('public.user_token_id_seq'::regclass);


--
-- Name: actor actor_actor_id_key; Type: CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.actor
    ADD CONSTRAINT actor_actor_id_key UNIQUE (actor_id);


--
-- Name: actor actor_pkey; Type: CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.actor
    ADD CONSTRAINT actor_pkey PRIMARY KEY (id);


--
-- Name: claim claim_pkey; Type: CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.claim
    ADD CONSTRAINT claim_pkey PRIMARY KEY (post_id, tag_id, actor_key);


--
-- Name: migration migration_pkey; Type: CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.migration
    ADD CONSTRAINT migration_pkey PRIMARY KEY (singleton);


--
-- Name: asset_label_state asset_label_state_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset_label_state
    ADD CONSTRAINT asset_label_state_pkey PRIMARY KEY (asset_id);


--
-- Name: asset asset_owner_id_blob_id_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset
    ADD CONSTRAINT asset_owner_id_blob_id_key UNIQUE (owner_id, blob_id);


--
-- Name: asset asset_owner_id_id_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset
    ADD CONSTRAINT asset_owner_id_id_key UNIQUE (owner_id, id);


--
-- Name: asset asset_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset
    ADD CONSTRAINT asset_pkey PRIMARY KEY (id);


--
-- Name: asset asset_uuid_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset
    ADD CONSTRAINT asset_uuid_key UNIQUE (uuid);


--
-- Name: blob_location blob_location_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.blob_location
    ADD CONSTRAINT blob_location_pkey PRIMARY KEY (blob_id);


--
-- Name: blob_location blob_location_storage_key_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.blob_location
    ADD CONSTRAINT blob_location_storage_key_key UNIQUE (storage_key);


--
-- Name: blob blob_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.blob
    ADD CONSTRAINT blob_pkey PRIMARY KEY (id);


--
-- Name: blob blob_sha256_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.blob
    ADD CONSTRAINT blob_sha256_key UNIQUE (sha256);


--
-- Name: collection_entry collection_entry_collection_id_position_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection_entry
    ADD CONSTRAINT collection_entry_collection_id_position_key UNIQUE (collection_id, "position");


--
-- Name: collection_entry collection_entry_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection_entry
    ADD CONSTRAINT collection_entry_pkey PRIMARY KEY (id);


--
-- Name: collection collection_owner_id_id_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection
    ADD CONSTRAINT collection_owner_id_id_key UNIQUE (owner_id, id);


--
-- Name: collection collection_owner_id_request_key_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection
    ADD CONSTRAINT collection_owner_id_request_key_key UNIQUE (owner_id, request_key);


--
-- Name: collection collection_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection
    ADD CONSTRAINT collection_pkey PRIMARY KEY (id);


--
-- Name: import_item import_item_collection_id_collection_position_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_item
    ADD CONSTRAINT import_item_collection_id_collection_position_key UNIQUE (collection_id, collection_position);


--
-- Name: import_item import_item_owner_id_request_key_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_item
    ADD CONSTRAINT import_item_owner_id_request_key_key UNIQUE (owner_id, request_key);


--
-- Name: import_item import_item_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_item
    ADD CONSTRAINT import_item_pkey PRIMARY KEY (owner_id, operation_key, "position");


--
-- Name: import_operation import_operation_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_operation
    ADD CONSTRAINT import_operation_pkey PRIMARY KEY (owner_id, request_key);


--
-- Name: label_head label_head_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_head
    ADD CONSTRAINT label_head_pkey PRIMARY KEY (asset_id, tag_id);


--
-- Name: label_observation label_observation_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_pkey PRIMARY KEY (asset_id, tag_id, id);


--
-- Name: label_operation label_operation_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_operation
    ADD CONSTRAINT label_operation_pkey PRIMARY KEY (owner_id, request_key);


--
-- Name: label_policy label_policy_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_policy
    ADD CONSTRAINT label_policy_pkey PRIMARY KEY (id);


--
-- Name: label_policy label_policy_version_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_policy
    ADD CONSTRAINT label_policy_version_key UNIQUE (version);


--
-- Name: label_producer label_producer_identity; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer
    ADD CONSTRAINT label_producer_identity UNIQUE (owner_id, kind_id, reference, version, origin);


--
-- Name: label_producer_kind label_producer_kind_name_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer_kind
    ADD CONSTRAINT label_producer_kind_name_key UNIQUE (name);


--
-- Name: label_producer_kind label_producer_kind_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer_kind
    ADD CONSTRAINT label_producer_kind_pkey PRIMARY KEY (id);


--
-- Name: label_producer label_producer_owner_id_id_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer
    ADD CONSTRAINT label_producer_owner_id_id_key UNIQUE (owner_id, id);


--
-- Name: label_producer label_producer_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer
    ADD CONSTRAINT label_producer_pkey PRIMARY KEY (id);


--
-- Name: label_target label_target_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_target
    ADD CONSTRAINT label_target_pkey PRIMARY KEY (owner_id, request_key, asset_id);


--
-- Name: library library_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.library
    ADD CONSTRAINT library_pkey PRIMARY KEY (singleton);


--
-- Name: media_current media_current_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.media_current
    ADD CONSTRAINT media_current_pkey PRIMARY KEY (asset_id);


--
-- Name: receipt receipt_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.receipt
    ADD CONSTRAINT receipt_pkey PRIMARY KEY (owner_id, request_key);


--
-- Name: schema_version schema_version_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.schema_version
    ADD CONSTRAINT schema_version_pkey PRIMARY KEY (version);


--
-- Name: tag tag_owner_id_id_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag
    ADD CONSTRAINT tag_owner_id_id_key UNIQUE (owner_id, id);


--
-- Name: tag tag_owner_id_normalized_name_key; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag
    ADD CONSTRAINT tag_owner_id_normalized_name_key UNIQUE (owner_id, normalized_name);


--
-- Name: tag tag_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag
    ADD CONSTRAINT tag_pkey PRIMARY KEY (id);


--
-- Name: tag_usage tag_usage_pkey; Type: CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag_usage
    ADD CONSTRAINT tag_usage_pkey PRIMARY KEY (tag_id);


--
-- Name: age_answer age_answer_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer
    ADD CONSTRAINT age_answer_pkey PRIMARY KEY (id);


--
-- Name: age_answer_retraction age_answer_retraction_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer_retraction
    ADD CONSTRAINT age_answer_retraction_pkey PRIMARY KEY (answer_id);


--
-- Name: age_question age_question_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question
    ADD CONSTRAINT age_question_pkey PRIMARY KEY (id);


--
-- Name: age_score_pass age_score_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_score_pass
    ADD CONSTRAINT age_score_pass_pkey PRIMARY KEY (post_id);


--
-- Name: age_state age_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_state
    ADD CONSTRAINT age_state_pkey PRIMARY KEY (post_id);


--
-- Name: age_tag age_tag_name_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_tag
    ADD CONSTRAINT age_tag_name_key UNIQUE (name);


--
-- Name: age_tag age_tag_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_tag
    ADD CONSTRAINT age_tag_pkey PRIMARY KEY (tag_id);


--
-- Name: age_tag_score age_tag_score_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_tag_score
    ADD CONSTRAINT age_tag_score_pkey PRIMARY KEY (post_id, tag_id);


--
-- Name: post_tag_audit audit_execution_receipt_hex; Type: CHECK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE public.post_tag_audit
    ADD CONSTRAINT audit_execution_receipt_hex CHECK ((execution_receipt_sha256 ~ '^[0-9a-f]{64}$'::text)) NOT VALID;


--
-- Name: censor_annotation censor_annotation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation
    ADD CONSTRAINT censor_annotation_pkey PRIMARY KEY (id);


--
-- Name: censor_pair censor_pair_censored_post_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair
    ADD CONSTRAINT censor_pair_censored_post_id_key UNIQUE (censored_post_id);


--
-- Name: censor_pair censor_pair_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair
    ADD CONSTRAINT censor_pair_pkey PRIMARY KEY (id);


--
-- Name: censor_pair_search censor_pair_search_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair_search
    ADD CONSTRAINT censor_pair_search_pkey PRIMARY KEY (post_id);


--
-- Name: censor_pair_search_scope censor_pair_search_scope_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair_search_scope
    ADD CONSTRAINT censor_pair_search_scope_pkey PRIMARY KEY (pool_id);


--
-- Name: censor_trained_post censor_trained_post_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_trained_post
    ADD CONSTRAINT censor_trained_post_pkey PRIMARY KEY (post_id);


--
-- Name: censor_twin_batch censor_twin_batch_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_twin_batch
    ADD CONSTRAINT censor_twin_batch_pkey PRIMARY KEY (batch);


--
-- Name: censor_twin_verdict censor_twin_verdict_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_twin_verdict
    ADD CONSTRAINT censor_twin_verdict_pkey PRIMARY KEY (batch, censored_post_id, uncensored_post_id);


--
-- Name: character_age_answer character_age_answer_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_answer
    ADD CONSTRAINT character_age_answer_pkey PRIMARY KEY (id);


--
-- Name: character_age_question character_age_question_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_question
    ADD CONSTRAINT character_age_question_pkey PRIMARY KEY (id);


--
-- Name: character_candidate_count character_candidate_count_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate_count
    ADD CONSTRAINT character_candidate_count_pkey PRIMARY KEY (tag_id);


--
-- Name: character_candidate_move character_candidate_move_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate_move
    ADD CONSTRAINT character_candidate_move_pkey PRIMARY KEY (id);


--
-- Name: character_candidate_move_undo character_candidate_move_undo_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate_move_undo
    ADD CONSTRAINT character_candidate_move_undo_pkey PRIMARY KEY (move_id);


--
-- Name: character_candidate character_candidate_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate
    ADD CONSTRAINT character_candidate_pkey PRIMARY KEY (post_id, tag_id);


--
-- Name: character_era character_era_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_era
    ADD CONSTRAINT character_era_pkey PRIMARY KEY (character_key);


--
-- Name: character_words_family character_words_family_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_words_family
    ADD CONSTRAINT character_words_family_pkey PRIMARY KEY (id);


--
-- Name: post_tag_audit ck_post_tag_audit_source; Type: CHECK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE public.post_tag_audit
    ADD CONSTRAINT ck_post_tag_audit_source CHECK (((source = ANY (ARRAY['auto_tag'::text, 'manual'::text])) OR (source ~~ 'bulk_lock:%'::text) OR (source ~~ 'bulk_remove:%'::text) OR (source ~~ 'pin_absent:%'::text) OR (source ~~ 'pin_clear:%'::text) OR (source ~~ 'source_declaration:%'::text))) NOT VALID;


--
-- Name: client_timing client_timing_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.client_timing
    ADD CONSTRAINT client_timing_pkey PRIMARY KEY (id);


--
-- Name: collection collection_kind_key_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.collection
    ADD CONSTRAINT collection_kind_key_key UNIQUE (kind, key);


--
-- Name: collection collection_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.collection
    ADD CONSTRAINT collection_pkey PRIMARY KEY (id);


--
-- Name: count_label_exempt_tag count_label_exempt_tag_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.count_label_exempt_tag
    ADD CONSTRAINT count_label_exempt_tag_pkey PRIMARY KEY (tag_id);


--
-- Name: dashboard_feedback dashboard_feedback_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.dashboard_feedback
    ADD CONSTRAINT dashboard_feedback_pkey PRIMARY KEY (id);


--
-- Name: dashboard_feedback dashboard_feedback_user_id_request_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.dashboard_feedback
    ADD CONSTRAINT dashboard_feedback_user_id_request_id_key UNIQUE (user_id, request_id);


--
-- Name: dashboard_stat dashboard_stat_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.dashboard_stat
    ADD CONSTRAINT dashboard_stat_pkey PRIMARY KEY (key);


--
-- Name: discord_channel_author discord_channel_author_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.discord_channel_author
    ADD CONSTRAINT discord_channel_author_pkey PRIMARY KEY (channel_id);


--
-- Name: tagger_worker_heartbeat heartbeat_execution_receipt_hex; Type: CHECK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE public.tagger_worker_heartbeat
    ADD CONSTRAINT heartbeat_execution_receipt_hex CHECK ((execution_receipt_sha256 ~ '^[0-9a-f]{64}$'::text)) NOT VALID;


--
-- Name: human_login_key human_login_key_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.human_login_key
    ADD CONSTRAINT human_login_key_pkey PRIMARY KEY (key_digest);


--
-- Name: observation human_observation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.observation
    ADD CONSTRAINT human_observation_pkey PRIMARY KEY (id);


--
-- Name: kura_alembic_version kura_alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_alembic_version
    ADD CONSTRAINT kura_alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: kura_character_lora kura_character_lora_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character_lora
    ADD CONSTRAINT kura_character_lora_pkey PRIMARY KEY (id);


--
-- Name: kura_character kura_character_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character
    ADD CONSTRAINT kura_character_pkey PRIMARY KEY (key);


--
-- Name: kura_node_document kura_node_document_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_document
    ADD CONSTRAINT kura_node_document_pkey PRIMARY KEY (key);


--
-- Name: kura_node kura_node_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node
    ADD CONSTRAINT kura_node_pkey PRIMARY KEY (machine);


--
-- Name: kura_node_role kura_node_role_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_role
    ADD CONSTRAINT kura_node_role_pkey PRIMARY KEY (machine, role);


--
-- Name: kura_node_setting_history kura_node_setting_history_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_setting_history
    ADD CONSTRAINT kura_node_setting_history_pkey PRIMARY KEY (id);


--
-- Name: kura_node_setting kura_node_setting_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_setting
    ADD CONSTRAINT kura_node_setting_pkey PRIMARY KEY (machine, key);


--
-- Name: kura_owner kura_owner_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_owner
    ADD CONSTRAINT kura_owner_pkey PRIMARY KEY (user_id);


--
-- Name: kura_signal_owner kura_signal_owner_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_signal_owner
    ADD CONSTRAINT kura_signal_owner_pkey PRIMARY KEY (prefix);


--
-- Name: kura_switch kura_switch_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_switch
    ADD CONSTRAINT kura_switch_pkey PRIMARY KEY (name);


--
-- Name: kura_task_cause kura_task_cause_label_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_cause
    ADD CONSTRAINT kura_task_cause_label_key UNIQUE (label);


--
-- Name: kura_task_cause kura_task_cause_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_cause
    ADD CONSTRAINT kura_task_cause_pkey PRIMARY KEY (key);


--
-- Name: kura_task_event kura_task_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_event
    ADD CONSTRAINT kura_task_event_pkey PRIMARY KEY (id);


--
-- Name: kura_task_owner_action kura_task_owner_action_order; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_owner_action
    ADD CONSTRAINT kura_task_owner_action_order UNIQUE (wait_id, ord);


--
-- Name: kura_task_owner_action kura_task_owner_action_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_owner_action
    ADD CONSTRAINT kura_task_owner_action_pkey PRIMARY KEY (id);


--
-- Name: kura_task kura_task_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task
    ADD CONSTRAINT kura_task_pkey PRIMARY KEY (id);


--
-- Name: kura_task_wait kura_task_wait_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_wait
    ADD CONSTRAINT kura_task_wait_pkey PRIMARY KEY (id);


--
-- Name: link_kind link_kind_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.link_kind
    ADD CONSTRAINT link_kind_pkey PRIMARY KEY (kind);


--
-- Name: lora_asset lora_asset_name_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_asset
    ADD CONSTRAINT lora_asset_name_key UNIQUE (name);


--
-- Name: lora_asset lora_asset_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_asset
    ADD CONSTRAINT lora_asset_pkey PRIMARY KEY (id);


--
-- Name: lora_caption lora_caption_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_caption
    ADD CONSTRAINT lora_caption_pkey PRIMARY KEY (sha256);


--
-- Name: lora_concept lora_concept_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_concept
    ADD CONSTRAINT lora_concept_pkey PRIMARY KEY (id);


--
-- Name: lora_deployment lora_deployment_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_deployment
    ADD CONSTRAINT lora_deployment_pkey PRIMARY KEY (id);


--
-- Name: lora_evaluation lora_evaluation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_evaluation
    ADD CONSTRAINT lora_evaluation_pkey PRIMARY KEY (id);


--
-- Name: lora_file_digest lora_file_digest_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_file_digest
    ADD CONSTRAINT lora_file_digest_pkey PRIMARY KEY (file_sha256);


--
-- Name: lora_gate lora_gate_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_gate
    ADD CONSTRAINT lora_gate_pkey PRIMARY KEY (id);


--
-- Name: lora_generation lora_generation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation
    ADD CONSTRAINT lora_generation_pkey PRIMARY KEY (id);


--
-- Name: lora_judgment lora_judgment_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_judgment
    ADD CONSTRAINT lora_judgment_pkey PRIMARY KEY (id);


--
-- Name: lora_policy lora_policy_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_policy
    ADD CONSTRAINT lora_policy_pkey PRIMARY KEY (version);


--
-- Name: lora_post lora_post_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_post
    ADD CONSTRAINT lora_post_pkey PRIMARY KEY (id);


--
-- Name: lora_recipe lora_recipe_asset_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe
    ADD CONSTRAINT lora_recipe_asset_id_key UNIQUE (asset_id);


--
-- Name: lora_recipe lora_recipe_family_version_label_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe
    ADD CONSTRAINT lora_recipe_family_version_label_key UNIQUE (family, version_label);


--
-- Name: lora_recipe lora_recipe_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe
    ADD CONSTRAINT lora_recipe_pkey PRIMARY KEY (id);


--
-- Name: lora_run_metric lora_run_metric_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_run_metric
    ADD CONSTRAINT lora_run_metric_pkey PRIMARY KEY (run_id, step);


--
-- Name: lora_scope_stat lora_scope_stat_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_scope_stat
    ADD CONSTRAINT lora_scope_stat_pkey PRIMARY KEY (scope_kind, scope_key);


--
-- Name: lora_teacher_member lora_teacher_member_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_member
    ADD CONSTRAINT lora_teacher_member_pkey PRIMARY KEY (id);


--
-- Name: lora_teacher_set lora_teacher_set_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set
    ADD CONSTRAINT lora_teacher_set_pkey PRIMARY KEY (id);


--
-- Name: lora_teacher_set lora_teacher_set_sha256_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set
    ADD CONSTRAINT lora_teacher_set_sha256_key UNIQUE (sha256);


--
-- Name: lora_training_run lora_training_run_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_training_run
    ADD CONSTRAINT lora_training_run_pkey PRIMARY KEY (id);


--
-- Name: pool_category_gap_pass pool_category_gap_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_category_gap_pass
    ADD CONSTRAINT pool_category_gap_pass_pkey PRIMARY KEY (id);


--
-- Name: pool_category_gap pool_category_gap_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_category_gap
    ADD CONSTRAINT pool_category_gap_pkey PRIMARY KEY (category_id, pool_id);


--
-- Name: pool_category pool_category_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_category
    ADD CONSTRAINT pool_category_pkey PRIMARY KEY (id);


--
-- Name: pool_name pool_name_name_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_name
    ADD CONSTRAINT pool_name_name_key UNIQUE (name);


--
-- Name: pool_name pool_name_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_name
    ADD CONSTRAINT pool_name_pkey PRIMARY KEY (pool_name_id);


--
-- Name: pool pool_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool
    ADD CONSTRAINT pool_pkey PRIMARY KEY (id);


--
-- Name: pool_post pool_post_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_post
    ADD CONSTRAINT pool_post_pkey PRIMARY KEY (pool_id, post_id);


--
-- Name: pool_state pool_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_state
    ADD CONSTRAINT pool_state_pkey PRIMARY KEY (pool_id);


--
-- Name: pool_url pool_url_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_url
    ADD CONSTRAINT pool_url_pkey PRIMARY KEY (pool_id, url);


--
-- Name: pool_url pool_url_url_unique; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_url
    ADD CONSTRAINT pool_url_url_unique UNIQUE (url);


--
-- Name: post_archive post_archive_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_archive
    ADD CONSTRAINT post_archive_pkey PRIMARY KEY (post_id);


--
-- Name: post_category_count_category post_category_count_category_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_category_count_category
    ADD CONSTRAINT post_category_count_category_pkey PRIMARY KEY (category_id);


--
-- Name: post_category_count post_category_count_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_category_count
    ADD CONSTRAINT post_category_count_pkey PRIMARY KEY (post_id, category_id);


--
-- Name: post_censor_review post_censor_review_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_censor_review
    ADD CONSTRAINT post_censor_review_pkey PRIMARY KEY (id);


--
-- Name: post_category_count_pass post_character_count_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_category_count_pass
    ADD CONSTRAINT post_character_count_pass_pkey PRIMARY KEY (id);


--
-- Name: post_character_count_0247 post_character_count_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_character_count_0247
    ADD CONSTRAINT post_character_count_pkey PRIMARY KEY (post_id);


--
-- Name: post_collection post_collection_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_collection
    ADD CONSTRAINT post_collection_pkey PRIMARY KEY (post_id, collection_id);


--
-- Name: post_favorite post_favorite_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_favorite
    ADD CONSTRAINT post_favorite_pkey PRIMARY KEY (post_id, user_id);


--
-- Name: post_generation post_generation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_generation
    ADD CONSTRAINT post_generation_pkey PRIMARY KEY (post_id);


--
-- Name: post_learning_exclusion post_learning_exclusion_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_learning_exclusion
    ADD CONSTRAINT post_learning_exclusion_pkey PRIMARY KEY (post_id);


--
-- Name: post_link post_link_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_link
    ADD CONSTRAINT post_link_pkey PRIMARY KEY (post_id, kind, key);


--
-- Name: post_listing post_listing_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_listing
    ADD CONSTRAINT post_listing_pkey PRIMARY KEY (post_id) INCLUDE (file_size);


--
-- Name: post_original_problem post_original_problem_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_original_problem
    ADD CONSTRAINT post_original_problem_pkey PRIMARY KEY (post_id);


--
-- Name: post post_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post
    ADD CONSTRAINT post_pkey PRIMARY KEY (id);


--
-- Name: post_rendition post_rendition_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_rendition
    ADD CONSTRAINT post_rendition_pkey PRIMARY KEY (post_id, kind);


--
-- Name: post_source_declaration post_source_declaration_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_source_declaration
    ADD CONSTRAINT post_source_declaration_pkey PRIMARY KEY (id);


--
-- Name: post_tag_audit post_tag_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_audit
    ADD CONSTRAINT post_tag_audit_pkey PRIMARY KEY (id);


--
-- Name: post_tag post_tag_origin_known; Type: CHECK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE public.post_tag
    ADD CONSTRAINT post_tag_origin_known CHECK (((origin = ANY (ARRAY['human'::text, 'tagger'::text, 'source_author'::text, 'source_declaration'::text, 'unknown'::text])) AND ((origin_unit IS NULL) OR (origin_unit = ANY (ARRAY['page'::text, 'work'::text]))))) NOT VALID;


--
-- Name: post_tag_pin_machine post_tag_pin_machine_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_pin_machine
    ADD CONSTRAINT post_tag_pin_machine_pkey PRIMARY KEY (post_id, tag_id);


--
-- Name: post_tag_pin post_tag_pin_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_pin
    ADD CONSTRAINT post_tag_pin_pkey PRIMARY KEY (post_id, tag_id);


--
-- Name: post_tag post_tag_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag
    ADD CONSTRAINT post_tag_pkey PRIMARY KEY (post_id, tag_id);


--
-- Name: post_tagging_work post_tagging_work_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.post_tagging_work
    ADD CONSTRAINT post_tagging_work_pkey PRIMARY KEY (post_id);


--
-- Name: post_variant post_variant_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_variant
    ADD CONSTRAINT post_variant_pkey PRIMARY KEY (id);


--
-- Name: post_work_dirty post_work_dirty_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_work_dirty
    ADD CONSTRAINT post_work_dirty_pkey PRIMARY KEY (post_id);


--
-- Name: post_work post_work_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_work
    ADD CONSTRAINT post_work_pkey PRIMARY KEY (post_id);


--
-- Name: rendition_object rendition_object_mime_check; Type: CHECK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE public.rendition_object
    ADD CONSTRAINT rendition_object_mime_check CHECK ((mime = ANY (ARRAY['image/webp'::text, 'image/jpeg'::text, 'image/png'::text, 'image/gif'::text, 'video/mp4'::text]))) NOT VALID;


--
-- Name: rendition_object rendition_object_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.rendition_object
    ADD CONSTRAINT rendition_object_pkey PRIMARY KEY (sha256);


--
-- Name: ruling ruling_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling
    ADD CONSTRAINT ruling_pkey PRIMARY KEY (id);


--
-- Name: ruling_topic ruling_topic_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling_topic
    ADD CONSTRAINT ruling_topic_pkey PRIMARY KEY (topic);


--
-- Name: similar_cluster_dirty similar_cluster_dirty_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.similar_cluster_dirty
    ADD CONSTRAINT similar_cluster_dirty_pkey PRIMARY KEY (perceptual_hash);


--
-- Name: similar_cluster_pass similar_cluster_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.similar_cluster_pass
    ADD CONSTRAINT similar_cluster_pass_pkey PRIMARY KEY (id);


--
-- Name: similar_cluster similar_cluster_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.similar_cluster
    ADD CONSTRAINT similar_cluster_pkey PRIMARY KEY (perceptual_hash);


--
-- Name: tag_category tag_category_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_category
    ADD CONSTRAINT tag_category_pkey PRIMARY KEY (id);


--
-- Name: tag_description_event tag_description_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_description_event
    ADD CONSTRAINT tag_description_event_pkey PRIMARY KEY (id);


--
-- Name: tag_group_event tag_group_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_event
    ADD CONSTRAINT tag_group_event_pkey PRIMARY KEY (id);


--
-- Name: tag_group_member tag_group_member_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_member
    ADD CONSTRAINT tag_group_member_pkey PRIMARY KEY (group_name, tag_id);


--
-- Name: tag_group tag_group_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group
    ADD CONSTRAINT tag_group_pkey PRIMARY KEY (name);


--
-- Name: tag_implication tag_implication_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_implication
    ADD CONSTRAINT tag_implication_pkey PRIMARY KEY (parent_id, child_id);


--
-- Name: tag_link tag_link_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_link
    ADD CONSTRAINT tag_link_pkey PRIMARY KEY (id);


--
-- Name: tag_localization tag_localization_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_localization
    ADD CONSTRAINT tag_localization_pkey PRIMARY KEY (tag_id, locale);


--
-- Name: tag_merge_identity tag_merge_identity_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_merge_identity
    ADD CONSTRAINT tag_merge_identity_pkey PRIMARY KEY (source_id);


--
-- Name: tag_name tag_name_name_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_name
    ADD CONSTRAINT tag_name_name_key UNIQUE (name);


--
-- Name: tag_name tag_name_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_name
    ADD CONSTRAINT tag_name_pkey PRIMARY KEY (tag_name_id);


--
-- Name: tag_pin_count tag_pin_count_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_pin_count
    ADD CONSTRAINT tag_pin_count_pkey PRIMARY KEY (tag_id);


--
-- Name: tag_pin_inventory tag_pin_inventory_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_pin_inventory
    ADD CONSTRAINT tag_pin_inventory_pkey PRIMARY KEY (id);


--
-- Name: tag tag_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag
    ADD CONSTRAINT tag_pkey PRIMARY KEY (id);


--
-- Name: tag_policy_current tag_policy_current_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy_current
    ADD CONSTRAINT tag_policy_current_pkey PRIMARY KEY (tag_id);


--
-- Name: tag_policy_event tag_policy_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy_event
    ADD CONSTRAINT tag_policy_event_pkey PRIMARY KEY (id);


--
-- Name: tag_policy_name_rule tag_policy_name_rule_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy_name_rule
    ADD CONSTRAINT tag_policy_name_rule_pkey PRIMARY KEY (name);


--
-- Name: tag_policy tag_policy_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy
    ADD CONSTRAINT tag_policy_pkey PRIMARY KEY (tag_id);


--
-- Name: tag_quarantine tag_quarantine_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_quarantine
    ADD CONSTRAINT tag_quarantine_pkey PRIMARY KEY (id);


--
-- Name: tag_quarantine tag_quarantine_tag_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_quarantine
    ADD CONSTRAINT tag_quarantine_tag_id_key UNIQUE (tag_id);


--
-- Name: tag_relation tag_relation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_relation
    ADD CONSTRAINT tag_relation_pkey PRIMARY KEY (a_tag_id, b_tag_id);


--
-- Name: tag_representative_pass tag_representative_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_representative_pass
    ADD CONSTRAINT tag_representative_pass_pkey PRIMARY KEY (id);


--
-- Name: tag_representative tag_representative_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_representative
    ADD CONSTRAINT tag_representative_pkey PRIMARY KEY (tag_id);


--
-- Name: tag_docs_source tag_docs_source_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_docs_source
    ADD CONSTRAINT tag_docs_source_pkey PRIMARY KEY (tag_id);


--
-- Name: tagger_allowed_executor tagger_allowed_executor_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_allowed_executor
    ADD CONSTRAINT tagger_allowed_executor_pkey PRIMARY KEY (db_role, scope);


--
-- Name: tagger_artifact tagger_artifact_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_artifact
    ADD CONSTRAINT tagger_artifact_pkey PRIMARY KEY (content_sha256);


--
-- Name: tagger_auto_exclude_pool_event tagger_auto_exclude_pool_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_auto_exclude_pool_event
    ADD CONSTRAINT tagger_auto_exclude_pool_event_pkey PRIMARY KEY (id);


--
-- Name: tagger_auto_exclude_pool tagger_auto_exclude_pool_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_auto_exclude_pool
    ADD CONSTRAINT tagger_auto_exclude_pool_pkey PRIMARY KEY (pool_id);


--
-- Name: tagger_candidate_disposition tagger_candidate_disposition_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_disposition
    ADD CONSTRAINT tagger_candidate_disposition_pkey PRIMARY KEY (seq);


--
-- Name: tagger_candidate_evaluation tagger_candidate_evaluation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_candidate_evaluation
    ADD CONSTRAINT tagger_candidate_evaluation_pkey PRIMARY KEY (receipt_sha256);


--
-- Name: tagger_candidate_event tagger_candidate_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_event
    ADD CONSTRAINT tagger_candidate_event_pkey PRIMARY KEY (seq);


--
-- Name: tagger_candidate_state_event tagger_candidate_state_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_state_event
    ADD CONSTRAINT tagger_candidate_state_event_pkey PRIMARY KEY (id);


--
-- Name: tagger_candidate_state_pass tagger_candidate_state_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_state_pass
    ADD CONSTRAINT tagger_candidate_state_pass_pkey PRIMARY KEY (id);


--
-- Name: tagger_candidate_state tagger_candidate_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_state
    ADD CONSTRAINT tagger_candidate_state_pkey PRIMARY KEY (tag);


--
-- Name: tagger_config tagger_config_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_config
    ADD CONSTRAINT tagger_config_pkey PRIMARY KEY (key);


--
-- Name: tagger_content_head_execution tagger_content_head_execution_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_content_head_execution
    ADD CONSTRAINT tagger_content_head_execution_pkey PRIMARY KEY (receipt_sha256, worker_id, tag, artifact_sha256, threshold, apply_mode, policy_epoch);


--
-- Name: tagger_evaluation_audit tagger_evaluation_audit_audit_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_evaluation_audit
    ADD CONSTRAINT tagger_evaluation_audit_audit_id_key UNIQUE (audit_id);


--
-- Name: tagger_evaluation_audit tagger_evaluation_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_evaluation_audit
    ADD CONSTRAINT tagger_evaluation_audit_pkey PRIMARY KEY (event_id);


--
-- Name: tagger_execution_receipt tagger_execution_receipt_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_execution_receipt
    ADD CONSTRAINT tagger_execution_receipt_pkey PRIMARY KEY (receipt_sha256);


--
-- Name: tagger_expected_worker tagger_expected_worker_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_expected_worker
    ADD CONSTRAINT tagger_expected_worker_pkey PRIMARY KEY (host, profile);


--
-- Name: tagger_found_error tagger_found_error_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_found_error
    ADD CONSTRAINT tagger_found_error_pkey PRIMARY KEY (id);


--
-- Name: tagger_gt_label tagger_gt_label_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label
    ADD CONSTRAINT tagger_gt_label_pkey PRIMARY KEY (id);


--
-- Name: tagger_gt_label tagger_gt_label_tag_id_post_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label
    ADD CONSTRAINT tagger_gt_label_tag_id_post_id_key UNIQUE (tag_id, post_id);


--
-- Name: tagger_gt_tag_state tagger_gt_tag_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_tag_state
    ADD CONSTRAINT tagger_gt_tag_state_pkey PRIMARY KEY (tag_id);


--
-- Name: tagger_gt_withheld tagger_gt_withheld_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_withheld
    ADD CONSTRAINT tagger_gt_withheld_pkey PRIMARY KEY (tag_id, post_id);


--
-- Name: tagger_head_candidate tagger_head_candidate_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_candidate
    ADD CONSTRAINT tagger_head_candidate_pkey PRIMARY KEY (id);


--
-- Name: tagger_head_policy tagger_head_policy_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_policy
    ADD CONSTRAINT tagger_head_policy_pkey PRIMARY KEY (tag_id, patch_version);


--
-- Name: tagger_hold_rule tagger_hold_rule_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_hold_rule
    ADD CONSTRAINT tagger_hold_rule_pkey PRIMARY KEY (reason_class);


--
-- Name: tagger_human_review_event tagger_human_review_event_actor_id_request_id_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_human_review_event
    ADD CONSTRAINT tagger_human_review_event_actor_id_request_id_key UNIQUE (actor_id, request_id);


--
-- Name: tagger_human_review_event tagger_human_review_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_human_review_event
    ADD CONSTRAINT tagger_human_review_event_pkey PRIMARY KEY (id);


--
-- Name: tagger_learning_execution_event tagger_learning_execution_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_execution_event
    ADD CONSTRAINT tagger_learning_execution_event_pkey PRIMARY KEY (event_id, revision);


--
-- Name: tagger_learning_execution tagger_learning_execution_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_execution
    ADD CONSTRAINT tagger_learning_execution_pkey PRIMARY KEY (event_id);


--
-- Name: tagger_learning_forgiveness tagger_learning_forgiveness_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_forgiveness
    ADD CONSTRAINT tagger_learning_forgiveness_pkey PRIMARY KEY (event_id, revision);


--
-- Name: tagger_lifecycle_event tagger_lifecycle_event_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_event
    ADD CONSTRAINT tagger_lifecycle_event_pkey PRIMARY KEY (id);


--
-- Name: tagger_lifecycle_lock tagger_lifecycle_lock_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_lock
    ADD CONSTRAINT tagger_lifecycle_lock_pkey PRIMARY KEY (scope);


--
-- Name: tagger_measurement_anchor tagger_measurement_anchor_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_measurement_anchor
    ADD CONSTRAINT tagger_measurement_anchor_pkey PRIMARY KEY (measurement_sha256);


--
-- Name: tagger_measurement_evidence tagger_measurement_evidence_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_measurement_evidence
    ADD CONSTRAINT tagger_measurement_evidence_pkey PRIMARY KEY (receipt_sha256);


--
-- Name: tagger_node_head tagger_node_head_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_node_head
    ADD CONSTRAINT tagger_node_head_pkey PRIMARY KEY (host, tag_id);


--
-- Name: tagger_node_state tagger_node_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_node_state
    ADD CONSTRAINT tagger_node_state_pkey PRIMARY KEY (host);


--
-- Name: tagger_operation tagger_operation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_operation
    ADD CONSTRAINT tagger_operation_pkey PRIMARY KEY (idempotency_key);


--
-- Name: tagger_operation tagger_operation_scope_target_id_operation_type_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_operation
    ADD CONSTRAINT tagger_operation_scope_target_id_operation_type_key UNIQUE (scope, target_id, operation_type);


--
-- Name: tagger_patch tagger_patch_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_patch
    ADD CONSTRAINT tagger_patch_pkey PRIMARY KEY (id);


--
-- Name: tagger_producer_threshold tagger_producer_threshold_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_producer_threshold
    ADD CONSTRAINT tagger_producer_threshold_pkey PRIMARY KEY (producer, category);


--
-- Name: tagger_qualification_evidence tagger_qualification_evidence_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_qualification_evidence
    ADD CONSTRAINT tagger_qualification_evidence_pkey PRIMARY KEY (receipt_sha256);


--
-- Name: tagger_reconciler_state tagger_reconciler_state_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_reconciler_state
    ADD CONSTRAINT tagger_reconciler_state_pkey PRIMARY KEY (id);


--
-- Name: tagger_registration_request tagger_registration_request_measurement_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_registration_request
    ADD CONSTRAINT tagger_registration_request_measurement_key UNIQUE (tag_id, artifact_sha256, lifecycle_event_id);


--
-- Name: tagger_registration_request tagger_registration_request_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_registration_request
    ADD CONSTRAINT tagger_registration_request_pkey PRIMARY KEY (id);


--
-- Name: tagger_release_active tagger_release_active_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_active
    ADD CONSTRAINT tagger_release_active_pkey PRIMARY KEY (id);


--
-- Name: tagger_release_admissibility tagger_release_admissibility_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_admissibility
    ADD CONSTRAINT tagger_release_admissibility_pkey PRIMARY KEY (seq);


--
-- Name: tagger_release_component tagger_release_component_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_component
    ADD CONSTRAINT tagger_release_component_pkey PRIMARY KEY (release_digest, role, ordinal);


--
-- Name: tagger_release_manifest tagger_release_manifest_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_manifest
    ADD CONSTRAINT tagger_release_manifest_pkey PRIMARY KEY (release_digest);


--
-- Name: tagger_release tagger_release_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release
    ADD CONSTRAINT tagger_release_pkey PRIMARY KEY (id);


--
-- Name: tagger_review_catalog_receipt tagger_review_catalog_receipt_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_catalog_receipt
    ADD CONSTRAINT tagger_review_catalog_receipt_pkey PRIMARY KEY (revision);


--
-- Name: tagger_review_cohort tagger_review_cohort_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_cohort
    ADD CONSTRAINT tagger_review_cohort_pkey PRIMARY KEY (snapshot_sha256);


--
-- Name: tagger_review_lora_origin tagger_review_lora_origin_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_lora_origin
    ADD CONSTRAINT tagger_review_lora_origin_pkey PRIMARY KEY (queue_sha256);


--
-- Name: tagger_review_member_answer tagger_review_member_answer_event_id_key; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_member_answer
    ADD CONSTRAINT tagger_review_member_answer_event_id_key UNIQUE (event_id);


--
-- Name: tagger_review_member_answer tagger_review_member_answer_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_member_answer
    ADD CONSTRAINT tagger_review_member_answer_pkey PRIMARY KEY (queue_sha256, post_id);


--
-- Name: tagger_review_registry_activation tagger_review_registry_activation_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_registry_activation
    ADD CONSTRAINT tagger_review_registry_activation_pkey PRIMARY KEY (singleton);


--
-- Name: tagger_review_set_completion tagger_review_set_completion_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_review_set_completion
    ADD CONSTRAINT tagger_review_set_completion_pkey PRIMARY KEY (queue_sha256);


--
-- Name: tagger_review_set_member tagger_review_set_member_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set_member
    ADD CONSTRAINT tagger_review_set_member_pkey PRIMARY KEY (queue_sha256, post_id);


--
-- Name: tagger_review_set_member tagger_review_set_member_queue_sha256_ordinal_key; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set_member
    ADD CONSTRAINT tagger_review_set_member_queue_sha256_ordinal_key UNIQUE (queue_sha256, ordinal);


--
-- Name: tagger_review_set tagger_review_set_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set
    ADD CONSTRAINT tagger_review_set_pkey PRIMARY KEY (queue_sha256);


--
-- Name: tagger_review_set_progress tagger_review_set_progress_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_review_set_progress
    ADD CONSTRAINT tagger_review_set_progress_pkey PRIMARY KEY (queue_sha256);


--
-- Name: tagger_review_set_retirement tagger_review_set_retirement_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set_retirement
    ADD CONSTRAINT tagger_review_set_retirement_pkey PRIMARY KEY (queue_sha256);


--
-- Name: tagger_stage tagger_stage_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage
    ADD CONSTRAINT tagger_stage_pkey PRIMARY KEY (stage);


--
-- Name: tagger_stage tagger_stage_rank_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage
    ADD CONSTRAINT tagger_stage_rank_key UNIQUE (rank);


--
-- Name: tagger_stage_transition tagger_stage_transition_from_stage_to_stage_key; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage_transition
    ADD CONSTRAINT tagger_stage_transition_from_stage_to_stage_key UNIQUE (from_stage, to_stage);


--
-- Name: tagger_stage_transition tagger_stage_transition_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage_transition
    ADD CONSTRAINT tagger_stage_transition_pkey PRIMARY KEY (id);


--
-- Name: tagger_sweep_run tagger_sweep_run_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_sweep_run
    ADD CONSTRAINT tagger_sweep_run_pkey PRIMARY KEY (id);


--
-- Name: tagger_tag_condition tagger_tag_condition_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_condition
    ADD CONSTRAINT tagger_tag_condition_pkey PRIMARY KEY (name);


--
-- Name: tagger_tag_exclusion tagger_tag_exclusion_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_exclusion
    ADD CONSTRAINT tagger_tag_exclusion_pkey PRIMARY KEY (tag_a_id, tag_b_id);


--
-- Name: tagger_tag_rule tagger_tag_rule_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_rule
    ADD CONSTRAINT tagger_tag_rule_pkey PRIMARY KEY (producer, tag_id);


--
-- Name: tagger_tag_source tagger_tag_source_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_tag_source
    ADD CONSTRAINT tagger_tag_source_pkey PRIMARY KEY (seq);


--
-- Name: tagger_worker_heartbeat tagger_worker_heartbeat_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_worker_heartbeat
    ADD CONSTRAINT tagger_worker_heartbeat_pkey PRIMARY KEY (worker_id);


--
-- Name: tagging_priority tagging_priority_pkey; Type: CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagging_priority
    ADD CONSTRAINT tagging_priority_pkey PRIMARY KEY (id);


--
-- Name: censor_annotation uq_censor_annotation_mutation; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation
    ADD CONSTRAINT uq_censor_annotation_mutation UNIQUE (client_mutation_uuid);


--
-- Name: post_censor_review uq_post_censor_review_post; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_censor_review
    ADD CONSTRAINT uq_post_censor_review_post UNIQUE (post_id);


--
-- Name: post_variant uq_post_variant_post_kind; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_variant
    ADD CONSTRAINT uq_post_variant_post_kind UNIQUE (post_id, kind);


--
-- Name: tag_link uq_tag_link_tag_url; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_link
    ADD CONSTRAINT uq_tag_link_tag_url UNIQUE (tag_id, url);


--
-- Name: tag_pin_inventory uq_tag_pin_inventory_post_tag_source; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_pin_inventory
    ADD CONSTRAINT uq_tag_pin_inventory_post_tag_source UNIQUE (post_id, tag, source);


--
-- Name: user uq_user_name; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public."user"
    ADD CONSTRAINT uq_user_name UNIQUE (name);


--
-- Name: user user_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public."user"
    ADD CONSTRAINT user_pkey PRIMARY KEY (id);


--
-- Name: user_token user_token_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.user_token
    ADD CONSTRAINT user_token_pkey PRIMARY KEY (id);


--
-- Name: lora_post ux_lora_post; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_post
    ADD CONSTRAINT ux_lora_post UNIQUE (lora_id, post_id);


--
-- Name: tagger_patch ux_tagger_patch_tag_id_version; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_patch
    ADD CONSTRAINT ux_tagger_patch_tag_id_version UNIQUE (tag_id, version);


--
-- Name: tagger_release ux_tagger_release_identity; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release
    ADD CONSTRAINT ux_tagger_release_identity UNIQUE (commit_sha, patch_set_digest, model_sha256);


--
-- Name: work_pass work_pass_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.work_pass
    ADD CONSTRAINT work_pass_pkey PRIMARY KEY (id);


--
-- Name: work work_pkey; Type: CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.work
    ADD CONSTRAINT work_pkey PRIMARY KEY (id);


--
-- Name: claim_by_actor; Type: INDEX; Schema: claim_storage; Owner: kura
--

CREATE INDEX claim_by_actor ON claim_storage.claim USING btree (post_id, actor_key);


--
-- Name: entry_asset_collection; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX entry_asset_collection ON collector_next.collection_entry USING btree (asset_id, collection_id, "position");


--
-- Name: import_operation_owner_recent; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX import_operation_owner_recent ON collector_next.import_operation USING btree (owner_id, created_at DESC, request_key DESC);


--
-- Name: label_history_asset; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX label_history_asset ON collector_next.label_observation USING btree (owner_id, asset_id, id DESC);


--
-- Name: label_history_operation; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX label_history_operation ON collector_next.label_observation USING btree (owner_id, request_key);


--
-- Name: label_positive_asset; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX label_positive_asset ON collector_next.label_head USING btree (owner_id, asset_id, tag_id) WHERE present;


--
-- Name: label_positive_search; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX label_positive_search ON collector_next.label_head USING btree (owner_id, tag_id, asset_id DESC) WHERE present;


--
-- Name: media_image_cursor; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX media_image_cursor ON collector_next.media_current USING btree (owner_id, asset_id DESC) WHERE (media_type ~~ 'image/%'::text);


--
-- Name: media_owner_cursor; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX media_owner_cursor ON collector_next.media_current USING btree (owner_id, asset_id DESC);


--
-- Name: media_video_cursor; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX media_video_cursor ON collector_next.media_current USING btree (owner_id, asset_id DESC) WHERE (media_type ~~ 'video/%'::text);


--
-- Name: receipt_entry_once; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE UNIQUE INDEX receipt_entry_once ON collector_next.receipt USING btree (entry_id) WHERE (entry_id IS NOT NULL);


--
-- Name: tag_owner_cursor; Type: INDEX; Schema: collector_next; Owner: kura
--

CREATE INDEX tag_owner_cursor ON collector_next.tag USING btree (owner_id, id DESC);


--
-- Name: age_answer_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX age_answer_post ON public.age_answer USING btree (post_id, answered_at DESC);


--
-- Name: age_question_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX age_question_post ON public.age_question USING btree (post_id);


--
-- Name: age_state_excluded; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX age_state_excluded ON public.age_state USING btree (post_id) WHERE (state <> 'not_child'::text);


--
-- Name: age_tag_score_margin; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX age_tag_score_margin ON public.age_tag_score USING btree (tag_id, abs((score - threshold)));


--
-- Name: censor_pair_confirmed_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX censor_pair_confirmed_idx ON public.censor_pair USING btree (confirmed);


--
-- Name: censor_pair_unc_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX censor_pair_unc_idx ON public.censor_pair USING btree (uncensored_post_id);


--
-- Name: character_age_answer_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_age_answer_key ON public.character_age_answer USING btree (character_key, answered_at DESC, id DESC);


--
-- Name: character_age_question_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_age_question_key ON public.character_age_question USING btree (character_key);


--
-- Name: character_candidate_by_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_candidate_by_tag ON public.character_candidate USING btree (tag_id, score DESC NULLS LAST, post_id);


--
-- Name: character_candidate_move_batch; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_candidate_move_batch ON public.character_candidate_move USING btree (batch, id);


--
-- Name: character_candidate_move_post_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_candidate_move_post_tag ON public.character_candidate_move USING btree (post_id, tag_id);


--
-- Name: character_words_family_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX character_words_family_key ON public.character_words_family USING btree (character_key, family, recorded_at DESC, id DESC);


--
-- Name: cps_status_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX cps_status_idx ON public.censor_pair_search USING btree (status);


--
-- Name: dashboard_feedback_recent; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX dashboard_feedback_recent ON public.dashboard_feedback USING btree (id DESC) WHERE (deleted_at IS NULL);


--
-- Name: human_login_key_user; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX human_login_key_user ON public.human_login_key USING btree (user_id);


--
-- Name: human_observation_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX human_observation_post ON public.observation USING btree (post_id);


--
-- Name: human_observation_retracts; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX human_observation_retracts ON public.observation USING btree (retracts_id) WHERE (retracts_id IS NOT NULL);


--
-- Name: human_observation_source_once; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX human_observation_source_once ON public.observation USING btree (source_ref) WHERE (source_ref IS NOT NULL);


--
-- Name: ix_censor_annotation_live; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_censor_annotation_live ON public.censor_annotation USING btree (post_id) WHERE (deleted_at IS NULL);


--
-- Name: ix_censor_annotation_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_censor_annotation_post_id ON public.censor_annotation USING btree (post_id);


--
-- Name: ix_censor_twin_verdict_censored_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_censor_twin_verdict_censored_post_id ON public.censor_twin_verdict USING btree (censored_post_id);


--
-- Name: ix_censor_twin_verdict_uncensored_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_censor_twin_verdict_uncensored_post_id ON public.censor_twin_verdict USING btree (uncensored_post_id);


--
-- Name: ix_client_timing_at; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_client_timing_at ON public.client_timing USING btree (at);


--
-- Name: ix_client_timing_screen_at; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_client_timing_screen_at ON public.client_timing USING btree (screen, at);


--
-- Name: ix_lora_asset_status; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_asset_status ON public.lora_asset USING btree (status);


--
-- Name: ix_lora_concept_lora; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_concept_lora ON public.lora_concept USING btree (lora_id);


--
-- Name: ix_lora_post_concept; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_post_concept ON public.lora_post USING btree (concept_id);


--
-- Name: ix_lora_post_lora; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_post_lora ON public.lora_post USING btree (lora_id);


--
-- Name: ix_lora_post_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_post_post ON public.lora_post USING btree (post_id);


--
-- Name: ix_lora_training_run_asset; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_training_run_asset ON public.lora_training_run USING btree (asset_id);


--
-- Name: ix_lora_training_run_state; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_lora_training_run_state ON public.lora_training_run USING btree (state);


--
-- Name: ix_pool_cover_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_cover_post_id ON public.pool USING btree (cover_post_id) WHERE (cover_post_id IS NOT NULL);


--
-- Name: ix_pool_name_ord; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_name_ord ON public.pool_name USING btree (ord);


--
-- Name: ix_pool_post_ord; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_post_ord ON public.pool_post USING btree (ord);


--
-- Name: ix_pool_post_pool_ord; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_post_pool_ord ON public.pool_post USING btree (pool_id, ord);


--
-- Name: ix_pool_post_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_post_post_id ON public.pool_post USING btree (post_id);


--
-- Name: ix_pool_url_pool_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_url_pool_id ON public.pool_url USING btree (pool_id);


--
-- Name: ix_pool_verify_status; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_pool_verify_status ON public.pool USING btree (verify_status) WHERE (verify_status IS NOT NULL);


--
-- Name: ix_post_category_count_category; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_category_count_category ON public.post_category_count USING btree (category_id, post_id);


--
-- Name: ix_post_censor_review_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_censor_review_post_id ON public.post_censor_review USING btree (post_id);


--
-- Name: ix_post_checksum; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_checksum ON public.post USING btree (checksum);


--
-- Name: ix_post_checksum_md5; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_checksum_md5 ON public.post USING btree (checksum_md5);


--
-- Name: ix_post_collection_collection; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_collection_collection ON public.post_collection USING btree (collection_id);


--
-- Name: ix_post_creation_at_utc; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_creation_at_utc ON public.post USING btree (((creation_time AT TIME ZONE 'UTC'::text)));


--
-- Name: ix_post_creation_time; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_creation_time ON public.post USING btree (creation_time);


--
-- Name: ix_post_duplicate_of; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_duplicate_of ON public.post USING btree (duplicate_of) WHERE (duplicate_of IS NOT NULL);


--
-- Name: ix_post_favorite_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_favorite_post_id ON public.post_favorite USING btree (post_id);


--
-- Name: ix_post_favorite_user_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_favorite_user_id ON public.post_favorite USING btree (user_id);


--
-- Name: ix_post_link_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_link_key ON public.post_link USING btree (kind, key);


--
-- Name: ix_post_listing_safe; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_listing_safe ON public.post_listing USING btree (post_id) INCLUDE (file_size) WHERE ((safety)::text = 'safe'::text);


--
-- Name: ix_post_listing_visible; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_listing_visible ON public.post_listing USING btree (post_id) INCLUDE (file_size) WHERE ((NOT hidden_only) AND (NOT hidden_by_tag) AND (NOT archived));


--
-- Name: ix_post_listing_visible_safe; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_listing_visible_safe ON public.post_listing USING btree (post_id) INCLUDE (file_size) WHERE ((NOT hidden_only) AND (NOT hidden_by_tag) AND (NOT archived) AND ((safety)::text = 'safe'::text));


--
-- Name: ix_post_needs_fingerprint; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_needs_fingerprint ON public.post USING btree (id) WHERE ((perceptual_hash IS NULL) AND ((status IS NULL) OR (status <> ALL (ARRAY['ok'::text, 'exact_dup'::text, 'near_dup'::text, 'corrupt'::text, 'lost'::text]))) AND (lower((type)::text) = ANY (ARRAY['image'::text, 'animation'::text])));


--
-- Name: ix_post_not_ok_not_terminal; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_not_ok_not_terminal ON public.post USING btree (creation_time) WHERE ((status IS DISTINCT FROM 'ok'::text) AND ((status IS NULL) OR (status <> ALL (ARRAY['exact_dup'::text, 'near_dup'::text, 'corrupt'::text, 'lost'::text]))));


--
-- Name: ix_post_not_ok_not_terminal_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_not_ok_not_terminal_id ON public.post USING btree (id) WHERE ((status IS DISTINCT FROM 'ok'::text) AND ((status IS NULL) OR (status <> ALL (ARRAY['exact_dup'::text, 'near_dup'::text, 'corrupt'::text, 'lost'::text]))));


--
-- Name: ix_post_ok_edited_order; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_ok_edited_order ON public.post USING btree (COALESCE(last_edit_time, creation_time) DESC, id DESC) WHERE (status = 'ok'::text);


--
-- Name: ix_post_ok_file_size; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_ok_file_size ON public.post USING btree (id) INCLUDE (file_size) WHERE (status = 'ok'::text);


--
-- Name: ix_post_perceptual_hash; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_perceptual_hash ON public.post USING btree (perceptual_hash) WHERE (perceptual_hash IS NOT NULL);


--
-- Name: ix_post_perceptual_hash_bands_gin; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_perceptual_hash_bands_gin ON public.post USING gin (perceptual_hash_bands);


--
-- Name: ix_post_primary_pool; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_primary_pool ON public.post USING btree (primary_pool_id) WHERE (primary_pool_id IS NOT NULL);


--
-- Name: ix_post_rendition_sha256; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_rendition_sha256 ON public.post_rendition USING btree (sha256);


--
-- Name: ix_post_safe_ok_file_size; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_safe_ok_file_size ON public.post USING btree (id) INCLUDE (file_size) WHERE ((status = 'ok'::text) AND ((safety)::text = 'safe'::text));


--
-- Name: ix_post_sha256; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_sha256 ON public.post USING btree (sha256);


--
-- Name: ix_post_source; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_source ON public.post USING btree (source) WHERE ((source IS NOT NULL) AND ((source)::text <> ''::text));


--
-- Name: ix_post_source_declaration_latest; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_source_declaration_latest ON public.post_source_declaration USING btree (post_id, site, key, id DESC);


--
-- Name: ix_post_source_trgm; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_source_trgm ON public.post USING gin (source public.gin_trgm_ops) WHERE (status = 'ok'::text);


--
-- Name: ix_post_status; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_status ON public.post USING btree (status) WHERE (status IS NOT NULL);


--
-- Name: ix_post_status_null; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_status_null ON public.post USING btree (id) WHERE (status IS NULL);


--
-- Name: ix_post_tag_audit_created_at; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_audit_created_at ON public.post_tag_audit USING btree (created_at DESC);


--
-- Name: ix_post_tag_audit_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_audit_post_id ON public.post_tag_audit USING btree (post_id, created_at DESC, id DESC);


--
-- Name: ix_post_tag_audit_release_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_audit_release_id ON public.post_tag_audit USING btree (release_id) WHERE (release_id IS NOT NULL);


--
-- Name: ix_post_tag_audit_release_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_audit_release_post ON public.post_tag_audit USING btree (release_id, post_id) WHERE (release_id IS NOT NULL);


--
-- Name: ix_post_tag_audit_release_post_created; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_audit_release_post_created ON public.post_tag_audit USING btree (release_id, post_id, created_at) WHERE (release_id IS NOT NULL);


--
-- Name: ix_post_tag_pin_tag_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_pin_tag_id ON public.post_tag_pin USING btree (tag_id);


--
-- Name: ix_post_tag_tag_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_tag_tag_post ON public.post_tag USING btree (tag_id, post_id);


--
-- Name: ix_post_user_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_user_id ON public.post USING btree (user_id);


--
-- Name: ix_post_variant_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_variant_post_id ON public.post_variant USING btree (post_id);


--
-- Name: ix_post_work_group; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_work_group ON public.post_work USING btree (group_id);


--
-- Name: ix_post_work_work; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_post_work_work ON public.post_work USING btree (work_id);


--
-- Name: ix_review_event_queue_purpose; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_review_event_queue_purpose ON public.tagger_human_review_event USING btree (((source_context #>> '{queue,purpose}'::text[]))) WHERE (audit_id IS NOT NULL);


--
-- Name: ix_similar_cluster_newest; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_similar_cluster_newest ON public.similar_cluster USING btree (max_post_id DESC);


--
-- Name: ix_similar_cluster_pairs; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_similar_cluster_pairs ON public.similar_cluster USING btree (max_post_id DESC) WHERE (has_censored AND has_uncensored);


--
-- Name: ix_tag_category_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_category_id ON public.tag USING btree (category_id);


--
-- Name: ix_tag_implication_child_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_implication_child_id ON public.tag_implication USING btree (child_id);


--
-- Name: ix_tag_implication_parent_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_implication_parent_id ON public.tag_implication USING btree (parent_id);


--
-- Name: ix_tag_link_platform; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_link_platform ON public.tag_link USING btree (platform);


--
-- Name: ix_tag_link_pool_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_link_pool_id ON public.tag_link USING btree (pool_id);


--
-- Name: ix_tag_link_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_link_tag ON public.tag_link USING btree (tag_id);


--
-- Name: ix_tag_localization_name_trgm; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_localization_name_trgm ON public.tag_localization USING gin (name public.gin_trgm_ops);


--
-- Name: ix_tag_name_lower; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_name_lower ON public.tag_name USING btree (lower((name)::text));


--
-- Name: ix_tag_name_ord; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_name_ord ON public.tag_name USING btree (ord);


--
-- Name: ix_tag_name_tag_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_name_tag_id ON public.tag_name USING btree (tag_id);


--
-- Name: ix_tag_name_trgm; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_name_trgm ON public.tag_name USING gin (name public.gin_trgm_ops);


--
-- Name: ix_tag_pin_inventory_coverage; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_pin_inventory_coverage ON public.tag_pin_inventory USING btree (coverage_verified) WHERE (NOT coverage_verified);


--
-- Name: ix_tag_pin_inventory_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_pin_inventory_post_id ON public.tag_pin_inventory USING btree (post_id);


--
-- Name: ix_tag_policy_event_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_policy_event_tag ON public.tag_policy_event USING btree (tag_id, id);


--
-- Name: ix_tag_relation_b; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_relation_b ON public.tag_relation USING btree (b_tag_id);


--
-- Name: ix_tag_representative_refreshed; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tag_representative_refreshed ON public.tag_representative USING btree (refreshed_at);


--
-- Name: ix_tagger_auto_exclude_pool_event_pool; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_auto_exclude_pool_event_pool ON public.tagger_auto_exclude_pool_event USING btree (pool_id, id);


--
-- Name: ix_tagger_candidate_state_event_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_candidate_state_event_tag ON public.tagger_candidate_state_event USING btree (tag, id);


--
-- Name: ix_tagger_gt_label_post_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_gt_label_post_id ON public.tagger_gt_label USING btree (post_id) WHERE (post_id IS NOT NULL);


--
-- Name: ix_tagger_gt_label_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_gt_label_tag ON public.tagger_gt_label USING btree (tag);


--
-- Name: ix_tagger_gt_withheld_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_gt_withheld_post ON public.tagger_gt_withheld USING btree (post_id);


--
-- Name: ix_tagger_head_candidate_status; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_head_candidate_status ON public.tagger_head_candidate USING btree (status, added_at DESC);


--
-- Name: ix_tagger_lifecycle_event_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_lifecycle_event_tag ON public.tagger_lifecycle_event USING btree (tag, occurred_at DESC);


--
-- Name: ix_tagger_node_state_release; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_node_state_release ON public.tagger_node_state USING btree (release_id);


--
-- Name: ix_tagger_patch_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tagger_patch_tag ON public.tagger_patch USING btree (tag);


--
-- Name: ix_tcd_fold; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tcd_fold ON public.tagger_candidate_disposition USING btree (tag_id, seq DESC);


--
-- Name: ix_tce_candidate; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tce_candidate ON public.tagger_candidate_event USING btree (candidate_id, seq DESC) WHERE (candidate_id IS NOT NULL);


--
-- Name: ix_tce_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_tce_tag ON public.tagger_candidate_event USING btree (tag_id, seq DESC);


--
-- Name: ix_tts_fold; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX ix_tts_fold ON public.tagger_tag_source USING btree (tag_id, seq DESC);


--
-- Name: ix_user_token_user_id; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ix_user_token_user_id ON public.user_token USING btree (user_id);


--
-- Name: kura_character_lora_live; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX kura_character_lora_live ON public.kura_character_lora USING btree (character_key, lora_asset_id) WHERE (unlinked_at IS NULL);


--
-- Name: kura_node_one_canonical; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX kura_node_one_canonical ON public.kura_node_role USING btree (role) WHERE (role = 'canonical'::text);


--
-- Name: kura_node_setting_history_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_node_setting_history_key ON public.kura_node_setting_history USING btree (machine, key, revision);


--
-- Name: kura_task_event_task; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_event_task ON public.kura_task_event USING btree (task_id, id);


--
-- Name: kura_task_open; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_open ON public.kura_task USING btree (owner, updated_at DESC) WHERE (state <> 'done'::text);


--
-- Name: kura_task_owner_action_pending; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_owner_action_pending ON public.kura_task_owner_action USING btree (wait_id) WHERE (state = 'pending'::text);


--
-- Name: kura_task_wait_on_ref; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_wait_on_ref ON public.kura_task_wait USING btree (on_kind, on_ref) WHERE (standing = 'pending'::text);


--
-- Name: kura_task_wait_on_task; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_wait_on_task ON public.kura_task_wait USING btree (on_task) WHERE (standing = 'pending'::text);


--
-- Name: kura_task_wait_open; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX kura_task_wait_open ON public.kura_task_wait USING btree (task_id) WHERE (standing = 'pending'::text);


--
-- Name: lora_deployment_latest; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_deployment_latest ON public.lora_deployment USING btree (asset_id, surface, target, at DESC);


--
-- Name: lora_evaluation_asset; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_evaluation_asset ON public.lora_evaluation USING btree (asset_id, judged_at DESC);


--
-- Name: lora_file_digest_content; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_file_digest_content ON public.lora_file_digest USING btree (content_sha256);


--
-- Name: lora_gate_set; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_gate_set ON public.lora_gate USING btree (set_id, check_name, checked_at DESC);


--
-- Name: lora_generation_request_id_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_generation_request_id_key ON public.lora_generation USING btree (request_id);


--
-- Name: lora_generation_run_id_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_generation_run_id_key ON public.lora_generation USING btree (run_id) WHERE (run_id IS NOT NULL);


--
-- Name: lora_generation_state_host_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_generation_state_host_idx ON public.lora_generation USING btree (state, host);


--
-- Name: lora_judgment_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_judgment_post ON public.lora_judgment USING btree (post_id, question) WHERE (post_id IS NOT NULL);


--
-- Name: lora_teacher_member_by_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_teacher_member_by_post ON public.lora_teacher_member USING btree (post_id) WHERE (post_id IS NOT NULL);


--
-- Name: lora_teacher_member_ext; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_teacher_member_ext ON public.lora_teacher_member USING btree (set_id, external_ref, derivation, derived_ref) WHERE (external_ref IS NOT NULL);


--
-- Name: lora_teacher_member_post; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_teacher_member_post ON public.lora_teacher_member USING btree (set_id, post_id, derivation, derived_ref) WHERE (post_id IS NOT NULL);


--
-- Name: lora_teacher_set_asset; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX lora_teacher_set_asset ON public.lora_teacher_set USING btree (asset_id, built_at DESC) WHERE (asset_id IS NOT NULL);


--
-- Name: lora_teacher_set_frozen; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_teacher_set_frozen ON public.lora_teacher_set USING btree (recipe_id) WHERE (frozen_at IS NOT NULL);


--
-- Name: lora_teacher_set_frozen_asset; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX lora_teacher_set_frozen_asset ON public.lora_teacher_set USING btree (asset_id) WHERE ((frozen_at IS NOT NULL) AND (recipe_id IS NULL));


--
-- Name: observation_kind_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX observation_kind_key ON public.observation USING btree (observer_kind, post_id, domain);


--
-- Name: pool_category_gap_missing; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX pool_category_gap_missing ON public.pool_category_gap USING btree (category_id, pool_id) WHERE (missing > 0);


--
-- Name: pool_meta_tagging_pending_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX pool_meta_tagging_pending_idx ON public.pool USING btree (meta_tagging_locked_until NULLS FIRST) WHERE (meta_tagging_status = 'pending'::text);


--
-- Name: post_archive_twin_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX post_archive_twin_idx ON public.post_archive USING btree (twin_post_id);


--
-- Name: post_original_problem_open; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX post_original_problem_open ON public.post_original_problem USING btree (post_id) WHERE (resolved_at IS NULL);


--
-- Name: post_tagging_work_claim; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX post_tagging_work_claim ON public.post_tagging_work USING btree (lease_until NULLS FIRST, post_id) WHERE (status = 'pending'::text);


--
-- Name: post_tagging_work_claim_priority; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX post_tagging_work_claim_priority ON public.post_tagging_work USING btree (priority DESC, lease_until NULLS FIRST, post_id) WHERE (status = 'pending'::text);


--
-- Name: post_tagging_work_done; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX post_tagging_work_done ON public.post_tagging_work USING btree (post_id) WHERE (status = 'done'::text);


--
-- Name: post_tagging_work_priority_set; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX post_tagging_work_priority_set ON public.post_tagging_work USING btree (post_id) WHERE (priority <> 0);


--
-- Name: ruling_subject; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ruling_subject ON public.ruling USING btree (topic, subject_kind, subject_ref);


--
-- Name: ruling_supersedes; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX ruling_supersedes ON public.ruling USING btree (supersedes) WHERE (supersedes IS NOT NULL);


--
-- Name: tag_description_event_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tag_description_event_tag ON public.tag_description_event USING btree (tag_id, id);


--
-- Name: tag_group_event_group; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tag_group_event_group ON public.tag_group_event USING btree (group_name, at);


--
-- Name: tag_group_member_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tag_group_member_tag ON public.tag_group_member USING btree (tag_id);


--
-- Name: tag_merge_identity_target; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tag_merge_identity_target ON public.tag_merge_identity USING btree (target_id);


--
-- Name: tag_quarantine_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tag_quarantine_tag_id_idx ON public.tag_quarantine USING btree (tag_id);


--
-- Name: tagger_candidate_evaluation_registration; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX tagger_candidate_evaluation_registration ON public.tagger_candidate_evaluation USING btree (registration_id, recorded_at DESC);


--
-- Name: tagger_found_error_run; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_found_error_run ON public.tagger_found_error USING btree (kind, id);


--
-- Name: tagger_found_error_tag; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_found_error_tag ON public.tagger_found_error USING btree (tag_id, id);


--
-- Name: tagger_gt_label_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_gt_label_tag_id_idx ON public.tagger_gt_label USING btree (tag_id);


--
-- Name: tagger_head_candidate_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_head_candidate_tag_id_idx ON public.tagger_head_candidate USING btree (tag_id);


--
-- Name: tagger_head_policy_artifact_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_head_policy_artifact_idx ON public.tagger_head_policy USING btree (content_sha256);


--
-- Name: tagger_head_policy_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_head_policy_tag_id_idx ON public.tagger_head_policy USING btree (tag_id);


--
-- Name: tagger_head_policy_tag_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_head_policy_tag_idx ON public.tagger_head_policy USING btree (tag);


--
-- Name: tagger_human_review_latest; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_human_review_latest ON public.tagger_human_review_event USING btree (queue_sha256, post_id, id DESC);


--
-- Name: tagger_learning_execution_due; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX tagger_learning_execution_due ON public.tagger_learning_execution USING btree (retry_after) WHERE (state = 'retry_wait'::text);


--
-- Name: tagger_lifecycle_event_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_lifecycle_event_tag_id_idx ON public.tagger_lifecycle_event USING btree (tag_id);


--
-- Name: tagger_measurement_evidence_anchor; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_measurement_evidence_anchor ON public.tagger_measurement_evidence USING btree (measurement_sha256, received_at, receipt_sha256);


--
-- Name: tagger_node_head_tag_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_node_head_tag_idx ON public.tagger_node_head USING btree (tag_id, loaded);


--
-- Name: tagger_patch_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_patch_tag_id_idx ON public.tagger_patch USING btree (tag_id);


--
-- Name: tagger_qualification_evidence_registration; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_qualification_evidence_registration ON public.tagger_qualification_evidence USING btree (registration_id, received_at, receipt_sha256);


--
-- Name: tagger_registration_request_tag_id_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_registration_request_tag_id_idx ON public.tagger_registration_request USING btree (tag_id);


--
-- Name: tagger_release_admissibility_fold_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_release_admissibility_fold_idx ON public.tagger_release_admissibility USING btree (release_digest, node, seq DESC);


--
-- Name: tagger_release_component_artifact_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_release_component_artifact_idx ON public.tagger_release_component USING btree (content_sha256);


--
-- Name: tagger_release_manifest_release_id_key; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX tagger_release_manifest_release_id_key ON public.tagger_release_manifest USING btree (release_id) WHERE (release_id IS NOT NULL);


--
-- Name: tagger_release_model_sha256_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_release_model_sha256_idx ON public.tagger_release USING btree (model_sha256);


--
-- Name: tagger_review_catalog_direct; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX tagger_review_catalog_direct ON public.tagger_review_set USING btree (tag_id, purpose, created_at DESC, queue_sha256) WHERE (schema_version = 3);


--
-- Name: tagger_review_catalog_predecessor; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX tagger_review_catalog_predecessor ON public.tagger_review_set USING btree (supersedes_queue_sha256) WHERE (supersedes_queue_sha256 IS NOT NULL);


--
-- Name: tagger_review_set_completion_at; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_review_set_completion_at ON public.tagger_review_set_completion USING btree (completed_at DESC);


--
-- Name: tagger_review_set_member_post; Type: INDEX; Schema: public; Owner: kura_reconciler
--

CREATE INDEX tagger_review_set_member_post ON public.tagger_review_set_member USING btree (post_id, queue_sha256);


--
-- Name: tagger_review_set_progress_open; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_review_set_progress_open ON public.tagger_review_set_progress USING btree (queue_sha256) WHERE open;


--
-- Name: tagger_tag_rule_tag_idx; Type: INDEX; Schema: public; Owner: kura
--

CREATE INDEX tagger_tag_rule_tag_idx ON public.tagger_tag_rule USING btree (tag_id);


--
-- Name: uq_lora_asset_sha256; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX uq_lora_asset_sha256 ON public.lora_asset USING btree (sha256) WHERE (sha256 IS NOT NULL);


--
-- Name: uq_tag_link_platform_handle; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX uq_tag_link_platform_handle ON public.tag_link USING btree (platform, handle) WHERE (handle IS NOT NULL);


--
-- Name: INDEX uq_tag_link_platform_handle; Type: COMMENT; Schema: public; Owner: kura
--

COMMENT ON INDEX public.uq_tag_link_platform_handle IS 'One artist tag per (platform, handle). Attribution is derived from this table (see upload_post), so a second claim on the same handle would make the derivation ambiguous rather than merely redundant.';


--
-- Name: ux_pool_url_primary; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX ux_pool_url_primary ON public.pool_url USING btree (pool_id) WHERE (is_primary = true);


--
-- Name: ux_pool_url_primary_canonical; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX ux_pool_url_primary_canonical ON public.pool_url USING btree (regexp_replace(regexp_replace(url, '[?&]p=[0-9]+'::text, ''::text, 'g'::text), '/+$'::text, ''::text)) WHERE (is_primary AND (url IS NOT NULL) AND (url !~ '^manual:pool/'::text) AND (url !~ '^legacy:'::text));


--
-- Name: ux_post_sha256_ok; Type: INDEX; Schema: public; Owner: kura
--

CREATE UNIQUE INDEX ux_post_sha256_ok ON public.post USING btree (sha256) WHERE (status = 'ok'::text);


--
-- Name: actor claim_actor_immutable; Type: TRIGGER; Schema: claim_storage; Owner: kura
--

CREATE TRIGGER claim_actor_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON claim_storage.actor FOR EACH STATEMENT EXECUTE FUNCTION claim_storage.actor_read_only();


--
-- Name: label_observation immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_observation FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_operation immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_operation FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_policy immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_policy FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_producer immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_producer FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_producer_kind immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_producer_kind FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_target immutable_rows; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_rows BEFORE DELETE OR UPDATE ON collector_next.label_target FOR EACH ROW EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_observation immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_observation FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_operation immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_operation FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_policy immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_policy FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_producer immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_producer FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_producer_kind immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_producer_kind FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: label_target immutable_truncate; Type: TRIGGER; Schema: collector_next; Owner: kura
--

CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON collector_next.label_target FOR EACH STATEMENT EXECUTE FUNCTION collector_next.reject_label_rewrite();


--
-- Name: censor_annotation 00_censor_annotation_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_censor_annotation_dup_skip" BEFORE INSERT ON public.censor_annotation FOR EACH ROW EXECUTE FUNCTION public.censor_annotation_dup_skip();

ALTER TABLE public.censor_annotation ENABLE ALWAYS TRIGGER "00_censor_annotation_dup_skip";


--
-- Name: censor_pair 00_censor_pair_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_censor_pair_dup_skip" BEFORE INSERT ON public.censor_pair FOR EACH ROW EXECUTE FUNCTION public.censor_pair_dup_skip();

ALTER TABLE public.censor_pair ENABLE ALWAYS TRIGGER "00_censor_pair_dup_skip";


--
-- Name: censor_pair_search 00_censor_pair_search_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_censor_pair_search_dup_skip" BEFORE INSERT ON public.censor_pair_search FOR EACH ROW EXECUTE FUNCTION public.censor_pair_search_dup_skip();

ALTER TABLE public.censor_pair_search ENABLE ALWAYS TRIGGER "00_censor_pair_search_dup_skip";


--
-- Name: censor_pair_search_scope 00_censor_pair_search_scope_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_censor_pair_search_scope_dup_skip" BEFORE INSERT ON public.censor_pair_search_scope FOR EACH ROW EXECUTE FUNCTION public.censor_pair_search_scope_dup_skip();

ALTER TABLE public.censor_pair_search_scope ENABLE ALWAYS TRIGGER "00_censor_pair_search_scope_dup_skip";


--
-- Name: censor_trained_post 00_censor_trained_post_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_censor_trained_post_dup_skip" BEFORE INSERT ON public.censor_trained_post FOR EACH ROW EXECUTE FUNCTION public.censor_trained_post_dup_skip();

ALTER TABLE public.censor_trained_post ENABLE ALWAYS TRIGGER "00_censor_trained_post_dup_skip";


--
-- Name: lora_concept 00_lora_concept_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_lora_concept_dup_skip" BEFORE INSERT ON public.lora_concept FOR EACH ROW EXECUTE FUNCTION public.lora_concept_dup_skip();

ALTER TABLE public.lora_concept ENABLE ALWAYS TRIGGER "00_lora_concept_dup_skip";


--
-- Name: lora_post 00_lora_post_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_lora_post_dup_skip" BEFORE INSERT ON public.lora_post FOR EACH ROW EXECUTE FUNCTION public.lora_post_dup_skip();

ALTER TABLE public.lora_post ENABLE ALWAYS TRIGGER "00_lora_post_dup_skip";


--
-- Name: pool_category 00_pool_category_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_category_dup_skip" BEFORE INSERT ON public.pool_category FOR EACH ROW EXECUTE FUNCTION public.pool_category_dup_skip();

ALTER TABLE public.pool_category ENABLE ALWAYS TRIGGER "00_pool_category_dup_skip";


--
-- Name: pool 00_pool_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_dup_skip" BEFORE INSERT ON public.pool FOR EACH ROW EXECUTE FUNCTION public.pool_dup_skip();

ALTER TABLE public.pool ENABLE ALWAYS TRIGGER "00_pool_dup_skip";


--
-- Name: pool_name 00_pool_name_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_name_dup_skip" BEFORE INSERT ON public.pool_name FOR EACH ROW EXECUTE FUNCTION public.pool_name_dup_skip();

ALTER TABLE public.pool_name ENABLE ALWAYS TRIGGER "00_pool_name_dup_skip";


--
-- Name: pool_post 00_pool_post_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_post_dup_skip" BEFORE INSERT ON public.pool_post FOR EACH ROW EXECUTE FUNCTION public.pool_post_dup_skip();

ALTER TABLE public.pool_post ENABLE ALWAYS TRIGGER "00_pool_post_dup_skip";


--
-- Name: pool_state 00_pool_state_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_state_dup_skip" BEFORE INSERT ON public.pool_state FOR EACH ROW EXECUTE FUNCTION public.pool_state_dup_skip();

ALTER TABLE public.pool_state ENABLE ALWAYS TRIGGER "00_pool_state_dup_skip";


--
-- Name: pool_url 00_pool_url_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_pool_url_dup_skip" BEFORE INSERT ON public.pool_url FOR EACH ROW EXECUTE FUNCTION public.pool_url_dup_skip();

ALTER TABLE public.pool_url ENABLE ALWAYS TRIGGER "00_pool_url_dup_skip";


--
-- Name: post_censor_review 00_post_censor_review_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_post_censor_review_dup_skip" BEFORE INSERT ON public.post_censor_review FOR EACH ROW EXECUTE FUNCTION public.post_censor_review_dup_skip();

ALTER TABLE public.post_censor_review ENABLE ALWAYS TRIGGER "00_post_censor_review_dup_skip";


--
-- Name: post 00_post_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_post_dup_skip" BEFORE INSERT ON public.post FOR EACH ROW EXECUTE FUNCTION public.post_dup_skip();

ALTER TABLE public.post ENABLE ALWAYS TRIGGER "00_post_dup_skip";


--
-- Name: post_favorite 00_post_favorite_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_post_favorite_dup_skip" BEFORE INSERT ON public.post_favorite FOR EACH ROW EXECUTE FUNCTION public.post_favorite_dup_skip();

ALTER TABLE public.post_favorite ENABLE ALWAYS TRIGGER "00_post_favorite_dup_skip";


--
-- Name: post_tag 00_post_tag_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_post_tag_dup_skip" BEFORE INSERT ON public.post_tag FOR EACH ROW EXECUTE FUNCTION public.post_tag_dup_skip();

ALTER TABLE public.post_tag ENABLE ALWAYS TRIGGER "00_post_tag_dup_skip";


--
-- Name: post_variant 00_post_variant_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_post_variant_dup_skip" BEFORE INSERT ON public.post_variant FOR EACH ROW EXECUTE FUNCTION public.post_variant_dup_skip();

ALTER TABLE public.post_variant ENABLE ALWAYS TRIGGER "00_post_variant_dup_skip";


--
-- Name: tag_category 00_tag_category_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tag_category_dup_skip" BEFORE INSERT ON public.tag_category FOR EACH ROW EXECUTE FUNCTION public.tag_category_dup_skip();

ALTER TABLE public.tag_category ENABLE ALWAYS TRIGGER "00_tag_category_dup_skip";


--
-- Name: tag 00_tag_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tag_dup_skip" BEFORE INSERT ON public.tag FOR EACH ROW EXECUTE FUNCTION public.tag_dup_skip();

ALTER TABLE public.tag ENABLE ALWAYS TRIGGER "00_tag_dup_skip";


--
-- Name: tag_implication 00_tag_implication_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tag_implication_dup_skip" BEFORE INSERT ON public.tag_implication FOR EACH ROW EXECUTE FUNCTION public.tag_implication_dup_skip();

ALTER TABLE public.tag_implication ENABLE ALWAYS TRIGGER "00_tag_implication_dup_skip";


--
-- Name: tag_name 00_tag_name_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tag_name_dup_skip" BEFORE INSERT ON public.tag_name FOR EACH ROW EXECUTE FUNCTION public.tag_name_dup_skip();

ALTER TABLE public.tag_name ENABLE ALWAYS TRIGGER "00_tag_name_dup_skip";


--
-- Name: tagger_node_state 00_tagger_node_state_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tagger_node_state_dup_skip" BEFORE INSERT ON public.tagger_node_state FOR EACH ROW EXECUTE FUNCTION public.tagger_node_state_dup_skip();

ALTER TABLE public.tagger_node_state ENABLE ALWAYS TRIGGER "00_tagger_node_state_dup_skip";


--
-- Name: tagger_patch 00_tagger_patch_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tagger_patch_dup_skip" BEFORE INSERT ON public.tagger_patch FOR EACH ROW EXECUTE FUNCTION public.tagger_patch_dup_skip();

ALTER TABLE public.tagger_patch ENABLE ALWAYS TRIGGER "00_tagger_patch_dup_skip";


--
-- Name: tagger_release_active 00_tagger_release_active_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tagger_release_active_dup_skip" BEFORE INSERT ON public.tagger_release_active FOR EACH ROW EXECUTE FUNCTION public.tagger_release_active_dup_skip();

ALTER TABLE public.tagger_release_active ENABLE ALWAYS TRIGGER "00_tagger_release_active_dup_skip";


--
-- Name: tagger_release 00_tagger_release_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_tagger_release_dup_skip" BEFORE INSERT ON public.tagger_release FOR EACH ROW EXECUTE FUNCTION public.tagger_release_dup_skip();

ALTER TABLE public.tagger_release ENABLE ALWAYS TRIGGER "00_tagger_release_dup_skip";


--
-- Name: user 00_user_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_user_dup_skip" BEFORE INSERT ON public."user" FOR EACH ROW EXECUTE FUNCTION public.user_dup_skip();

ALTER TABLE public."user" ENABLE ALWAYS TRIGGER "00_user_dup_skip";


--
-- Name: user_token 00_user_token_dup_skip; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "00_user_token_dup_skip" BEFORE INSERT ON public.user_token FOR EACH ROW EXECUTE FUNCTION public.user_token_dup_skip();

ALTER TABLE public.user_token ENABLE ALWAYS TRIGGER "00_user_token_dup_skip";


--
-- Name: post_tag 01_post_tag_pin_guard_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "01_post_tag_pin_guard_del" BEFORE DELETE ON public.post_tag FOR EACH ROW EXECUTE FUNCTION public.post_tag_pin_guard_del();


--
-- Name: post_tag 01_post_tag_pin_guard_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "01_post_tag_pin_guard_ins" BEFORE INSERT ON public.post_tag FOR EACH ROW EXECUTE FUNCTION public.post_tag_pin_guard_ins();


--
-- Name: post_tag 02_post_tag_origin; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER "02_post_tag_origin" BEFORE INSERT ON public.post_tag FOR EACH ROW EXECUTE FUNCTION public.post_tag_origin_fill();


--
-- Name: post_tag a_post_tag_lock_tags_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER a_post_tag_lock_tags_del AFTER DELETE ON public.post_tag REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_tag_lock_tags_del();


--
-- Name: post_tag a_post_tag_lock_tags_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER a_post_tag_lock_tags_ins AFTER INSERT ON public.post_tag REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_tag_lock_tags_ins();


--
-- Name: age_answer age_answer_closes_questions; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_answer_closes_questions AFTER INSERT ON public.age_answer REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.age_answer_closes_questions();


--
-- Name: age_answer age_answer_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_answer_guard BEFORE INSERT OR DELETE OR UPDATE ON public.age_answer FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: age_answer_retraction age_answer_retraction_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_answer_retraction_guard BEFORE INSERT OR DELETE OR UPDATE ON public.age_answer_retraction FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: age_answer age_answer_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_answer_state_ins AFTER INSERT ON public.age_answer REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.age_state_from_rows();


--
-- Name: age_question age_question_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_question_guard BEFORE INSERT OR DELETE OR UPDATE ON public.age_question FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: age_question age_question_refuse_answered; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_question_refuse_answered BEFORE INSERT ON public.age_question FOR EACH ROW EXECUTE FUNCTION public.age_question_refuse_answered();


--
-- Name: age_question age_question_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_question_state_ins AFTER INSERT ON public.age_question REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.age_state_from_rows();


--
-- Name: age_question age_question_state_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_question_state_upd AFTER UPDATE ON public.age_question REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.age_state_from_rows();


--
-- Name: age_state age_state_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_state_guard BEFORE INSERT OR DELETE OR UPDATE ON public.age_state FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: age_tag age_tag_policy; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER age_tag_policy AFTER INSERT OR DELETE ON public.age_tag FOR EACH ROW EXECUTE FUNCTION public.age_tag_policy();


--
-- Name: post_tag b_post_character_count_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER b_post_character_count_del AFTER DELETE ON public.post_tag REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_character_count_del();


--
-- Name: post_tag b_post_character_count_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER b_post_character_count_ins AFTER INSERT ON public.post_tag REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_character_count_ins();


--
-- Name: character_age_answer character_age_answer_closes_questions; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_age_answer_closes_questions AFTER INSERT ON public.character_age_answer REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.age_answer_closes_questions();


--
-- Name: character_age_answer character_age_answer_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_age_answer_guard BEFORE INSERT OR DELETE OR UPDATE ON public.character_age_answer FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: character_age_question character_age_question_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_age_question_guard BEFORE INSERT OR DELETE OR UPDATE ON public.character_age_question FOR EACH ROW EXECUTE FUNCTION public.age_write_guard();


--
-- Name: character_age_question character_age_question_refuse_answered; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_age_question_refuse_answered BEFORE INSERT ON public.character_age_question FOR EACH ROW EXECUTE FUNCTION public.age_question_refuse_answered();


--
-- Name: character_candidate character_candidate_count_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_candidate_count_del AFTER DELETE ON public.character_candidate REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.character_candidate_count_del();


--
-- Name: character_candidate character_candidate_count_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_candidate_count_ins AFTER INSERT ON public.character_candidate REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.character_candidate_count_ins();


--
-- Name: character_candidate_move character_candidate_move_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_candidate_move_append_only BEFORE DELETE OR UPDATE ON public.character_candidate_move FOR EACH ROW EXECUTE FUNCTION public.character_candidate_move_append_only();


--
-- Name: character_candidate_move_undo character_candidate_move_undo_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_candidate_move_undo_append_only BEFORE DELETE OR UPDATE ON public.character_candidate_move_undo FOR EACH ROW EXECUTE FUNCTION public.character_candidate_move_append_only();


--
-- Name: character_words_family character_words_family_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER character_words_family_guard BEFORE INSERT OR DELETE OR UPDATE ON public.character_words_family FOR EACH ROW EXECUTE FUNCTION public.character_link_guard();


--
-- Name: post_tag_actor_claim claim_legacy_write; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER claim_legacy_write INSTEAD OF INSERT OR DELETE OR UPDATE ON public.post_tag_actor_claim FOR EACH ROW EXECUTE FUNCTION claim_storage.legacy_write();


--
-- Name: observation human_observation_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER human_observation_guard BEFORE INSERT OR DELETE OR UPDATE ON public.observation FOR EACH ROW EXECUTE FUNCTION public.human_observation_guard();


--
-- Name: kura_character_lora kura_character_lora_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER kura_character_lora_guard BEFORE INSERT OR DELETE OR UPDATE ON public.kura_character_lora FOR EACH ROW EXECUTE FUNCTION public.character_link_guard();


--
-- Name: lora_asset lora_asset_retire_only_by_function; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER lora_asset_retire_only_by_function BEFORE INSERT OR UPDATE OF status ON public.lora_asset FOR EACH ROW EXECUTE FUNCTION public.lora_asset_retire_only_by_function();


--
-- Name: lora_model lora_model_view_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER lora_model_view_insert INSTEAD OF INSERT ON public.lora_model FOR EACH ROW EXECUTE FUNCTION public.lora_model_view_insert();


--
-- Name: pool_post pool_post_sync_cover_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER pool_post_sync_cover_trg AFTER INSERT OR DELETE ON public.pool_post FOR EACH ROW EXECUTE FUNCTION public.sync_pool_cover_post();


--
-- Name: pool_post pool_post_sync_last_edit_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER pool_post_sync_last_edit_trg AFTER INSERT OR DELETE OR UPDATE OF pool_id ON public.pool_post FOR EACH ROW EXECUTE FUNCTION public.sync_pool_last_edit_time();


--
-- Name: pool_post pool_post_sync_pool_url_observed_count_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER pool_post_sync_pool_url_observed_count_trg AFTER INSERT OR DELETE OR UPDATE OF pool_id ON public.pool_post FOR EACH ROW EXECUTE FUNCTION public.sync_pool_url_observed_count();


--
-- Name: post post_age_state; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_age_state AFTER UPDATE OF status, duplicate_of ON public.post FOR EACH ROW WHEN (((old.status IS DISTINCT FROM new.status) OR (old.duplicate_of IS DISTINCT FROM new.duplicate_of))) EXECUTE FUNCTION public.age_state_post_changed();


--
-- Name: post post_attach_source_pool_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_attach_source_pool_trg AFTER INSERT OR UPDATE OF source ON public.post FOR EACH ROW EXECUTE FUNCTION public.attach_source_pool();


--
-- Name: tag post_character_count_category; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_character_count_category AFTER UPDATE OF category_id ON public.tag FOR EACH ROW WHEN ((old.category_id IS DISTINCT FROM new.category_id)) EXECUTE FUNCTION public.post_character_count_tag_category();


--
-- Name: age_answer post_learning_exclusion_age_answer; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_age_answer AFTER INSERT ON public.age_answer REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_after_answer();


--
-- Name: age_answer_retraction post_learning_exclusion_age_retraction; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_age_retraction AFTER INSERT ON public.age_answer_retraction REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_after_answer();


--
-- Name: tagger_auto_exclude_pool post_learning_exclusion_exclude_pool; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_exclude_pool AFTER INSERT OR DELETE OR UPDATE ON public.tagger_auto_exclude_pool FOR EACH ROW EXECUTE FUNCTION public.post_learning_exclusion_on_exclude_pool();


--
-- Name: pool_post post_learning_exclusion_pool_post_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_pool_post_delete AFTER DELETE ON public.pool_post REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();


--
-- Name: pool_post post_learning_exclusion_pool_post_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_pool_post_insert AFTER INSERT ON public.pool_post REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();


--
-- Name: pool_post post_learning_exclusion_pool_post_update; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_pool_post_update AFTER UPDATE ON public.pool_post REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_pool_post();


--
-- Name: post_tag post_learning_exclusion_post_tag_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_post_tag_delete AFTER DELETE ON public.post_tag REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_post_tag();


--
-- Name: post_tag post_learning_exclusion_post_tag_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_post_tag_insert AFTER INSERT ON public.post_tag REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_learning_exclusion_on_post_tag();


--
-- Name: tag_policy post_learning_exclusion_tag_policy; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_learning_exclusion_tag_policy AFTER INSERT OR DELETE OR UPDATE OF exclude_from_learning ON public.tag_policy FOR EACH ROW EXECUTE FUNCTION public.post_learning_exclusion_on_tag_policy();


--
-- Name: post post_listing_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_insert AFTER INSERT ON public.post FOR EACH ROW EXECUTE FUNCTION public.sync_post_listing();


--
-- Name: kura_switch post_listing_kura_switch; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_kura_switch AFTER INSERT OR DELETE OR UPDATE ON public.kura_switch FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_kura_switch();


--
-- Name: pool post_listing_pool_hidden; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_pool_hidden AFTER UPDATE OF hidden ON public.pool FOR EACH ROW WHEN ((old.hidden IS DISTINCT FROM new.hidden)) EXECUTE FUNCTION public.post_listing_on_pool_hidden();


--
-- Name: pool_post post_listing_pool_post_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_pool_post_delete AFTER DELETE ON public.pool_post REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();


--
-- Name: pool_post post_listing_pool_post_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_pool_post_insert AFTER INSERT ON public.pool_post REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();


--
-- Name: pool_post post_listing_pool_post_update; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_pool_post_update AFTER UPDATE ON public.pool_post REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_pool_post();


--
-- Name: post_archive post_listing_post_archive_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_post_archive_delete AFTER DELETE ON public.post_archive REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();


--
-- Name: post_archive post_listing_post_archive_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_post_archive_insert AFTER INSERT ON public.post_archive REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();


--
-- Name: post_archive post_listing_post_archive_update; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_post_archive_update AFTER UPDATE ON public.post_archive REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_archive();


--
-- Name: post_tag post_listing_post_tag_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_post_tag_delete AFTER DELETE ON public.post_tag REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_tag();


--
-- Name: post_tag post_listing_post_tag_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_post_tag_insert AFTER INSERT ON public.post_tag REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_post_tag();


--
-- Name: post_listing post_listing_seed_flags; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_seed_flags AFTER INSERT ON public.post_listing REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_listing_on_listing_insert();


--
-- Name: tag_policy post_listing_tag_policy; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_tag_policy AFTER INSERT OR DELETE OR UPDATE ON public.tag_policy FOR EACH ROW EXECUTE FUNCTION public.post_listing_on_tag_policy();


--
-- Name: post post_listing_update; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_listing_update AFTER UPDATE OF id, status, safety, file_size ON public.post FOR EACH ROW WHEN (((old.id IS DISTINCT FROM new.id) OR (old.status IS DISTINCT FROM new.status) OR ((old.safety)::text IS DISTINCT FROM (new.safety)::text) OR (old.file_size IS DISTINCT FROM new.file_size))) EXECUTE FUNCTION public.sync_post_listing();


--
-- Name: post post_rendition_follow_legacy; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_rendition_follow_legacy AFTER UPDATE OF data, thumbnail ON public.post FOR EACH ROW EXECUTE FUNCTION public.post_rendition_follow_legacy();


--
-- Name: post post_reset_dups_before_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_reset_dups_before_delete BEFORE DELETE ON public.post FOR EACH ROW EXECUTE FUNCTION public.trg_post_reset_dups_before_delete();


--
-- Name: post post_status_sync_pool_cover_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_status_sync_pool_cover_trg AFTER UPDATE OF status ON public.post FOR EACH ROW WHEN ((old.status IS DISTINCT FROM new.status)) EXECUTE FUNCTION public.post_status_sync_pool_cover();


--
-- Name: post post_status_transition_guard_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_status_transition_guard_trg BEFORE UPDATE OF status ON public.post FOR EACH ROW WHEN ((old.status IS DISTINCT FROM new.status)) EXECUTE FUNCTION public.post_status_transition_guard();


--
-- Name: post post_sync_primary_pool_trg; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_sync_primary_pool_trg AFTER INSERT OR UPDATE OF primary_pool_id ON public.post FOR EACH ROW EXECUTE FUNCTION public.sync_post_primary_pool();


--
-- Name: post post_tagging_work_mirror_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_tagging_work_mirror_ins AFTER INSERT ON public.post FOR EACH ROW EXECUTE FUNCTION public.trg_post_tagging_work_mirror();


--
-- Name: post_tagging_work post_tagging_work_priority_guard; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER post_tagging_work_priority_guard BEFORE INSERT OR UPDATE OF priority ON public.post_tagging_work FOR EACH ROW EXECUTE FUNCTION public.post_tagging_work_priority_guard();


--
-- Name: post post_video_view_follow_original; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_video_view_follow_original AFTER UPDATE OF sha256, "mime-type" ON public.post FOR EACH ROW EXECUTE FUNCTION public.post_video_view_follow_original();


--
-- Name: censor_pair post_work_censor_pair_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_censor_pair_del AFTER DELETE ON public.censor_pair REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: censor_pair post_work_censor_pair_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_censor_pair_ins AFTER INSERT ON public.censor_pair REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: censor_pair post_work_censor_pair_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_censor_pair_upd AFTER UPDATE ON public.censor_pair REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_post post_work_pool_post_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_post_del AFTER DELETE ON public.pool_post REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_post post_work_pool_post_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_post_ins AFTER INSERT ON public.pool_post REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_post post_work_pool_post_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_post_upd AFTER UPDATE ON public.pool_post REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_url post_work_pool_url_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_url_del AFTER DELETE ON public.pool_url REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_url post_work_pool_url_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_url_ins AFTER INSERT ON public.pool_url REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: pool_url post_work_pool_url_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_pool_url_upd AFTER UPDATE ON public.pool_url REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: post_generation post_work_post_generation_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_post_generation_del AFTER DELETE ON public.post_generation REFERENCING OLD TABLE AS changed_old FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: post_generation post_work_post_generation_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_post_generation_ins AFTER INSERT ON public.post_generation REFERENCING NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: post_generation post_work_post_generation_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER post_work_post_generation_upd AFTER UPDATE ON public.post_generation REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new FOR EACH STATEMENT EXECUTE FUNCTION public.post_work_mark_rows();


--
-- Name: ruling ruling_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER ruling_guard BEFORE INSERT OR DELETE OR UPDATE ON public.ruling FOR EACH ROW EXECUTE FUNCTION public.ruling_guard();


--
-- Name: post similar_cluster_mark_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER similar_cluster_mark_del AFTER DELETE ON public.post FOR EACH ROW WHEN ((old.perceptual_hash IS NOT NULL)) EXECUTE FUNCTION public.similar_cluster_mark();


--
-- Name: post similar_cluster_mark_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER similar_cluster_mark_ins AFTER INSERT ON public.post FOR EACH ROW WHEN ((new.perceptual_hash IS NOT NULL)) EXECUTE FUNCTION public.similar_cluster_mark();


--
-- Name: post similar_cluster_mark_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER similar_cluster_mark_upd AFTER UPDATE OF perceptual_hash, status ON public.post FOR EACH ROW WHEN (((old.perceptual_hash IS DISTINCT FROM new.perceptual_hash) OR (old.status IS DISTINCT FROM new.status))) EXECUTE FUNCTION public.similar_cluster_mark();


--
-- Name: tag_description_event tag_description_event_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_description_event_append_only BEFORE DELETE OR UPDATE ON public.tag_description_event FOR EACH ROW EXECUTE FUNCTION public.tag_description_event_append_only();


--
-- Name: tag_group_event tag_group_event_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_group_event_append_only BEFORE DELETE OR UPDATE ON public.tag_group_event FOR EACH ROW EXECUTE FUNCTION public.tag_group_event_append_only();


--
-- Name: tag_group_member tag_group_member_log; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_group_member_log AFTER INSERT OR DELETE OR UPDATE ON public.tag_group_member FOR EACH ROW EXECUTE FUNCTION public.tag_group_member_log();


--
-- Name: tag_merge_identity tag_merge_identity_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_merge_identity_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tag_merge_identity FOR EACH STATEMENT EXECUTE FUNCTION public.tag_merge_identity_immutable();


--
-- Name: post_tag_pin tag_pin_count_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_pin_count_del AFTER DELETE ON public.post_tag_pin REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_pin_count_apply();


--
-- Name: post_tag_pin tag_pin_count_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_pin_count_ins AFTER INSERT ON public.post_tag_pin REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_pin_count_apply();


--
-- Name: post_tag_pin tag_pin_count_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_pin_count_upd AFTER UPDATE ON public.post_tag_pin REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_pin_count_apply();


--
-- Name: tag_policy_event tag_policy_apply; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_policy_apply AFTER INSERT ON public.tag_policy_event REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_policy_apply();


--
-- Name: tag_name tag_policy_tag_name; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_policy_tag_name AFTER INSERT OR UPDATE OF name, tag_id ON public.tag_name FOR EACH ROW EXECUTE FUNCTION public.tag_policy_on_tag_name();


--
-- Name: tag_quarantine tag_quarantine_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tag_quarantine_bind_tag BEFORE INSERT OR UPDATE ON public.tag_quarantine FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_auto_exclude_pool tagger_auto_exclude_pool_default_reason; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_auto_exclude_pool_default_reason BEFORE INSERT OR UPDATE ON public.tagger_auto_exclude_pool FOR EACH ROW EXECUTE FUNCTION public.tagger_auto_exclude_pool_default_reason();


--
-- Name: tagger_candidate_disposition tagger_candidate_disposition_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_candidate_disposition_bind_tag BEFORE INSERT ON public.tagger_candidate_disposition FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_candidate_evaluation tagger_candidate_evaluation_immutable; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_candidate_evaluation_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_candidate_evaluation FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_immutable();


--
-- Name: tagger_candidate_event tagger_candidate_event_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_candidate_event_bind_tag BEFORE INSERT ON public.tagger_candidate_event FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_head_candidate tagger_candidate_event_on_status; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_candidate_event_on_status AFTER INSERT OR UPDATE OF status ON public.tagger_head_candidate FOR EACH ROW EXECUTE FUNCTION public.tagger_candidate_event_on_status();


--
-- Name: tagger_candidate_state tagger_candidate_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_candidate_state_ins AFTER INSERT ON public.tagger_candidate_state FOR EACH ROW EXECUTE FUNCTION public.tagger_candidate_state_changed();


--
-- Name: tagger_candidate_state tagger_candidate_state_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_candidate_state_upd AFTER UPDATE ON public.tagger_candidate_state FOR EACH ROW WHEN (((old.disposition IS DISTINCT FROM new.disposition) OR (old.reason IS DISTINCT FROM new.reason))) EXECUTE FUNCTION public.tagger_candidate_state_changed();


--
-- Name: tagger_content_head_execution tagger_content_head_execution_immutable; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_content_head_execution_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_content_head_execution FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_immutable();


--
-- Name: post tagger_delete_gt_before_post_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_delete_gt_before_post_delete BEFORE DELETE ON public.post FOR EACH ROW EXECUTE FUNCTION public.tagger_delete_gt_before_post_delete();


--
-- Name: tagger_execution_receipt tagger_execution_receipt_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_execution_receipt_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_execution_receipt FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_execution_receipt_immutable();


--
-- Name: tagger_found_error tagger_found_error_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_found_error_append_only BEFORE DELETE OR UPDATE ON public.tagger_found_error FOR EACH ROW EXECUTE FUNCTION public.tagger_found_error_append_only();


--
-- Name: tagger_gt_label tagger_gt_label_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_label_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_gt_label FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: post_learning_exclusion tagger_gt_state_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_del AFTER DELETE ON public.post_learning_exclusion REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_exclusion();


--
-- Name: post_tag_pin tagger_gt_state_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_del AFTER DELETE ON public.post_tag_pin REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_pin();


--
-- Name: tagger_gt_label tagger_gt_state_del; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_del AFTER DELETE ON public.tagger_gt_label REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_label();


--
-- Name: post_learning_exclusion tagger_gt_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_ins AFTER INSERT ON public.post_learning_exclusion REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_exclusion();


--
-- Name: post_tag_pin tagger_gt_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_ins AFTER INSERT ON public.post_tag_pin REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_pin();


--
-- Name: tagger_gt_label tagger_gt_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_ins AFTER INSERT ON public.tagger_gt_label REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_label();


--
-- Name: tagger_human_review_event tagger_gt_state_ins; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_ins AFTER INSERT ON public.tagger_human_review_event REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_review_event();


--
-- Name: post_tag_pin tagger_gt_state_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_upd AFTER UPDATE ON public.post_tag_pin REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_pin();


--
-- Name: tagger_gt_label tagger_gt_state_upd; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_gt_state_upd AFTER UPDATE ON public.tagger_gt_label REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_gt_on_label();


--
-- Name: tagger_head_candidate tagger_head_candidate_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_head_candidate_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_head_candidate FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_head_policy tagger_head_policy_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_head_policy_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_head_policy FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_head_policy tagger_head_policy_head_bytes; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_head_policy_head_bytes BEFORE INSERT OR UPDATE OF content_sha256 ON public.tagger_head_policy FOR EACH ROW EXECUTE FUNCTION public.tagger_head_policy_requires_head_bytes();


--
-- Name: tagger_human_review_event tagger_human_review_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_human_review_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_human_review_event FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_human_review_immutable();


--
-- Name: tagger_lifecycle_event tagger_lifecycle_event_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_lifecycle_event_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_lifecycle_event FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_measurement_anchor tagger_measurement_anchor_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_measurement_anchor_guard BEFORE INSERT ON public.tagger_measurement_anchor FOR EACH ROW EXECUTE FUNCTION public.tagger_measurement_anchor_guard();


--
-- Name: tagger_measurement_anchor tagger_measurement_anchor_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_measurement_anchor_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_measurement_anchor FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_measurement_immutable();


--
-- Name: tagger_measurement_evidence tagger_measurement_evidence_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_measurement_evidence_guard BEFORE INSERT ON public.tagger_measurement_evidence FOR EACH ROW EXECUTE FUNCTION public.tagger_measurement_evidence_guard();


--
-- Name: tagger_measurement_evidence tagger_measurement_evidence_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_measurement_evidence_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_measurement_evidence FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_measurement_immutable();


--
-- Name: tagger_node_head tagger_node_head_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_node_head_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_node_head FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_patch tagger_patch_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_patch_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_patch FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_qualification_evidence tagger_qualification_evidence_guard; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_qualification_evidence_guard BEFORE INSERT ON public.tagger_qualification_evidence FOR EACH ROW EXECUTE FUNCTION public.tagger_qualification_evidence_guard();


--
-- Name: tagger_qualification_evidence tagger_qualification_evidence_immutable; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_qualification_evidence_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_qualification_evidence FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_qualification_evidence_immutable();


--
-- Name: tagger_registration_request tagger_registration_request_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_registration_request_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_registration_request FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_review_registry_activation tagger_review_activation_immutable; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_review_activation_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_review_registry_activation FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_immutable();


--
-- Name: tagger_human_review_event tagger_review_answer_index; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_review_answer_index AFTER INSERT ON public.tagger_human_review_event FOR EACH ROW EXECUTE FUNCTION public.tagger_index_review_answer();


--
-- Name: tagger_review_set_member tagger_review_member_consistent; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE CONSTRAINT TRIGGER tagger_review_member_consistent AFTER INSERT ON public.tagger_review_set_member DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.tagger_review_set_consistent();


--
-- Name: tagger_review_set_member tagger_review_member_immutable; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_review_member_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_review_set_member FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_immutable();


--
-- Name: tagger_human_review_event tagger_review_set_completion; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_review_set_completion AFTER INSERT ON public.tagger_human_review_event REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_completion_on_event();


--
-- Name: tagger_review_set tagger_review_set_consistent; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE CONSTRAINT TRIGGER tagger_review_set_consistent AFTER INSERT ON public.tagger_review_set DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.tagger_review_set_consistent();


--
-- Name: tagger_review_set tagger_review_set_immutable; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_review_set_immutable BEFORE DELETE OR UPDATE OR TRUNCATE ON public.tagger_review_set FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_immutable();


--
-- Name: tagger_review_set tagger_review_set_index; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_review_set_index BEFORE INSERT OR UPDATE OF document ON public.tagger_review_set FOR EACH ROW EXECUTE FUNCTION public.tagger_index_review_set();


--
-- Name: tagger_human_review_event tagger_review_set_progress; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_review_set_progress AFTER INSERT ON public.tagger_human_review_event REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tagger_review_set_progress_on_event();


--
-- Name: tagger_tag_rule tagger_tag_rule_bind_tag; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER tagger_tag_rule_bind_tag BEFORE INSERT OR UPDATE ON public.tagger_tag_rule FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: tagger_tag_source tagger_tag_source_bind_tag; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER tagger_tag_source_bind_tag BEFORE INSERT ON public.tagger_tag_source FOR EACH ROW EXECUTE FUNCTION public.tagger_bind_tag();


--
-- Name: kura_node_setting_history trg_kura_node_history_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_kura_node_history_append_only BEFORE DELETE OR UPDATE ON public.kura_node_setting_history FOR EACH ROW EXECUTE FUNCTION public.kura_node_history_append_only();


--
-- Name: kura_node_setting_history trg_kura_node_history_no_truncate; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_kura_node_history_no_truncate BEFORE TRUNCATE ON public.kura_node_setting_history FOR EACH STATEMENT EXECUTE FUNCTION public.kura_node_history_append_only();


--
-- Name: kura_node trg_kura_node_no_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_kura_node_no_delete BEFORE DELETE ON public.kura_node FOR EACH ROW EXECUTE FUNCTION public.kura_node_no_delete();


--
-- Name: kura_task_event trg_kura_task_event_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_kura_task_event_append_only BEFORE DELETE OR UPDATE ON public.kura_task_event FOR EACH ROW EXECUTE FUNCTION public.kura_task_event_append_only();


--
-- Name: kura_task_event trg_kura_task_event_no_truncate; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_kura_task_event_no_truncate BEFORE TRUNCATE ON public.kura_task_event FOR EACH STATEMENT EXECUTE FUNCTION public.kura_task_event_append_only();


--
-- Name: post_source_declaration trg_post_source_declaration_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_post_source_declaration_append_only BEFORE DELETE OR UPDATE ON public.post_source_declaration FOR EACH ROW EXECUTE FUNCTION public.post_source_declaration_append_only();


--
-- Name: post_tag_audit trg_post_tag_audit_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_post_tag_audit_append_only BEFORE UPDATE ON public.post_tag_audit FOR EACH ROW EXECUTE FUNCTION public.post_tag_audit_append_only();


--
-- Name: post_tag trg_tag_post_count_del_stmt; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tag_post_count_del_stmt AFTER DELETE ON public.post_tag REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_post_count_del_stmt();


--
-- Name: post_tag trg_tag_post_count_ins_stmt; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tag_post_count_ins_stmt AFTER INSERT ON public.post_tag REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION public.tag_post_count_ins_stmt();


--
-- Name: tagger_config trg_tagger_config_governed; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_config_governed BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_config FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_gt_label trg_tagger_gt_label_governed; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_gt_label_governed BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_gt_label FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_head_candidate trg_tagger_head_candidate_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_head_candidate_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_head_candidate FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_lifecycle_event trg_tagger_lifecycle_event_edge; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_lifecycle_event_edge BEFORE INSERT ON public.tagger_lifecycle_event FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_lifecycle_event_edge_check();


--
-- Name: tagger_lifecycle_event trg_tagger_lifecycle_event_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_lifecycle_event_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_lifecycle_event FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_lifecycle_lock trg_tagger_lifecycle_lock_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_lifecycle_lock_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_lifecycle_lock FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_operation trg_tagger_operation_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_operation_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_operation FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_patch trg_tagger_patch_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_patch_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_patch FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_reconciler_state trg_tagger_reconciler_state_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_reconciler_state_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_reconciler_state FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_registration_request trg_tagger_registration_request_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_registration_request_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_registration_request FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_release_active trg_tagger_release_active_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_release_active_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_release_active FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_release trg_tagger_release_governed_insert; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_release_governed_insert BEFORE INSERT ON public.tagger_release FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_release trg_tagger_release_no_delete; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_release_no_delete BEFORE DELETE ON public.tagger_release FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_release_immutable();


--
-- Name: tagger_release trg_tagger_release_no_update; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_release_no_update BEFORE UPDATE ON public.tagger_release FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_release_immutable();


--
-- Name: tagger_sweep_run trg_tagger_sweep_run_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_sweep_run_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_sweep_run FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_worker_heartbeat trg_tagger_worker_heartbeat_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tagger_worker_heartbeat_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_worker_heartbeat FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_candidate_disposition trg_tcd_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tcd_append_only BEFORE DELETE OR UPDATE ON public.tagger_candidate_disposition FOR EACH ROW EXECUTE FUNCTION public.trg_tcd_append_only();


--
-- Name: tagger_candidate_disposition trg_tcd_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tcd_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_candidate_disposition FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_candidate_event trg_tce_append_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tce_append_only BEFORE DELETE OR UPDATE ON public.tagger_candidate_event FOR EACH ROW EXECUTE FUNCTION public.trg_tce_append_only();


--
-- Name: tagger_candidate_event trg_tce_governed_only; Type: TRIGGER; Schema: public; Owner: kura
--

CREATE TRIGGER trg_tce_governed_only BEFORE INSERT OR DELETE OR UPDATE ON public.tagger_candidate_event FOR EACH ROW EXECUTE FUNCTION public.trg_tagger_governed_only();


--
-- Name: tagger_tag_source trg_tts_append_only; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER trg_tts_append_only BEFORE DELETE OR UPDATE ON public.tagger_tag_source FOR EACH ROW EXECUTE FUNCTION public.trg_tts_append_only();


--
-- Name: tagger_tag_source trg_tts_no_truncate; Type: TRIGGER; Schema: public; Owner: kura_reconciler
--

CREATE TRIGGER trg_tts_no_truncate BEFORE TRUNCATE ON public.tagger_tag_source FOR EACH STATEMENT EXECUTE FUNCTION public.trg_tts_append_only();


--
-- Name: claim claim_actor_key_fkey; Type: FK CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.claim
    ADD CONSTRAINT claim_actor_key_fkey FOREIGN KEY (actor_key) REFERENCES claim_storage.actor(id);


--
-- Name: claim claim_post_id_fkey; Type: FK CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.claim
    ADD CONSTRAINT claim_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: claim claim_tag_id_fkey; Type: FK CONSTRAINT; Schema: claim_storage; Owner: kura
--

ALTER TABLE ONLY claim_storage.claim
    ADD CONSTRAINT claim_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: asset asset_blob_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset
    ADD CONSTRAINT asset_blob_id_fkey FOREIGN KEY (blob_id) REFERENCES collector_next.blob(id);


--
-- Name: asset_label_state asset_label_state_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset_label_state
    ADD CONSTRAINT asset_label_state_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: asset_label_state asset_label_state_policy_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.asset_label_state
    ADD CONSTRAINT asset_label_state_policy_id_fkey FOREIGN KEY (policy_id) REFERENCES collector_next.label_policy(id);


--
-- Name: blob_location blob_location_blob_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.blob_location
    ADD CONSTRAINT blob_location_blob_id_fkey FOREIGN KEY (blob_id) REFERENCES collector_next.blob(id);


--
-- Name: collection_entry collection_entry_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection_entry
    ADD CONSTRAINT collection_entry_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: collection_entry collection_entry_owner_id_collection_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.collection_entry
    ADD CONSTRAINT collection_entry_owner_id_collection_id_fkey FOREIGN KEY (owner_id, collection_id) REFERENCES collector_next.collection(owner_id, id);


--
-- Name: import_item import_item_owner_id_collection_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_item
    ADD CONSTRAINT import_item_owner_id_collection_id_fkey FOREIGN KEY (owner_id, collection_id) REFERENCES collector_next.collection(owner_id, id);


--
-- Name: import_item import_item_owner_id_operation_key_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.import_item
    ADD CONSTRAINT import_item_owner_id_operation_key_fkey FOREIGN KEY (owner_id, operation_key) REFERENCES collector_next.import_operation(owner_id, request_key);


--
-- Name: label_head label_head_asset_id_tag_id_observation_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_head
    ADD CONSTRAINT label_head_asset_id_tag_id_observation_id_fkey FOREIGN KEY (asset_id, tag_id, observation_id) REFERENCES collector_next.label_observation(asset_id, tag_id, id);


--
-- Name: label_head label_head_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_head
    ADD CONSTRAINT label_head_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: label_observation label_observation_asset_id_tag_id_based_on_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_asset_id_tag_id_based_on_id_fkey FOREIGN KEY (asset_id, tag_id, based_on_id) REFERENCES collector_next.label_observation(asset_id, tag_id, id);


--
-- Name: label_observation label_observation_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: label_observation label_observation_owner_id_producer_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_owner_id_producer_id_fkey FOREIGN KEY (owner_id, producer_id) REFERENCES collector_next.label_producer(owner_id, id);


--
-- Name: label_observation label_observation_owner_id_request_key_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_owner_id_request_key_fkey FOREIGN KEY (owner_id, request_key) REFERENCES collector_next.label_operation(owner_id, request_key);


--
-- Name: label_observation label_observation_owner_id_tag_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_observation
    ADD CONSTRAINT label_observation_owner_id_tag_id_fkey FOREIGN KEY (owner_id, tag_id) REFERENCES collector_next.tag(owner_id, id);


--
-- Name: label_operation label_operation_owner_id_producer_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_operation
    ADD CONSTRAINT label_operation_owner_id_producer_id_fkey FOREIGN KEY (owner_id, producer_id) REFERENCES collector_next.label_producer(owner_id, id);


--
-- Name: label_operation label_operation_policy_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_operation
    ADD CONSTRAINT label_operation_policy_id_fkey FOREIGN KEY (policy_id) REFERENCES collector_next.label_policy(id);


--
-- Name: label_producer label_producer_kind_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_producer
    ADD CONSTRAINT label_producer_kind_id_fkey FOREIGN KEY (kind_id) REFERENCES collector_next.label_producer_kind(id);


--
-- Name: label_target label_target_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_target
    ADD CONSTRAINT label_target_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: label_target label_target_owner_id_request_key_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.label_target
    ADD CONSTRAINT label_target_owner_id_request_key_fkey FOREIGN KEY (owner_id, request_key) REFERENCES collector_next.label_operation(owner_id, request_key);


--
-- Name: media_current media_current_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.media_current
    ADD CONSTRAINT media_current_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES collector_next.asset(id);


--
-- Name: media_current media_current_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.media_current
    ADD CONSTRAINT media_current_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: receipt receipt_entry_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.receipt
    ADD CONSTRAINT receipt_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES collector_next.collection_entry(id);


--
-- Name: receipt receipt_owner_id_asset_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.receipt
    ADD CONSTRAINT receipt_owner_id_asset_id_fkey FOREIGN KEY (owner_id, asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: tag_usage tag_representative_owner; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag_usage
    ADD CONSTRAINT tag_representative_owner FOREIGN KEY (owner_id, representative_asset_id) REFERENCES collector_next.asset(owner_id, id);


--
-- Name: tag_usage tag_usage_owner_id_tag_id_fkey; Type: FK CONSTRAINT; Schema: collector_next; Owner: kura
--

ALTER TABLE ONLY collector_next.tag_usage
    ADD CONSTRAINT tag_usage_owner_id_tag_id_fkey FOREIGN KEY (owner_id, tag_id) REFERENCES collector_next.tag(owner_id, id);


--
-- Name: age_answer age_answer_answered_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer
    ADD CONSTRAINT age_answer_answered_by_user_id_fkey FOREIGN KEY (answered_by_user_id) REFERENCES public.kura_owner(user_id);


--
-- Name: age_answer age_answer_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer
    ADD CONSTRAINT age_answer_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: age_answer age_answer_question_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer
    ADD CONSTRAINT age_answer_question_id_fkey FOREIGN KEY (question_id) REFERENCES public.age_question(id);


--
-- Name: age_answer_retraction age_answer_retraction_answer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer_retraction
    ADD CONSTRAINT age_answer_retraction_answer_id_fkey FOREIGN KEY (answer_id) REFERENCES public.age_answer(id);


--
-- Name: age_answer_retraction age_answer_retraction_retracted_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer_retraction
    ADD CONSTRAINT age_answer_retraction_retracted_by_user_id_fkey FOREIGN KEY (retracted_by_user_id) REFERENCES public.kura_owner(user_id);


--
-- Name: age_answer age_answer_supersedes_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_answer
    ADD CONSTRAINT age_answer_supersedes_fkey FOREIGN KEY (supersedes) REFERENCES public.age_answer(id);


--
-- Name: age_question age_question_asked_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question
    ADD CONSTRAINT age_question_asked_by_user_id_fkey FOREIGN KEY (asked_by_user_id) REFERENCES public."user"(id);


--
-- Name: age_question age_question_closed_by_answer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question
    ADD CONSTRAINT age_question_closed_by_answer_id_fkey FOREIGN KEY (closed_by_answer_id) REFERENCES public.age_answer(id);


--
-- Name: age_question age_question_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question
    ADD CONSTRAINT age_question_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: age_question age_question_withdrawn_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_question
    ADD CONSTRAINT age_question_withdrawn_by_user_id_fkey FOREIGN KEY (withdrawn_by_user_id) REFERENCES public."user"(id);


--
-- Name: age_state age_state_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_state
    ADD CONSTRAINT age_state_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: age_tag_score age_tag_score_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.age_tag_score
    ADD CONSTRAINT age_tag_score_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.age_tag(tag_id) ON DELETE CASCADE;


--
-- Name: censor_annotation censor_annotation_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation
    ADD CONSTRAINT censor_annotation_created_by_fkey FOREIGN KEY (created_by) REFERENCES public."user"(id) ON DELETE SET NULL;


--
-- Name: censor_annotation censor_annotation_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation
    ADD CONSTRAINT censor_annotation_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: censor_annotation censor_annotation_supersedes_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_annotation
    ADD CONSTRAINT censor_annotation_supersedes_id_fkey FOREIGN KEY (supersedes_id) REFERENCES public.censor_annotation(id) ON DELETE SET NULL;


--
-- Name: censor_pair_search censor_pair_search_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair_search
    ADD CONSTRAINT censor_pair_search_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: censor_pair_search_scope censor_pair_search_scope_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_pair_search_scope
    ADD CONSTRAINT censor_pair_search_scope_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE CASCADE;


--
-- Name: censor_trained_post censor_trained_post_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_trained_post
    ADD CONSTRAINT censor_trained_post_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: censor_twin_verdict censor_twin_verdict_batch_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_twin_verdict
    ADD CONSTRAINT censor_twin_verdict_batch_fkey FOREIGN KEY (batch) REFERENCES public.censor_twin_batch(batch);


--
-- Name: censor_twin_verdict censor_twin_verdict_censored_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_twin_verdict
    ADD CONSTRAINT censor_twin_verdict_censored_post_id_fkey FOREIGN KEY (censored_post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: censor_twin_verdict censor_twin_verdict_uncensored_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.censor_twin_verdict
    ADD CONSTRAINT censor_twin_verdict_uncensored_post_id_fkey FOREIGN KEY (uncensored_post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: character_age_answer character_age_answer_answered_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_answer
    ADD CONSTRAINT character_age_answer_answered_by_user_id_fkey FOREIGN KEY (answered_by_user_id) REFERENCES public.kura_owner(user_id);


--
-- Name: character_age_answer character_age_answer_character_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_answer
    ADD CONSTRAINT character_age_answer_character_key_fkey FOREIGN KEY (character_key) REFERENCES public.kura_character(key);


--
-- Name: character_age_answer character_age_answer_question_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_answer
    ADD CONSTRAINT character_age_answer_question_id_fkey FOREIGN KEY (question_id) REFERENCES public.character_age_question(id);


--
-- Name: character_age_question character_age_question_asked_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_question
    ADD CONSTRAINT character_age_question_asked_by_user_id_fkey FOREIGN KEY (asked_by_user_id) REFERENCES public."user"(id);


--
-- Name: character_age_question character_age_question_character_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_question
    ADD CONSTRAINT character_age_question_character_key_fkey FOREIGN KEY (character_key) REFERENCES public.kura_character(key);


--
-- Name: character_age_question character_age_question_withdrawn_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_age_question
    ADD CONSTRAINT character_age_question_withdrawn_by_user_id_fkey FOREIGN KEY (withdrawn_by_user_id) REFERENCES public."user"(id);


--
-- Name: character_candidate_move_undo character_candidate_move_undo_move_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate_move_undo
    ADD CONSTRAINT character_candidate_move_undo_move_id_fkey FOREIGN KEY (move_id) REFERENCES public.character_candidate_move(id);


--
-- Name: character_candidate character_candidate_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate
    ADD CONSTRAINT character_candidate_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: character_candidate character_candidate_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_candidate
    ADD CONSTRAINT character_candidate_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: character_era character_era_character_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_era
    ADD CONSTRAINT character_era_character_key_fkey FOREIGN KEY (character_key) REFERENCES public.kura_character(key);


--
-- Name: character_words_family character_words_family_character_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.character_words_family
    ADD CONSTRAINT character_words_family_character_key_fkey FOREIGN KEY (character_key) REFERENCES public.kura_character(key);


--
-- Name: collection collection_kind_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.collection
    ADD CONSTRAINT collection_kind_fkey FOREIGN KEY (kind) REFERENCES public.link_kind(kind);


--
-- Name: collection collection_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.collection
    ADD CONSTRAINT collection_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.collection(id) ON DELETE SET NULL;


--
-- Name: dashboard_feedback dashboard_feedback_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.dashboard_feedback
    ADD CONSTRAINT dashboard_feedback_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id);


--
-- Name: human_login_key human_login_key_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.human_login_key
    ADD CONSTRAINT human_login_key_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id);


--
-- Name: observation human_observation_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.observation
    ADD CONSTRAINT human_observation_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: observation human_observation_retracts_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.observation
    ADD CONSTRAINT human_observation_retracts_id_fkey FOREIGN KEY (retracts_id) REFERENCES public.observation(id);


--
-- Name: kura_character_lora kura_character_lora_character_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character_lora
    ADD CONSTRAINT kura_character_lora_character_key_fkey FOREIGN KEY (character_key) REFERENCES public.kura_character(key);


--
-- Name: kura_character_lora kura_character_lora_lora_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character_lora
    ADD CONSTRAINT kura_character_lora_lora_asset_id_fkey FOREIGN KEY (lora_asset_id) REFERENCES public.lora_asset(id);


--
-- Name: kura_character kura_character_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_character
    ADD CONSTRAINT kura_character_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE SET NULL;


--
-- Name: kura_node_role kura_node_role_machine_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_role
    ADD CONSTRAINT kura_node_role_machine_fkey FOREIGN KEY (machine) REFERENCES public.kura_node(machine);


--
-- Name: kura_node_setting kura_node_setting_machine_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_setting
    ADD CONSTRAINT kura_node_setting_machine_fkey FOREIGN KEY (machine) REFERENCES public.kura_node(machine);


--
-- Name: kura_node_setting kura_node_setting_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_node_setting
    ADD CONSTRAINT kura_node_setting_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.kura_task(id);


--
-- Name: kura_owner kura_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_owner
    ADD CONSTRAINT kura_owner_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id);


--
-- Name: kura_task kura_task_cause_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task
    ADD CONSTRAINT kura_task_cause_fkey FOREIGN KEY (cause) REFERENCES public.kura_task_cause(key);


--
-- Name: kura_task_event kura_task_event_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_event
    ADD CONSTRAINT kura_task_event_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.kura_task(id);


--
-- Name: kura_task kura_task_fixes_cause_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task
    ADD CONSTRAINT kura_task_fixes_cause_fkey FOREIGN KEY (fixes_cause) REFERENCES public.kura_task_cause(key);


--
-- Name: kura_task_owner_action kura_task_owner_action_wait_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_owner_action
    ADD CONSTRAINT kura_task_owner_action_wait_id_fkey FOREIGN KEY (wait_id) REFERENCES public.kura_task_wait(id) ON DELETE CASCADE;


--
-- Name: kura_task_wait kura_task_wait_on_task_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_wait
    ADD CONSTRAINT kura_task_wait_on_task_fkey FOREIGN KEY (on_task) REFERENCES public.kura_task(id);


--
-- Name: kura_task_wait kura_task_wait_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task_wait
    ADD CONSTRAINT kura_task_wait_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.kura_task(id);


--
-- Name: kura_task kura_task_withdrawn_superseded_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.kura_task
    ADD CONSTRAINT kura_task_withdrawn_superseded_by_fkey FOREIGN KEY (withdrawn_superseded_by) REFERENCES public.kura_task(id);


--
-- Name: lora_concept lora_concept_lora_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_concept
    ADD CONSTRAINT lora_concept_lora_id_fkey FOREIGN KEY (lora_id) REFERENCES public.lora_asset(id) ON DELETE CASCADE;


--
-- Name: lora_deployment lora_deployment_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_deployment
    ADD CONSTRAINT lora_deployment_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_evaluation lora_evaluation_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_evaluation
    ADD CONSTRAINT lora_evaluation_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id) ON DELETE CASCADE;


--
-- Name: lora_evaluation lora_evaluation_compared_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_evaluation
    ADD CONSTRAINT lora_evaluation_compared_asset_id_fkey FOREIGN KEY (compared_asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_file_digest lora_file_digest_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_file_digest
    ADD CONSTRAINT lora_file_digest_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_gate lora_gate_set_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_gate
    ADD CONSTRAINT lora_gate_set_id_fkey FOREIGN KEY (set_id) REFERENCES public.lora_teacher_set(id) ON DELETE CASCADE;


--
-- Name: lora_generation lora_generation_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation
    ADD CONSTRAINT lora_generation_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_generation lora_generation_check_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation
    ADD CONSTRAINT lora_generation_check_pool_id_fkey FOREIGN KEY (check_pool_id) REFERENCES public.pool(id);


--
-- Name: lora_generation lora_generation_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation
    ADD CONSTRAINT lora_generation_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id);


--
-- Name: lora_generation lora_generation_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_generation
    ADD CONSTRAINT lora_generation_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.lora_training_run(id);


--
-- Name: lora_post lora_post_concept_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_post
    ADD CONSTRAINT lora_post_concept_id_fkey FOREIGN KEY (concept_id) REFERENCES public.lora_concept(id) ON DELETE SET NULL;


--
-- Name: lora_post lora_post_lora_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_post
    ADD CONSTRAINT lora_post_lora_id_fkey FOREIGN KEY (lora_id) REFERENCES public.lora_asset(id) ON DELETE CASCADE;


--
-- Name: lora_recipe lora_recipe_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe
    ADD CONSTRAINT lora_recipe_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_recipe lora_recipe_parent_recipe_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_recipe
    ADD CONSTRAINT lora_recipe_parent_recipe_id_fkey FOREIGN KEY (parent_recipe_id) REFERENCES public.lora_recipe(id);


--
-- Name: lora_run_metric lora_run_metric_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_run_metric
    ADD CONSTRAINT lora_run_metric_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.lora_training_run(id) ON DELETE CASCADE;


--
-- Name: lora_scope_stat lora_scope_stat_policy_version_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_scope_stat
    ADD CONSTRAINT lora_scope_stat_policy_version_fkey FOREIGN KEY (policy_version) REFERENCES public.lora_policy(version);


--
-- Name: lora_teacher_member lora_teacher_member_set_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_member
    ADD CONSTRAINT lora_teacher_member_set_id_fkey FOREIGN KEY (set_id) REFERENCES public.lora_teacher_set(id) ON DELETE CASCADE;


--
-- Name: lora_teacher_set lora_teacher_set_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set
    ADD CONSTRAINT lora_teacher_set_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id);


--
-- Name: lora_teacher_set lora_teacher_set_policy_version_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set
    ADD CONSTRAINT lora_teacher_set_policy_version_fkey FOREIGN KEY (policy_version) REFERENCES public.lora_policy(version);


--
-- Name: lora_teacher_set lora_teacher_set_recipe_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_teacher_set
    ADD CONSTRAINT lora_teacher_set_recipe_id_fkey FOREIGN KEY (recipe_id) REFERENCES public.lora_recipe(id);


--
-- Name: lora_training_run lora_training_run_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.lora_training_run
    ADD CONSTRAINT lora_training_run_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.lora_asset(id) ON DELETE CASCADE;


--
-- Name: pool pool_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool
    ADD CONSTRAINT pool_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.pool_category(id);


--
-- Name: pool pool_cover_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool
    ADD CONSTRAINT pool_cover_post_id_fkey FOREIGN KEY (cover_post_id) REFERENCES public.post(id) ON DELETE SET NULL;


--
-- Name: pool_name pool_name_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_name
    ADD CONSTRAINT pool_name_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id);


--
-- Name: pool_post pool_post_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_post
    ADD CONSTRAINT pool_post_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE CASCADE;


--
-- Name: pool_post pool_post_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_post
    ADD CONSTRAINT pool_post_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: pool_state pool_state_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_state
    ADD CONSTRAINT pool_state_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE CASCADE;


--
-- Name: pool_url pool_url_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.pool_url
    ADD CONSTRAINT pool_url_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE CASCADE;


--
-- Name: post_archive post_archive_batch_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_archive
    ADD CONSTRAINT post_archive_batch_fkey FOREIGN KEY (batch) REFERENCES public.censor_twin_batch(batch);


--
-- Name: post_archive post_archive_pair_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_archive
    ADD CONSTRAINT post_archive_pair_id_fkey FOREIGN KEY (pair_id) REFERENCES public.censor_pair(id) ON DELETE SET NULL;


--
-- Name: post_archive post_archive_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_archive
    ADD CONSTRAINT post_archive_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_archive post_archive_twin_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_archive
    ADD CONSTRAINT post_archive_twin_post_id_fkey FOREIGN KEY (twin_post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_category_count_category post_category_count_category_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_category_count_category
    ADD CONSTRAINT post_category_count_category_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.tag_category(id) ON DELETE CASCADE;


--
-- Name: post_category_count post_category_count_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_category_count
    ADD CONSTRAINT post_category_count_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.post_category_count_category(category_id) ON DELETE CASCADE;


--
-- Name: post_censor_review post_censor_review_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_censor_review
    ADD CONSTRAINT post_censor_review_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_censor_review post_censor_review_reviewed_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_censor_review
    ADD CONSTRAINT post_censor_review_reviewed_by_fkey FOREIGN KEY (reviewed_by) REFERENCES public."user"(id) ON DELETE SET NULL;


--
-- Name: post_character_count_0247 post_character_count_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_character_count_0247
    ADD CONSTRAINT post_character_count_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_collection post_collection_collection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_collection
    ADD CONSTRAINT post_collection_collection_id_fkey FOREIGN KEY (collection_id) REFERENCES public.collection(id) ON DELETE CASCADE;


--
-- Name: post post_duplicate_of_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post
    ADD CONSTRAINT post_duplicate_of_fkey FOREIGN KEY (duplicate_of) REFERENCES public.post(id) ON DELETE RESTRICT;


--
-- Name: post_favorite post_favorite_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_favorite
    ADD CONSTRAINT post_favorite_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id);


--
-- Name: post_favorite post_favorite_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_favorite
    ADD CONSTRAINT post_favorite_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id);


--
-- Name: post_learning_exclusion post_learning_exclusion_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_learning_exclusion
    ADD CONSTRAINT post_learning_exclusion_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: post_link post_link_kind_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_link
    ADD CONSTRAINT post_link_kind_fkey FOREIGN KEY (kind) REFERENCES public.link_kind(kind);


--
-- Name: post_listing post_listing_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_listing
    ADD CONSTRAINT post_listing_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: post post_primary_pool_fk; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post
    ADD CONSTRAINT post_primary_pool_fk FOREIGN KEY (primary_pool_id) REFERENCES public.pool(id) ON DELETE SET NULL;


--
-- Name: post_rendition post_rendition_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_rendition
    ADD CONSTRAINT post_rendition_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: post_rendition post_rendition_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_rendition
    ADD CONSTRAINT post_rendition_sha256_fkey FOREIGN KEY (sha256) REFERENCES public.rendition_object(sha256);


--
-- Name: post_tag_audit post_tag_audit_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_audit
    ADD CONSTRAINT post_tag_audit_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_tag_audit post_tag_audit_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_audit
    ADD CONSTRAINT post_tag_audit_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: post_tag_pin_machine post_tag_pin_machine_post_id_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_pin_machine
    ADD CONSTRAINT post_tag_pin_machine_post_id_tag_id_fkey FOREIGN KEY (post_id, tag_id) REFERENCES public.post_tag_pin(post_id, tag_id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: post_tag_pin post_tag_pin_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_pin
    ADD CONSTRAINT post_tag_pin_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: post_tag_pin post_tag_pin_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag_pin
    ADD CONSTRAINT post_tag_pin_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: post_tag post_tag_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag
    ADD CONSTRAINT post_tag_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE NOT VALID;


--
-- Name: post_tag post_tag_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_tag
    ADD CONSTRAINT post_tag_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: post_tagging_work post_tagging_work_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.post_tagging_work
    ADD CONSTRAINT post_tagging_work_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: post post_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post
    ADD CONSTRAINT post_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id) ON DELETE SET NULL;


--
-- Name: post_variant post_variant_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_variant
    ADD CONSTRAINT post_variant_created_by_fkey FOREIGN KEY (created_by) REFERENCES public."user"(id) ON DELETE SET NULL;


--
-- Name: post_variant post_variant_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.post_variant
    ADD CONSTRAINT post_variant_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: ruling ruling_recorded_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling
    ADD CONSTRAINT ruling_recorded_by_user_id_fkey FOREIGN KEY (recorded_by_user_id) REFERENCES public."user"(id);


--
-- Name: ruling ruling_supersedes_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling
    ADD CONSTRAINT ruling_supersedes_fkey FOREIGN KEY (supersedes) REFERENCES public.ruling(id);


--
-- Name: ruling ruling_topic_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.ruling
    ADD CONSTRAINT ruling_topic_fkey FOREIGN KEY (topic) REFERENCES public.ruling_topic(topic);


--
-- Name: tag tag_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag
    ADD CONSTRAINT tag_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.tag_category(id);


--
-- Name: tag_group_member tag_group_member_group_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_member
    ADD CONSTRAINT tag_group_member_group_fkey FOREIGN KEY (group_name) REFERENCES public.tag_group(name);


--
-- Name: tag_group_member tag_group_member_tag_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_member
    ADD CONSTRAINT tag_group_member_tag_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tag_group_member tag_group_member_user_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_group_member
    ADD CONSTRAINT tag_group_member_user_fkey FOREIGN KEY (recorded_by_user_id) REFERENCES public."user"(id);


--
-- Name: tag_implication tag_implication_child_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_implication
    ADD CONSTRAINT tag_implication_child_id_fkey FOREIGN KEY (child_id) REFERENCES public.tag(id);


--
-- Name: tag_implication tag_implication_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_implication
    ADD CONSTRAINT tag_implication_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.tag(id);


--
-- Name: tag_link tag_link_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_link
    ADD CONSTRAINT tag_link_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE SET NULL;


--
-- Name: tag_link tag_link_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_link
    ADD CONSTRAINT tag_link_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tag_localization tag_localization_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_localization
    ADD CONSTRAINT tag_localization_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tag_name tag_name_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_name
    ADD CONSTRAINT tag_name_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tag_pin_inventory tag_pin_inventory_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_pin_inventory
    ADD CONSTRAINT tag_pin_inventory_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: tag_policy tag_policy_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_policy
    ADD CONSTRAINT tag_policy_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tag_quarantine tag_quarantine_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_quarantine
    ADD CONSTRAINT tag_quarantine_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tag_relation tag_relation_a_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_relation
    ADD CONSTRAINT tag_relation_a_tag_id_fkey FOREIGN KEY (a_tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tag_relation tag_relation_b_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tag_relation
    ADD CONSTRAINT tag_relation_b_tag_id_fkey FOREIGN KEY (b_tag_id) REFERENCES public.tag(id) ON DELETE CASCADE;


--
-- Name: tagger_auto_exclude_pool tagger_auto_exclude_pool_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_auto_exclude_pool
    ADD CONSTRAINT tagger_auto_exclude_pool_pool_id_fkey FOREIGN KEY (pool_id) REFERENCES public.pool(id) ON DELETE CASCADE;


--
-- Name: tagger_candidate_disposition tagger_candidate_disposition_supersedes_seq_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_disposition
    ADD CONSTRAINT tagger_candidate_disposition_supersedes_seq_fkey FOREIGN KEY (supersedes_seq) REFERENCES public.tagger_candidate_disposition(seq);


--
-- Name: tagger_candidate_disposition tagger_candidate_disposition_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_disposition
    ADD CONSTRAINT tagger_candidate_disposition_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_candidate_evaluation tagger_candidate_evaluation_queue_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_candidate_evaluation
    ADD CONSTRAINT tagger_candidate_evaluation_queue_sha256_fkey FOREIGN KEY (queue_sha256) REFERENCES public.tagger_review_set(queue_sha256);


--
-- Name: tagger_candidate_event tagger_candidate_event_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_candidate_event
    ADD CONSTRAINT tagger_candidate_event_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_evaluation_audit tagger_evaluation_audit_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_evaluation_audit
    ADD CONSTRAINT tagger_evaluation_audit_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.tagger_human_review_event(id);


--
-- Name: tagger_gt_label tagger_gt_label_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label
    ADD CONSTRAINT tagger_gt_label_post_id_fkey FOREIGN KEY (post_id) REFERENCES public.post(id) ON DELETE CASCADE;


--
-- Name: tagger_gt_label tagger_gt_label_source_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label
    ADD CONSTRAINT tagger_gt_label_source_pool_id_fkey FOREIGN KEY (source_pool_id) REFERENCES public.pool(id);


--
-- Name: tagger_gt_label tagger_gt_label_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_label
    ADD CONSTRAINT tagger_gt_label_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_gt_withheld tagger_gt_withheld_tag_id_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_gt_withheld
    ADD CONSTRAINT tagger_gt_withheld_tag_id_post_id_fkey FOREIGN KEY (tag_id, post_id) REFERENCES public.tagger_gt_label(tag_id, post_id) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: tagger_head_candidate tagger_head_candidate_promoted_patch_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_candidate
    ADD CONSTRAINT tagger_head_candidate_promoted_patch_id_fkey FOREIGN KEY (promoted_patch_id) REFERENCES public.tagger_patch(id);


--
-- Name: tagger_head_candidate tagger_head_candidate_source_pool_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_candidate
    ADD CONSTRAINT tagger_head_candidate_source_pool_id_fkey FOREIGN KEY (source_pool_id) REFERENCES public.pool(id) ON DELETE SET NULL;


--
-- Name: tagger_head_candidate tagger_head_candidate_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_candidate
    ADD CONSTRAINT tagger_head_candidate_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_head_policy tagger_head_policy_content_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_policy
    ADD CONSTRAINT tagger_head_policy_content_sha256_fkey FOREIGN KEY (content_sha256) REFERENCES public.tagger_artifact(content_sha256);


--
-- Name: tagger_head_policy tagger_head_policy_patch_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_policy
    ADD CONSTRAINT tagger_head_policy_patch_fkey FOREIGN KEY (tag_id, patch_version) REFERENCES public.tagger_patch(tag_id, version) ON DELETE CASCADE;


--
-- Name: tagger_head_policy tagger_head_policy_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_head_policy
    ADD CONSTRAINT tagger_head_policy_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_learning_execution_event tagger_learning_execution_event_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_execution_event
    ADD CONSTRAINT tagger_learning_execution_event_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.tagger_learning_execution(event_id);


--
-- Name: tagger_learning_execution tagger_learning_execution_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_execution
    ADD CONSTRAINT tagger_learning_execution_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.tagger_lifecycle_event(id);


--
-- Name: tagger_learning_execution tagger_learning_execution_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_execution
    ADD CONSTRAINT tagger_learning_execution_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_learning_forgiveness tagger_learning_forgiveness_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_learning_forgiveness
    ADD CONSTRAINT tagger_learning_forgiveness_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.tagger_lifecycle_event(id);


--
-- Name: tagger_lifecycle_event tagger_lifecycle_event_from_stage_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_event
    ADD CONSTRAINT tagger_lifecycle_event_from_stage_fkey FOREIGN KEY (from_stage) REFERENCES public.tagger_stage(stage);


--
-- Name: tagger_lifecycle_event tagger_lifecycle_event_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_event
    ADD CONSTRAINT tagger_lifecycle_event_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_lifecycle_event tagger_lifecycle_event_to_stage_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_lifecycle_event
    ADD CONSTRAINT tagger_lifecycle_event_to_stage_fkey FOREIGN KEY (to_stage) REFERENCES public.tagger_stage(stage);


--
-- Name: tagger_measurement_evidence tagger_measurement_evidence_measurement_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_measurement_evidence
    ADD CONSTRAINT tagger_measurement_evidence_measurement_sha256_fkey FOREIGN KEY (measurement_sha256) REFERENCES public.tagger_measurement_anchor(measurement_sha256);


--
-- Name: tagger_node_head tagger_node_head_content_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_node_head
    ADD CONSTRAINT tagger_node_head_content_sha256_fkey FOREIGN KEY (content_sha256) REFERENCES public.tagger_artifact(content_sha256);


--
-- Name: tagger_node_head tagger_node_head_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_node_head
    ADD CONSTRAINT tagger_node_head_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_node_state tagger_node_state_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_node_state
    ADD CONSTRAINT tagger_node_state_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: tagger_patch tagger_patch_first_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_patch
    ADD CONSTRAINT tagger_patch_first_release_id_fkey FOREIGN KEY (first_release_id) REFERENCES public.tagger_release(id);


--
-- Name: tagger_patch tagger_patch_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_patch
    ADD CONSTRAINT tagger_patch_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_qualification_evidence tagger_qualification_evidence_registration_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_qualification_evidence
    ADD CONSTRAINT tagger_qualification_evidence_registration_id_fkey FOREIGN KEY (registration_id) REFERENCES public.tagger_registration_request(id);


--
-- Name: tagger_registration_request tagger_registration_request_promoted_patch_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_registration_request
    ADD CONSTRAINT tagger_registration_request_promoted_patch_id_fkey FOREIGN KEY (promoted_patch_id) REFERENCES public.tagger_patch(id);


--
-- Name: tagger_registration_request tagger_registration_request_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_registration_request
    ADD CONSTRAINT tagger_registration_request_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_release_active tagger_release_active_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_active
    ADD CONSTRAINT tagger_release_active_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: tagger_release_admissibility tagger_release_admissibility_release_digest_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_admissibility
    ADD CONSTRAINT tagger_release_admissibility_release_digest_fkey FOREIGN KEY (release_digest) REFERENCES public.tagger_release_manifest(release_digest);


--
-- Name: tagger_release_component tagger_release_component_content_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_component
    ADD CONSTRAINT tagger_release_component_content_sha256_fkey FOREIGN KEY (content_sha256) REFERENCES public.tagger_artifact(content_sha256);


--
-- Name: tagger_release_component tagger_release_component_release_digest_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_component
    ADD CONSTRAINT tagger_release_component_release_digest_fkey FOREIGN KEY (release_digest) REFERENCES public.tagger_release_manifest(release_digest);


--
-- Name: tagger_release_manifest tagger_release_manifest_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_release_manifest
    ADD CONSTRAINT tagger_release_manifest_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: tagger_review_lora_origin tagger_review_lora_origin_queue_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_lora_origin
    ADD CONSTRAINT tagger_review_lora_origin_queue_sha256_fkey FOREIGN KEY (queue_sha256) REFERENCES public.tagger_review_set(queue_sha256);


--
-- Name: tagger_review_member_answer tagger_review_member_answer_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_member_answer
    ADD CONSTRAINT tagger_review_member_answer_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.tagger_human_review_event(id);


--
-- Name: tagger_review_member_answer tagger_review_member_answer_queue_sha256_post_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_member_answer
    ADD CONSTRAINT tagger_review_member_answer_queue_sha256_post_id_fkey FOREIGN KEY (queue_sha256, post_id) REFERENCES public.tagger_review_set_member(queue_sha256, post_id);


--
-- Name: tagger_review_set_member tagger_review_set_member_queue_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set_member
    ADD CONSTRAINT tagger_review_set_member_queue_sha256_fkey FOREIGN KEY (queue_sha256) REFERENCES public.tagger_review_set(queue_sha256);


--
-- Name: tagger_review_set_retirement tagger_review_set_retirement_queue_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set_retirement
    ADD CONSTRAINT tagger_review_set_retirement_queue_sha256_fkey FOREIGN KEY (queue_sha256) REFERENCES public.tagger_review_set(queue_sha256);


--
-- Name: tagger_review_set tagger_review_set_supersedes_queue_sha256_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set
    ADD CONSTRAINT tagger_review_set_supersedes_queue_sha256_fkey FOREIGN KEY (supersedes_queue_sha256) REFERENCES public.tagger_review_set(queue_sha256);


--
-- Name: tagger_review_set tagger_review_set_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_review_set
    ADD CONSTRAINT tagger_review_set_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_stage_transition tagger_stage_transition_from_stage_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage_transition
    ADD CONSTRAINT tagger_stage_transition_from_stage_fkey FOREIGN KEY (from_stage) REFERENCES public.tagger_stage(stage);


--
-- Name: tagger_stage_transition tagger_stage_transition_to_stage_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_stage_transition
    ADD CONSTRAINT tagger_stage_transition_to_stage_fkey FOREIGN KEY (to_stage) REFERENCES public.tagger_stage(stage);


--
-- Name: tagger_sweep_run tagger_sweep_run_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_sweep_run
    ADD CONSTRAINT tagger_sweep_run_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: tagger_tag_exclusion tagger_tag_exclusion_condition_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_exclusion
    ADD CONSTRAINT tagger_tag_exclusion_condition_fkey FOREIGN KEY (condition) REFERENCES public.tagger_tag_condition(name);


--
-- Name: tagger_tag_exclusion tagger_tag_exclusion_tag_a_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_exclusion
    ADD CONSTRAINT tagger_tag_exclusion_tag_a_id_fkey FOREIGN KEY (tag_a_id) REFERENCES public.tag(id);


--
-- Name: tagger_tag_exclusion tagger_tag_exclusion_tag_b_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_exclusion
    ADD CONSTRAINT tagger_tag_exclusion_tag_b_id_fkey FOREIGN KEY (tag_b_id) REFERENCES public.tag(id);


--
-- Name: tagger_tag_rule tagger_tag_rule_condition_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_rule
    ADD CONSTRAINT tagger_tag_rule_condition_fkey FOREIGN KEY (condition) REFERENCES public.tagger_tag_condition(name);


--
-- Name: tagger_tag_rule tagger_tag_rule_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_tag_rule
    ADD CONSTRAINT tagger_tag_rule_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_tag_source tagger_tag_source_supersedes_seq_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_tag_source
    ADD CONSTRAINT tagger_tag_source_supersedes_seq_fkey FOREIGN KEY (supersedes_seq) REFERENCES public.tagger_tag_source(seq);


--
-- Name: tagger_tag_source tagger_tag_source_tag_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura_reconciler
--

ALTER TABLE ONLY public.tagger_tag_source
    ADD CONSTRAINT tagger_tag_source_tag_id_fkey FOREIGN KEY (tag_id) REFERENCES public.tag(id);


--
-- Name: tagger_worker_heartbeat tagger_worker_heartbeat_release_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.tagger_worker_heartbeat
    ADD CONSTRAINT tagger_worker_heartbeat_release_id_fkey FOREIGN KEY (release_id) REFERENCES public.tagger_release(id);


--
-- Name: user_token user_token_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: kura
--

ALTER TABLE ONLY public.user_token
    ADD CONSTRAINT user_token_user_id_fkey FOREIGN KEY (user_id) REFERENCES public."user"(id) ON DELETE CASCADE;


--
-- Name: SCHEMA public; Type: ACL; Schema: -; Owner: kura
--

GRANT ALL ON SCHEMA public TO kura_reconciler;


--
-- Name: FUNCTION gtrgm_in(cstring); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_in(cstring) TO kura;


--
-- Name: FUNCTION gtrgm_out(public.gtrgm); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_out(public.gtrgm) TO kura;


--
-- Name: FUNCTION daitch_mokotoff(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.daitch_mokotoff(text) TO kura;


--
-- Name: FUNCTION difference(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.difference(text, text) TO kura;


--
-- Name: FUNCTION dmetaphone(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.dmetaphone(text) TO kura;


--
-- Name: FUNCTION dmetaphone_alt(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.dmetaphone_alt(text) TO kura;


--
-- Name: FUNCTION gin_extract_query_trgm(text, internal, smallint, internal, internal, internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gin_extract_query_trgm(text, internal, smallint, internal, internal, internal, internal) TO kura;


--
-- Name: FUNCTION gin_extract_value_trgm(text, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gin_extract_value_trgm(text, internal) TO kura;


--
-- Name: FUNCTION gin_trgm_consistent(internal, smallint, text, integer, internal, internal, internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gin_trgm_consistent(internal, smallint, text, integer, internal, internal, internal, internal) TO kura;


--
-- Name: FUNCTION gin_trgm_triconsistent(internal, smallint, text, integer, internal, internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gin_trgm_triconsistent(internal, smallint, text, integer, internal, internal, internal) TO kura;


--
-- Name: FUNCTION gtrgm_compress(internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_compress(internal) TO kura;


--
-- Name: FUNCTION gtrgm_consistent(internal, text, smallint, oid, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_consistent(internal, text, smallint, oid, internal) TO kura;


--
-- Name: FUNCTION gtrgm_decompress(internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_decompress(internal) TO kura;


--
-- Name: FUNCTION gtrgm_distance(internal, text, smallint, oid, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_distance(internal, text, smallint, oid, internal) TO kura;


--
-- Name: FUNCTION gtrgm_options(internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_options(internal) TO kura;


--
-- Name: FUNCTION gtrgm_penalty(internal, internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_penalty(internal, internal, internal) TO kura;


--
-- Name: FUNCTION gtrgm_picksplit(internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_picksplit(internal, internal) TO kura;


--
-- Name: FUNCTION gtrgm_same(public.gtrgm, public.gtrgm, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_same(public.gtrgm, public.gtrgm, internal) TO kura;


--
-- Name: FUNCTION gtrgm_union(internal, internal); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.gtrgm_union(internal, internal) TO kura;


--
-- Name: FUNCTION levenshtein(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.levenshtein(text, text) TO kura;


--
-- Name: FUNCTION levenshtein(text, text, integer, integer, integer); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.levenshtein(text, text, integer, integer, integer) TO kura;


--
-- Name: FUNCTION levenshtein_less_equal(text, text, integer); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.levenshtein_less_equal(text, text, integer) TO kura;


--
-- Name: FUNCTION levenshtein_less_equal(text, text, integer, integer, integer, integer); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.levenshtein_less_equal(text, text, integer, integer, integer, integer) TO kura;


--
-- Name: FUNCTION metaphone(text, integer); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.metaphone(text, integer) TO kura;


--
-- Name: FUNCTION set_limit(real); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.set_limit(real) TO kura;


--
-- Name: FUNCTION show_limit(); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.show_limit() TO kura;


--
-- Name: FUNCTION show_trgm(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.show_trgm(text) TO kura;


--
-- Name: FUNCTION similarity(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.similarity(text, text) TO kura;


--
-- Name: FUNCTION similarity_dist(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.similarity_dist(text, text) TO kura;


--
-- Name: FUNCTION similarity_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.similarity_op(text, text) TO kura;


--
-- Name: FUNCTION soundex(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.soundex(text) TO kura;


--
-- Name: FUNCTION strict_word_similarity(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.strict_word_similarity(text, text) TO kura;


--
-- Name: FUNCTION strict_word_similarity_commutator_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.strict_word_similarity_commutator_op(text, text) TO kura;


--
-- Name: FUNCTION strict_word_similarity_dist_commutator_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.strict_word_similarity_dist_commutator_op(text, text) TO kura;


--
-- Name: FUNCTION strict_word_similarity_dist_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.strict_word_similarity_dist_op(text, text) TO kura;


--
-- Name: FUNCTION strict_word_similarity_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.strict_word_similarity_op(text, text) TO kura;


--
-- Name: FUNCTION tagger_acquire_lease(p_scope text, p_lease_seconds integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_acquire_lease(p_scope text, p_lease_seconds integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_acquire_lease(p_scope text, p_lease_seconds integer) TO kura;


--
-- Name: FUNCTION tagger_activate_review_registry(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_activate_review_registry() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_activate_review_registry() TO kura;


--
-- Name: FUNCTION tagger_check_fencing(p_scope text, p_fencing_token bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_check_fencing(p_scope text, p_fencing_token bigint) FROM PUBLIC;


--
-- Name: FUNCTION tagger_delete_gt_before_post_delete(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_delete_gt_before_post_delete() FROM PUBLIC;


--
-- Name: FUNCTION tagger_governed_add_head_candidate(p_tag text, p_source_pool_id integer, p_reason text, p_added_by text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_add_head_candidate(p_tag text, p_source_pool_id integer, p_reason text, p_added_by text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_add_head_candidate(p_tag text, p_source_pool_id integer, p_reason text, p_added_by text) TO kura;


--
-- Name: FUNCTION tagger_governed_claim_auto_tag(p_limit integer, p_lease_seconds integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_claim_auto_tag(p_limit integer, p_lease_seconds integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_claim_auto_tag(p_limit integer, p_lease_seconds integer) TO kura;


--
-- Name: FUNCTION tagger_governed_complete_ok(p_post_id integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_complete_ok(p_post_id integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_complete_ok(p_post_id integer) TO kura;


--
-- Name: FUNCTION tagger_governed_complete_retry(p_post_id integer, p_status text, p_error text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_complete_retry(p_post_id integer, p_status text, p_error text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_complete_retry(p_post_id integer, p_status text, p_error text) TO kura;


--
-- Name: FUNCTION tagger_governed_dismiss_head_candidate(p_tag text, p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_dismiss_head_candidate(p_tag text, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_dismiss_head_candidate(p_tag text, p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_expire_candidate_disposition(p_tag text, p_decided_by text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_expire_candidate_disposition(p_tag text, p_decided_by text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_expire_candidate_disposition(p_tag text, p_decided_by text) TO kura;


--
-- Name: FUNCTION tagger_governed_hold_head_candidate(p_tag text, p_reason_class text, p_evidence jsonb); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_hold_head_candidate(p_tag text, p_reason_class text, p_evidence jsonb) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_hold_head_candidate(p_tag text, p_reason_class text, p_evidence jsonb) TO kura;


--
-- Name: FUNCTION tagger_governed_merge_tag(p_source integer, p_target integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_merge_tag(p_source integer, p_target integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_merge_tag(p_source integer, p_target integer) TO kura;


--
-- Name: FUNCTION tagger_governed_promote_registration(p_registration_id bigint, p_patch_id integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_promote_registration(p_registration_id bigint, p_patch_id integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_promote_registration(p_registration_id bigint, p_patch_id integer) TO kura;


--
-- Name: FUNCTION tagger_governed_publish_release(p_commit_sha text, p_base_model_repo text, p_base_model_revision text, p_patch_set_digest text, p_model_sha256 text, p_model_data bytea, p_selected_tags_csv bytea, p_n_stock integer, p_n_out integer, p_patched jsonb, p_lockfile text, p_created_by text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_publish_release(p_commit_sha text, p_base_model_repo text, p_base_model_revision text, p_patch_set_digest text, p_model_sha256 text, p_model_data bytea, p_selected_tags_csv bytea, p_n_stock integer, p_n_out integer, p_patched jsonb, p_lockfile text, p_created_by text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_publish_release(p_commit_sha text, p_base_model_repo text, p_base_model_revision text, p_patch_set_digest text, p_model_sha256 text, p_model_data bytea, p_selected_tags_csv bytea, p_n_stock integer, p_n_out integer, p_patched jsonb, p_lockfile text, p_created_by text) TO kura;


--
-- Name: FUNCTION tagger_governed_purge_ineligible_gt_labels(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_purge_ineligible_gt_labels() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_purge_ineligible_gt_labels() TO kura;


--
-- Name: FUNCTION tagger_governed_record_candidate_disposition(p_tag text, p_disposition text, p_reason_class text, p_reason text, p_decided_by text, p_actor_type text, p_valid_until timestamp with time zone, p_release_condition jsonb, p_supersedes_seq bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_record_candidate_disposition(p_tag text, p_disposition text, p_reason_class text, p_reason text, p_decided_by text, p_actor_type text, p_valid_until timestamp with time zone, p_release_condition jsonb, p_supersedes_seq bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_record_candidate_disposition(p_tag text, p_disposition text, p_reason_class text, p_reason text, p_decided_by text, p_actor_type text, p_valid_until timestamp with time zone, p_release_condition jsonb, p_supersedes_seq bigint) TO kura;


--
-- Name: FUNCTION tagger_governed_record_tag_source(p_tag text, p_source text, p_source_model_sha256 text, p_threshold numeric, p_evidence jsonb, p_reason text, p_decided_by text, p_actor_type text, p_supersedes_seq bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_record_tag_source(p_tag text, p_source text, p_source_model_sha256 text, p_threshold numeric, p_evidence jsonb, p_reason text, p_decided_by text, p_actor_type text, p_supersedes_seq bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_record_tag_source(p_tag text, p_source text, p_source_model_sha256 text, p_threshold numeric, p_evidence jsonb, p_reason text, p_decided_by text, p_actor_type text, p_supersedes_seq bigint) TO kura;


--
-- Name: FUNCTION tagger_governed_refresh_tagging_priority(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_refresh_tagging_priority() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_refresh_tagging_priority() TO kura;


--
-- Name: FUNCTION tagger_governed_release_head_candidate(p_tag text, p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_release_head_candidate(p_tag text, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_release_head_candidate(p_tag text, p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_release_pool_provenance(p_pool_id integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_release_pool_provenance(p_pool_id integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_release_pool_provenance(p_pool_id integer) TO kura;


--
-- Name: FUNCTION tagger_governed_reopen_headless_candidate(p_tag text, p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_reopen_headless_candidate(p_tag text, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_reopen_headless_candidate(p_tag text, p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_reopen_overdetected_candidate(p_tag text, p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_reopen_overdetected_candidate(p_tag text, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_reopen_overdetected_candidate(p_tag text, p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_requeue(p_post_ids integer[], p_fencing_token bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_requeue(p_post_ids integer[], p_fencing_token bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_requeue(p_post_ids integer[], p_fencing_token bigint) TO kura;


--
-- Name: FUNCTION tagger_governed_requeue_failed(p_post_ids integer[], p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_requeue_failed(p_post_ids integer[], p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_requeue_failed(p_post_ids integer[], p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_retract_pin_gt(p_tag text, p_post_id integer); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_retract_pin_gt(p_tag text, p_post_id integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_retract_pin_gt(p_tag text, p_post_id integer) TO kura;


--
-- Name: FUNCTION tagger_governed_set_config(p_key text, p_value numeric, p_updated_by text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_set_config(p_key text, p_value numeric, p_updated_by text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_set_config(p_key text, p_value numeric, p_updated_by text) TO kura;


--
-- Name: FUNCTION tagger_governed_set_registration_status(p_request_id bigint, p_status text, p_rejected_reason text, p_review_class text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_set_registration_status(p_request_id bigint, p_status text, p_rejected_reason text, p_review_class text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_set_registration_status(p_request_id bigint, p_status text, p_rejected_reason text, p_review_class text) TO kura;


--
-- Name: FUNCTION tagger_governed_set_tagging_priority(p_selector jsonb, p_rank integer, p_reason text, p_decided_by text, p_expires_at timestamp with time zone); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_set_tagging_priority(p_selector jsonb, p_rank integer, p_reason text, p_decided_by text, p_expires_at timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_set_tagging_priority(p_selector jsonb, p_rank integer, p_reason text, p_decided_by text, p_expires_at timestamp with time zone) TO kura;


--
-- Name: FUNCTION tagger_governed_skip_failed_without_image(p_post_ids integer[], p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_skip_failed_without_image(p_post_ids integer[], p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_skip_failed_without_image(p_post_ids integer[], p_reason text) TO kura;


--
-- Name: FUNCTION tagger_governed_sync_neg_gt_from_pins(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_sync_neg_gt_from_pins() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_sync_neg_gt_from_pins() TO kura;


--
-- Name: FUNCTION tagger_governed_sync_pos_gt_from_pins(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_sync_pos_gt_from_pins() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_sync_pos_gt_from_pins() TO kura;


--
-- Name: FUNCTION tagger_governed_upsert_gt_label(p_tag text, p_post_id integer, p_verdict text, p_source_pool_id integer, p_derived_from text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_upsert_gt_label(p_tag text, p_post_id integer, p_verdict text, p_source_pool_id integer, p_derived_from text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_upsert_gt_label(p_tag text, p_post_id integer, p_verdict text, p_source_pool_id integer, p_derived_from text) TO kura;


--
-- Name: FUNCTION tagger_governed_upsert_patch(p_tag text, p_version integer, p_status text, p_patch_sha256 text, p_why text, p_why_rejected text, p_metrics jsonb, p_gt jsonb, p_head_type text, p_base_repo text, p_base_revision text, p_logit_index integer, p_created_at date, p_created_by text, p_model_data bytea); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_upsert_patch(p_tag text, p_version integer, p_status text, p_patch_sha256 text, p_why text, p_why_rejected text, p_metrics jsonb, p_gt jsonb, p_head_type text, p_base_repo text, p_base_revision text, p_logit_index integer, p_created_at date, p_created_by text, p_model_data bytea) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_upsert_patch(p_tag text, p_version integer, p_status text, p_patch_sha256 text, p_why text, p_why_rejected text, p_metrics jsonb, p_gt jsonb, p_head_type text, p_base_repo text, p_base_revision text, p_logit_index integer, p_created_at date, p_created_by text, p_model_data bytea) TO kura;


--
-- Name: FUNCTION tagger_governed_withdraw_tagging_priority(p_id bigint, p_reason text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_governed_withdraw_tagging_priority(p_id bigint, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_governed_withdraw_tagging_priority(p_id bigint, p_reason text) TO kura;


--
-- Name: FUNCTION tagger_index_review_answer(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_index_review_answer() FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_index_review_answer() TO kura;


--
-- Name: FUNCTION tagger_is_lora_review(ref text, d jsonb); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_is_lora_review(ref text, d jsonb) FROM PUBLIC;


--
-- Name: TABLE tagger_learning_execution; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_learning_execution TO kura;


--
-- Name: FUNCTION tagger_learning_step(p_event bigint, p_tag text, p_token bigint, p_revision bigint, p_action text, p_payload jsonb); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_learning_step(p_event bigint, p_tag text, p_token bigint, p_revision bigint, p_action text, p_payload jsonb) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_learning_step(p_event bigint, p_tag text, p_token bigint, p_revision bigint, p_action text, p_payload jsonb) TO kura;


--
-- Name: FUNCTION tagger_record_lifecycle_event(p_tag text, p_from_stage text, p_to_stage text, p_reason text, p_fencing_token bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_record_lifecycle_event(p_tag text, p_from_stage text, p_to_stage text, p_reason text, p_fencing_token bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_record_lifecycle_event(p_tag text, p_from_stage text, p_to_stage text, p_reason text, p_fencing_token bigint) TO kura;


--
-- Name: FUNCTION tagger_record_operation(p_scope text, p_target_id text, p_operation_type text, p_fencing_token bigint, p_result text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_record_operation(p_scope text, p_target_id text, p_operation_type text, p_fencing_token bigint, p_result text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_record_operation(p_scope text, p_target_id text, p_operation_type text, p_fencing_token bigint, p_result text) TO kura;


--
-- Name: FUNCTION tagger_register_review_set(raw bytea); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_register_review_set(raw bytea) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_register_review_set(raw bytea) TO kura;


--
-- Name: FUNCTION tagger_release_lease(p_scope text, p_fencing_token bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_release_lease(p_scope text, p_fencing_token bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_release_lease(p_scope text, p_fencing_token bigint) TO kura;


--
-- Name: FUNCTION tagger_set_reconciler_pause(p_paused boolean, p_halt_reason text, p_fencing_token bigint); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_set_reconciler_pause(p_paused boolean, p_halt_reason text, p_fencing_token bigint) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_set_reconciler_pause(p_paused boolean, p_halt_reason text, p_fencing_token bigint) TO kura;


--
-- Name: FUNCTION tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text) TO kura;


--
-- Name: FUNCTION tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text, p_receipt text); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text, p_receipt text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.tagger_upsert_heartbeat(p_worker_id text, p_host text, p_profile text, p_generation bigint, p_release_id integer, p_provider text, p_model_sha256 text, p_receipt text) TO kura;


--
-- Name: FUNCTION text_soundex(text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.text_soundex(text) TO kura;


--
-- Name: FUNCTION trg_post_tagging_work_mirror(); Type: ACL; Schema: public; Owner: kura_reconciler
--

REVOKE ALL ON FUNCTION public.trg_post_tagging_work_mirror() FROM PUBLIC;


--
-- Name: FUNCTION word_similarity(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.word_similarity(text, text) TO kura;


--
-- Name: FUNCTION word_similarity_commutator_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.word_similarity_commutator_op(text, text) TO kura;


--
-- Name: FUNCTION word_similarity_dist_commutator_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.word_similarity_dist_commutator_op(text, text) TO kura;


--
-- Name: FUNCTION word_similarity_dist_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.word_similarity_dist_op(text, text) TO kura;


--
-- Name: FUNCTION word_similarity_op(text, text); Type: ACL; Schema: public; Owner: postgres
--

GRANT ALL ON FUNCTION public.word_similarity_op(text, text) TO kura;


--
-- Name: TABLE age_state; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.age_state TO kura_reconciler;


--
-- Name: TABLE age_tag; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.age_tag TO kura_reconciler;


--
-- Name: TABLE post_tag; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.post_tag TO kura_reconciler;


--
-- Name: TABLE age_tag_score; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.age_tag_score TO kura_reconciler;


--
-- Name: TABLE kura_switch; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.kura_switch TO kura_reconciler;
GRANT SELECT ON TABLE public.kura_switch TO kura_audit;


--
-- Name: TABLE pool_post; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.pool_post TO kura_reconciler;


--
-- Name: TABLE pool; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.pool TO kura_reconciler;


--
-- Name: TABLE post; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.post TO kura_reconciler;


--
-- Name: TABLE post_archive; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.post_archive TO kura_reconciler;
GRANT SELECT ON TABLE public.post_archive TO kura_audit;


--
-- Name: TABLE post_tag_actor_claim; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.post_tag_actor_claim TO kura_audit;


--
-- Name: TABLE post_tag_pin; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.post_tag_pin TO kura_reconciler;


--
-- Name: TABLE tag_name; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tag_name TO kura_reconciler;


--
-- Name: TABLE post_tagging_work; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.post_tagging_work TO kura;


--
-- Name: TABLE tag; Type: ACL; Schema: public; Owner: kura
--

GRANT REFERENCES ON TABLE public.tag TO kura_reconciler;


--
-- Name: TABLE tagger_allowed_executor; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_allowed_executor TO kura_reconciler;


--
-- Name: TABLE tagger_artifact; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_artifact TO kura_reconciler;


--
-- Name: TABLE tagger_auto_exclude_pool; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_auto_exclude_pool TO kura_reconciler;


--
-- Name: TABLE tagger_candidate_disposition; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT ON TABLE public.tagger_candidate_disposition TO kura_reconciler;


--
-- Name: SEQUENCE tagger_candidate_disposition_seq_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT USAGE ON SEQUENCE public.tagger_candidate_disposition_seq_seq TO kura_reconciler;


--
-- Name: TABLE tagger_candidate_evaluation; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT,INSERT ON TABLE public.tagger_candidate_evaluation TO kura;


--
-- Name: TABLE tagger_candidate_event; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT ON TABLE public.tagger_candidate_event TO kura_reconciler;


--
-- Name: SEQUENCE tagger_candidate_event_seq_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT USAGE ON SEQUENCE public.tagger_candidate_event_seq_seq TO kura_reconciler;


--
-- Name: TABLE tagger_config; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,UPDATE ON TABLE public.tagger_config TO kura_reconciler;


--
-- Name: TABLE tagger_content_head_execution; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT,INSERT ON TABLE public.tagger_content_head_execution TO kura;


--
-- Name: TABLE tagger_head_policy; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,UPDATE ON TABLE public.tagger_head_policy TO kura_reconciler;


--
-- Name: TABLE tagger_patch; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_patch TO kura_reconciler;


--
-- Name: TABLE tagger_current_head_policy; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_current_head_policy TO kura_reconciler;


--
-- Name: TABLE tagger_release; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_release TO kura_reconciler;


--
-- Name: TABLE tagger_release_active; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_release_active TO kura_reconciler;


--
-- Name: TABLE tagger_deployable_head; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_deployable_head TO kura_reconciler;


--
-- Name: TABLE tagger_execution_receipt; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_execution_receipt TO kura_reconciler;


--
-- Name: SEQUENCE tagger_fencing_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_fencing_seq TO kura_reconciler;


--
-- Name: TABLE tagger_worker_heartbeat; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_worker_heartbeat TO kura_reconciler;


--
-- Name: TABLE tagger_found_error; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_found_error TO kura_reconciler;


--
-- Name: TABLE tagger_gt_label; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_gt_label TO kura_reconciler;


--
-- Name: SEQUENCE tagger_gt_label_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_gt_label_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_head_candidate; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_head_candidate TO kura_reconciler;


--
-- Name: SEQUENCE tagger_head_candidate_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_head_candidate_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_hold_rule; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_hold_rule TO kura_reconciler;


--
-- Name: COLUMN tagger_human_review_event.id; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT(id),REFERENCES(id) ON TABLE public.tagger_human_review_event TO kura_reconciler;


--
-- Name: COLUMN tagger_human_review_event.queue_sha256; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT(queue_sha256) ON TABLE public.tagger_human_review_event TO kura_reconciler;


--
-- Name: COLUMN tagger_human_review_event.post_id; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT(post_id) ON TABLE public.tagger_human_review_event TO kura_reconciler;


--
-- Name: COLUMN tagger_human_review_event.decision; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT(decision) ON TABLE public.tagger_human_review_event TO kura_reconciler;


--
-- Name: TABLE tagger_learning_execution_event; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_learning_execution_event TO kura;


--
-- Name: TABLE tagger_learning_forgiveness; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_learning_forgiveness TO kura;


--
-- Name: TABLE tagger_lifecycle_event; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,REFERENCES,DELETE,UPDATE ON TABLE public.tagger_lifecycle_event TO kura_reconciler;


--
-- Name: TABLE tagger_stage; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_stage TO kura_reconciler;


--
-- Name: SEQUENCE tagger_lifecycle_event_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_lifecycle_event_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_lifecycle_lock; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_lifecycle_lock TO kura_reconciler;


--
-- Name: TABLE tagger_node_head; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_node_head TO kura_reconciler;


--
-- Name: TABLE tagger_node_reap_authority; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_node_reap_authority TO kura_reconciler;


--
-- Name: TABLE tagger_operation; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_operation TO kura_reconciler;


--
-- Name: SEQUENCE tagger_patch_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_patch_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_producer_threshold; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_producer_threshold TO kura_reconciler;


--
-- Name: TABLE tagger_reconciler_state; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_reconciler_state TO kura_reconciler;


--
-- Name: TABLE tagger_registration_request; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_registration_request TO kura_reconciler;


--
-- Name: SEQUENCE tagger_registration_request_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_registration_request_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_release_admissibility; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_release_admissibility TO kura_reconciler;


--
-- Name: TABLE tagger_release_component; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_release_component TO kura_reconciler;


--
-- Name: SEQUENCE tagger_release_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_release_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_release_manifest; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_release_manifest TO kura_reconciler;


--
-- Name: TABLE tagger_review_catalog_receipt; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_catalog_receipt TO kura;


--
-- Name: TABLE tagger_review_cohort; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_cohort TO kura;


--
-- Name: TABLE tagger_review_set; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_set TO kura;


--
-- Name: TABLE tagger_review_set_retirement; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT,INSERT ON TABLE public.tagger_review_set_retirement TO kura;


--
-- Name: TABLE tagger_review_current_set; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_current_set TO kura;


--
-- Name: TABLE tagger_review_member_answer; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_member_answer TO kura;


--
-- Name: TABLE tagger_review_set_member; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_set_member TO kura;


--
-- Name: TABLE tagger_review_dashboard_counts; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_dashboard_counts TO kura;


--
-- Name: TABLE tagger_review_lora_origin; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_lora_origin TO kura;


--
-- Name: TABLE tagger_review_registry_activation; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_review_registry_activation TO kura;


--
-- Name: TABLE tagger_review_set_progress; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_review_set_progress TO kura_reconciler;


--
-- Name: TABLE tagger_stage_transition; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_stage_transition TO kura_reconciler;


--
-- Name: TABLE tagger_sweep_run; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_sweep_run TO kura_reconciler;


--
-- Name: SEQUENCE tagger_sweep_run_id_seq; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,USAGE ON SEQUENCE public.tagger_sweep_run_id_seq TO kura_reconciler;


--
-- Name: TABLE tagger_tag_condition; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_tag_condition TO kura_reconciler;


--
-- Name: TABLE tagger_tag_rule; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_tag_rule TO kura_reconciler;


--
-- Name: TABLE tagger_tag_application; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_tag_application TO kura_reconciler;


--
-- Name: TABLE tagger_tag_exclusion; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.tagger_tag_exclusion TO kura_reconciler;


--
-- Name: TABLE tagger_tag_source; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_tag_source TO kura;


--
-- Name: TABLE tagger_tag_source_current; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagger_tag_source_current TO kura;


--
-- Name: SEQUENCE tagger_tag_source_seq_seq; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON SEQUENCE public.tagger_tag_source_seq_seq TO kura;


--
-- Name: TABLE tagger_tag_state; Type: ACL; Schema: public; Owner: kura
--

GRANT SELECT ON TABLE public.tagger_tag_state TO kura_reconciler;


--
-- Name: TABLE tagging_priority; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON TABLE public.tagging_priority TO kura;


--
-- Name: SEQUENCE tagging_priority_id_seq; Type: ACL; Schema: public; Owner: kura_reconciler
--

GRANT SELECT ON SEQUENCE public.tagging_priority_id_seq TO kura;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: public; Owner: kura_reconciler
--

ALTER DEFAULT PRIVILEGES FOR ROLE kura_reconciler IN SCHEMA public GRANT SELECT ON SEQUENCES TO kura;


--
-- PostgreSQL database dump complete
--



-- reference rows
SET session_replication_role = replica;
COPY public.tag_category ("id", "name", "color", "default", "version", "order") FROM stdin;
1	general	#0288d1	f	4	13
38	artist	#c00004	f	1	1
39	copyright	#a800aa	f	1	2
40	character	#00ab2c	f	1	3
41	meta	#ee8800	f	3	14
45	breast	#c0894a	f	1	4
48	female_genitals	#cf5c8a	f	2	5
49	male_genitals	#4a7fc0	f	1	6
51	anus	#a0596a	f	1	8
52	pubic_hair	#6c8f3a	f	1	9
53	genital_accessory	#4a9f9f	f	1	10
54	pose	#8f6cc0	f	1	11
55	sex_position	#c05a5a	f	1	12
56	cum	#e0e0ff	f	1	13
57	sex_act	#c0a830	f	1	14
58	excretion	#8a6a4a	f	1	15
59	viewpoint	#00bcd4	f	1	16
60	expression	#ff80ab	f	1	17
61	clothing	#cddc39	f	1	18
62	unsorted	#8d8d8d	t	2	0
63	race	#8d6e63	f	1	19
\.
SELECT pg_catalog.setval('public.tag_category_id_seq', COALESCE(max("id"), 1), max("id") IS NOT NULL) FROM public.tag_category;
COPY public.tagger_config ("key", "value", "description", "updated_at", "updated_by") FROM stdin;
eval_split_mode	1	head 評価の split 方式: 1=pooled out-of-fold (CV で全正例を1回採点、小データで安定・val_pos が holdout の約5倍), 0=legacy 20%% holdout。trainer の学習 split がこの値を読む。マジックナンバー化を避けるための変数 (user 2026-07-21)。	2026-07-21 22:32:58.746565+09	migration-0106
min_gt_labels	10	reconciler.py run_reconcile -- floor on total tagger_gt_label rows (pos+neg) before dispatching training	2026-07-20 19:56:12.01593+09	tagger-dashboard
min_gt_negative	50	reconciler.py run_reconcile -- v-next PRECISION gate: for a tag that already has an approved patch, negative-verdict tagger_gt_label rows must grow by at least this much past the last registration attempt to re-dispatch a precision (over-detection suppression) retrain. Negative analogue of min_gt_positive; set higher because FP deletions are far more abundant.	2026-07-23 05:10:45.293625+09	migration-0109
min_gt_positive	20	reconciler.py run_reconcile -- floor on tagger_gt_label positive-verdict rows before dispatching training (distinct from min_gt_labels, which only checks the total; a tag with 0 positive examples cannot train a classifier no matter how large the total is)	2026-07-21 12:28:28.129152+09	migration-0102
min_held_out_samples	20	transitions.py validate_metrics_floor (git-file patch schema, currently unwired) -- floor on n_val	2026-07-20 19:55:00.481536+09	migration-0098
min_net_fp_removed	10000	規模の floor (率だけでは 163,583 件減らす head が落ちる)	2026-08-05 04:16:09.623317+09	migration 0133
min_p_deploy	0.85	transitions.py validate_registration_metrics_floor -- floor on P_deploy = piR/(piR+(1-pi)FPR), the operating precision at the tag corpus prevalence pi. A head can clear val P/R yet deploy at low precision when pi is tiny (prevalence ceiling). Seeded at the value config.py DEFAULTS already supplied, so this row changes no behaviour -- it only makes the floor actually dashboard-editable as 0098 intended (it had no row until 0125, measured on primary 2026-08-02).	2026-08-02 20:00:31.831269+09	migration-0125
min_p_deploy_lift	10.0	tagger/vnext_arms.py v-next measurement -- BASELINE-RELATIVE deploy floor: P_deploy / pi, i.e. how many times more precise the head is than what the base tagger already ships (its own deploy precision IS pi). Exists because for an over-detected tag pi is tiny and the ABSOLUTE min_p_deploy becomes unreachable for any head however useful -- licking_testicle: pi=0.042, so 0.85 demands FPR<=0.54%% while the best honest operating point is 2.0%%, yet the available head suppresses 98%% of the false positives. Only evaluated at operating points that still clear min_recall and the support floors: lift rises as recall falls (8.8x at R=0.90, 17.2x at R=0.60), so without that guard "improve the tag" degenerates into "stop detecting it". 10.0 = an order of magnitude better than the base tagger while holding recall; for scale the absolute 0.85 floor equals 20.2x at pi=0.042 and the Step 8b reference reaches 14.1-14.3x. User directive 2026-08-02.	2026-08-02 20:00:31.831269+09	migration-0125
min_precision	0.85	transitions.py validate_metrics_floor / validate_registration_metrics_floor -- floor on precision	2026-07-20 19:55:00.481536+09	migration-0098
min_pred_pos_support	20	transitions.py validate_registration_metrics_floor -- floor on precision's denominator (tp+fp)	2026-07-21 19:27:17.88718+09	tagger-dashboard
min_recall	0.7	transitions.py validate_metrics_floor / validate_registration_metrics_floor -- floor on recall	2026-07-20 19:55:00.481536+09	migration-0098
min_val_pos_support	20	transitions.py validate_registration_metrics_floor -- floor on recall's denominator (tp+fn/val_pos)	2026-07-21 19:27:26.011567+09	tagger-dashboard
regression_accuracy_threshold	0.8	health.py check_regressions -- below this, an approved tag is re-flagged as head_candidate	2026-07-20 19:55:00.481536+09	migration-0098
regression_confidence_z	1.96	tagger/regression_check.py -- two-proportion z-test critical value used to decide whether a candidate base-finetune checkpoint's per-tag P/R drop against the teacher is a real regression or sampling noise. 1.96 = standard two-sided 95% confidence. Paired with regression_min_gt_labels (0098): below that floor a tag is reported but never allowed to block on its own.	2026-08-09 07:59:49.900007+09	migration-0144
regression_min_gt_labels	10	health.py check_regressions -- floor on tagger_gt_label rows before judging a tag for regression	2026-07-20 19:55:00.481536+09	migration-0098
\.
COPY public.tagger_stage ("stage", "rank") FROM stdin;
approved	50
built	70
canary	80
candidate	10
deployed	110
published	100
registered	60
shadow	90
trained	30
training	20
verified	40
\.
COPY public.tagger_stage_transition ("id", "from_stage", "to_stage", "kind") FROM stdin;
1	candidate	training	advance
2	training	trained	advance
3	trained	verified	advance
4	verified	approved	advance
5	approved	registered	advance
6	registered	built	advance
7	built	canary	advance
8	canary	shadow	advance
9	shadow	published	advance
10	published	deployed	advance
11	training	candidate	rollback
12	trained	candidate	rollback
13	verified	candidate	rollback
14	approved	candidate	rollback
15	registered	candidate	rollback
16	built	candidate	rollback
17	canary	candidate	rollback
18	shadow	candidate	rollback
19	published	candidate	rollback
20	deployed	candidate	rollback
21	\N	candidate	advance
22	\N	approved	advance
23	candidate	approved	advance
24	training	approved	advance
\.
SELECT pg_catalog.setval('public.tagger_stage_transition_id_seq', COALESCE(max("id"), 1), max("id") IS NOT NULL) FROM public.tagger_stage_transition;
COPY public.tagger_tag_condition ("name", "all_tags", "any_tags", "none_tags", "evidence") FROM stdin;
always	{}	{}	{}	無条件。条件を持たない規則がここを指すことで condition 列を NOT NULL に保つ
in_penis_domain	{penis}	{}	{}	この head は penis が写っている画像でだけ校正されている (horse_penis の GT: negative 162/162・positive 66/66 が penis 持ち、2026-09-03 実測)。danbooru 含意でも horse_penis⇒penis。領域外では発火させない — in_pussy_domain と同型の domain 宣言
in_pussy_domain	{pussy}	{}	{}	この head は pussy が写っている画像でだけ校正されている。領域外では発火させ ない (infer.py WD14_FIXED_GATES / head_policy.gate_tags の移送)。※ 移送前は worker が all 意味、infer が any 意味で **逆だった**。要素 1 個の 間は同値なので露見していなかった。all 意味に統一する
solo	{}	{solo,1girl,1boy}	{multiple_girls,multiple_boys,2girls,2boys,3girls,3boys}	単独被写体。infer.py _is_solo() の完全な移送 — 「solo タグがある」ではなく (solo|1girl|1boy) かつ複数系が無い。髪型・表情の排他は複数人だと両立するので この条件でだけ効かせる
\.
COPY public.tagger_allowed_executor ("db_role", "scope", "added_at", "added_by") FROM stdin;
kura	backlog-sweep	2026-07-20 15:53:01.131144+09	migration-0079
kura	gt-sync	2026-07-20 19:04:39.58314+09	migration-0096
kura	lifecycle:*	2026-07-20 18:20:10.943945+09	migration-0090
kura	reconciler-control	2026-07-20 16:15:58.262936+09	migration-0080
kura	registration	2026-07-20 17:14:02.525718+09	migration-0086
kura	release-build	2026-07-20 17:21:32.306247+09	migration-0087
kura	release-publish	2026-07-20 17:21:32.306247+09	migration-0087
kura	tagger-config	2026-07-20 19:55:00.481536+09	migration-0098
kura	tagging-pipeline	2026-07-20 16:35:15.693268+09	migration-0083
kura	worker-heartbeat	2026-07-20 16:15:58.262936+09	migration-0080
\.
COPY public.tagger_producer_threshold ("producer", "category", "threshold", "evidence") FROM stdin;
mldanbooru	0	0.7	ML-Danbooru の既定閾値 (infer.py MLDANBOORU_THRESH)
pixai	0	0.4	PixAI general タグの既定閾値 (infer.py PIXAI_THRESH_GENERAL)
pixai	4	0.8	PixAI character タグの既定閾値 (infer.py PIXAI_THRESH_CHAR)
wd14	4	0.85	WD14 character タグの既定閾値 (infer.py WD14_THRESH_CHAR)
wd14_fixed	0	0.5	wd14-fixed 修復 head の既定閾値 (infer.py WD14_FIXED_THRESH)
\.
COPY collector_next.schema_version ("version") FROM stdin;
6
\.
COPY collector_next.label_producer_kind ("id", "name") FROM stdin;
1	account
\.
COPY collector_next.label_policy ("id", "version") FROM stdin;
1	collector-labels-v1
\.
COPY public.link_kind ("kind", "level", "meaning") FROM stdin;
acquired_item	collection	post.grab_item_id: the files of one acquired item
censor_pair	work	censor_pair (confirmed): the censored and uncensored versions
derived_from	work	post_generation.derived_from: a self-made image derived from another
duplicate	work	post.duplicate_of: an exact or near duplicate of the root post
generation_batch	collection	post_generation.batch: one self-made generation run
mega_folder	collection	a mega share folder; a sub folder is a collection inside its parent
pool	collection	pool_post of a pool that is a work or gallery (not an author, search or collection pool)
same_bytes	work	post.sha256: the same file
source	collection	post.source: the same posted URL (self-made images use generation_batch)
\.
COPY public.kura_task_cause ("key", "label", "created_at", "created_by") FROM stdin;
assembly	組み立て	2026-12-10 08:32:15.522531+09	kuralead
env_mismatch	環境の不一致	2026-12-10 08:32:15.522531+09	kuralead
estimate_miss	見積もり違い	2026-12-10 08:32:15.522531+09	kuralead
hand_placed	手置き	2026-12-10 08:32:15.522531+09	kuralead
number_collision	番号の衝突	2026-12-10 08:32:15.522531+09	kuralead
report_missed	報告漏れ	2026-12-10 08:32:15.522531+09	kuralead
\.
COPY public.kura_switch ("name", "enabled", "updated_at", "updated_by") FROM stdin;
archive_censored_twins	t	2026-12-10 08:32:15.522531+09	migration 0223
\.
COPY public.post_category_count_pass ("id", "started_at", "next_post_id", "completed_at", "drift", "drift_by_category") FROM stdin;
1	2026-12-10 08:32:15.918382+09	0	\N	0	{}
\.
COPY public.similar_cluster_pass ("id", "completed_at", "clusters") FROM stdin;
1	\N	0
\.
COPY public.tag_representative_pass ("id", "started_at", "completed_at") FROM stdin;
1	\N	\N
\.
COPY public.work_pass ("id", "completed_at", "works", "groups", "drift") FROM stdin;
1	\N	0	0	\N
\.

-- initial rows (not copied: see INITIAL_ROWS)
INSERT INTO public.pool_category (id, version, name, color, "default") VALUES (1, 1, 'default', 'default', true);
SELECT pg_catalog.setval(pg_catalog.pg_get_serial_sequence('public.pool_category', 'id'), 1, true);
INSERT INTO public.tagger_release_active (id, release_id, required_worker_generation) VALUES (1, NULL, 1);
INSERT INTO public.tagger_reconciler_state (id, paused) VALUES (true, false);
INSERT INTO claim_storage.migration (singleton, phase) VALUES (true, 'active');
INSERT INTO collector_next.library (id) VALUES (gen_random_uuid());
SET session_replication_role = DEFAULT;
INSERT INTO public.kura_alembic_version (version_num) VALUES ('0305');
