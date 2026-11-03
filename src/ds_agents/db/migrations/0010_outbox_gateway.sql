-- 0010_outbox_gateway.sql (M2a): the gateway's only access to core.outbox (docs/contracts/M2a.md §3.1, §6).
-- The gateway holds no privilege on core.outbox itself (0004). These SECURITY DEFINER functions serve rows with
-- consumer 'gateway' and side effect 'L1' only; L3/L4 rows (at most once, TRD Journal) are never touched here.

CREATE FUNCTION core.outbox_take(p_consumer text, p_limit integer, p_lease_s integer)
RETURNS SETOF core.outbox
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_consumer IS DISTINCT FROM 'gateway' THEN
        RAISE EXCEPTION 'outbox_take: consumer % is not served by this function', p_consumer USING ERRCODE = '22023';
    END IF;
    IF p_limit IS NULL OR p_limit < 1 OR p_limit > 100 THEN
        RAISE EXCEPTION 'outbox_take: limit % is outside 1..100', p_limit USING ERRCODE = '22023';
    END IF;
    IF p_lease_s IS NULL OR p_lease_s < 10 OR p_lease_s > 3600 THEN
        RAISE EXCEPTION 'outbox_take: lease % s is outside 10..3600', p_lease_s USING ERRCODE = '22023';
    END IF;
    RETURN QUERY
    WITH due AS MATERIALIZED (
        SELECT d.id FROM core.outbox d
         WHERE d.consumer = 'gateway' AND d.side_effect = 'L1'
           AND d.status IN ('pending', 'failed') AND d.next_attempt_at <= now()
         ORDER BY d.id
         LIMIT p_limit
           FOR UPDATE SKIP LOCKED
    ), taken AS (
        UPDATE core.outbox o
           SET status = 'in_flight', attempts = o.attempts + 1,
               lease_until = now() + make_interval(secs => p_lease_s)
          FROM due
         WHERE o.id = due.id
        RETURNING o.*
    )
    SELECT * FROM taken ORDER BY taken.id;
END $$;

CREATE FUNCTION core.outbox_settle(p_id bigint, p_outcome text, p_delay_s integer, p_result jsonb)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_outcome IS NULL OR p_outcome NOT IN ('done', 'retry', 'defer', 'dead') THEN
        RAISE EXCEPTION 'outbox_settle: unknown outcome %', p_outcome USING ERRCODE = '22023';
    END IF;
    IF p_outcome IN ('retry', 'defer') AND (p_delay_s IS NULL OR p_delay_s < 0 OR p_delay_s > 86400) THEN
        RAISE EXCEPTION 'outbox_settle: delay % s is outside 0..86400', p_delay_s USING ERRCODE = '22023';
    END IF;
    UPDATE core.outbox
       SET status = CASE p_outcome WHEN 'done' THEN 'done' WHEN 'defer' THEN 'pending' ELSE 'failed' END,
           attempts = CASE WHEN p_outcome = 'defer' THEN greatest(attempts - 1, 0) ELSE attempts END,
           next_attempt_at = CASE p_outcome
                                 WHEN 'done' THEN next_attempt_at
                                 WHEN 'dead' THEN 'infinity'::timestamptz
                                 ELSE now() + make_interval(secs => p_delay_s) END,
           lease_until = NULL,
           result = p_result,
           done_at = CASE WHEN p_outcome IN ('done', 'dead') THEN now() ELSE done_at END
     WHERE id = p_id AND consumer = 'gateway' AND side_effect = 'L1' AND status = 'in_flight';
    RETURN FOUND;
END $$;

CREATE FUNCTION core.outbox_recover(p_consumer text)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_n integer;
BEGIN
    IF p_consumer IS DISTINCT FROM 'gateway' THEN
        RAISE EXCEPTION 'outbox_recover: consumer % is not served by this function', p_consumer USING ERRCODE = '22023';
    END IF;
    UPDATE core.outbox SET status = 'pending', lease_until = NULL, next_attempt_at = now()
     WHERE consumer = 'gateway' AND side_effect = 'L1' AND status = 'in_flight';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN v_n;
END $$;

-- dead chat rows settled in the last 24 h, for /status (M2a-D28): dead rows are never taken again, so a count kept in
-- the gateway's memory would vanish at its next restart
CREATE FUNCTION core.outbox_dead_count(p_consumer text)
RETURNS bigint
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_consumer IS DISTINCT FROM 'gateway' THEN
        RAISE EXCEPTION 'outbox_dead_count: consumer % is not served by this function', p_consumer USING ERRCODE = '22023';
    END IF;
    RETURN (SELECT count(*) FROM core.outbox
             WHERE consumer = 'gateway' AND side_effect = 'L1' AND status = 'failed'
               AND next_attempt_at = 'infinity'::timestamptz AND done_at > now() - interval '24 hours');
END $$;

REVOKE EXECUTE ON FUNCTION core.outbox_take(text, integer, integer), core.outbox_settle(bigint, text, integer, jsonb),
    core.outbox_recover(text), core.outbox_dead_count(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.outbox_take(text, integer, integer), core.outbox_settle(bigint, text, integer, jsonb),
    core.outbox_recover(text), core.outbox_dead_count(text) TO dsa_gateway;
