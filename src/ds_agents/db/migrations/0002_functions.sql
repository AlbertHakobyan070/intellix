-- 0002_functions.sql (M1): append_event (TRD "Database schema") and the updated_at helper.

CREATE FUNCTION core.append_event(p_run text, p_kind text, p_actor text, p_data jsonb,
        p_step text DEFAULT NULL, p_attempt integer DEFAULT NULL, p_call_seq integer DEFAULT NULL,
        p_level text DEFAULT 'info', p_summary text DEFAULT '', p_cost jsonb DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE v_seq bigint;
BEGIN
    UPDATE core.runs SET last_seq = last_seq + 1, updated_at = now() WHERE id = p_run RETURNING last_seq INTO v_seq;
    IF v_seq IS NULL THEN RAISE EXCEPTION 'append_event: unknown run %', p_run; END IF;
    INSERT INTO core.events (run_id, seq, kind, step_id, attempt, call_seq, actor, level, summary, data, cost)
    VALUES (p_run, v_seq, p_kind, p_step, p_attempt, p_call_seq, p_actor, p_level, p_summary, p_data, p_cost);
    PERFORM pg_notify('run_events', p_run || ':' || v_seq);     -- delivered at commit
    RETURN v_seq;
END $$;

CREATE FUNCTION core.touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;
