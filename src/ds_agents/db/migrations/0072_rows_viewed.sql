-- 0072_rows_viewed.sql (M7 Revision 14; ADR-0018 2.4). Must equal src/ds_agents/events/kinds.d/M7u.json.
INSERT INTO core.event_kinds (kind, since) VALUES ('data.rows_viewed', 'M7u');
CREATE INDEX events_rows_viewed ON core.events ((data ->> 'sha256'), ts) WHERE kind = 'data.rows_viewed';
CREATE FUNCTION core.record_rows_viewed(p_run text, p_project text, p_sha256 text, p_n integer, p_owner bigint)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_run IS NULL OR p_project IS NULL OR p_sha256 IS NULL OR p_n IS NULL OR p_owner IS NULL
       OR p_sha256 !~ '^[0-9a-f]{64}$' OR p_n < 1
       OR NOT EXISTS (SELECT 1 FROM core.runs WHERE id = p_run AND project_id = p_project) THEN
        RAISE EXCEPTION 'record_rows_viewed: bad argument';
    END IF;
    RETURN core.append_event(p_run, 'data.rows_viewed', 'owner:' || p_owner,
                             jsonb_build_object('project_id', p_project, 'sha256', p_sha256, 'n_rows_shown', p_n),
                             p_summary => 'rows viewed');
END $$;
REVOKE ALL ON FUNCTION core.record_rows_viewed(text, text, text, integer, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.record_rows_viewed(text, text, text, integer, bigint) TO dsa_api;
