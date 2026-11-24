-- 0080_m8.sql (M8 W0m-a; docs/contracts/M8.md §3): the ETA's tables, the span exporter's cursor, the judge's ledger kind,
-- the bench project, M8's settings, the trace ids of core.append_event, an events index. Additive: no row is updated.

CREATE TABLE core.eta_predictions (                       -- one row per started attempt (§2.4); EVALUATION §10's record
    run_id          text NOT NULL,
    revision        integer NOT NULL,
    step_id         text NOT NULL,
    attempt         integer NOT NULL CHECK (attempt >= 1),
    key             text NOT NULL CHECK (char_length(key) <= 300),
    family          text NOT NULL,
    population      text NOT NULL CHECK (population IN ('production', 'bench')),   -- §2.4: by the run's project
    predicted_at    timestamptz NOT NULL DEFAULT now(),
    basis           text NOT NULL CHECK (basis IN ('history', 'prior')),
    n               integer NOT NULL CHECK (n >= 0),
    mu              double precision NOT NULL,
    scale           double precision NOT NULL CHECK (scale > 0),
    df              double precision NOT NULL CHECK (df > 0),
    c               double precision NOT NULL CHECK (c > 0),
    p50_s           double precision NOT NULL CHECK (p50_s >= 0),
    p80_s           double precision NOT NULL,
    prior_source    text NOT NULL CHECK (prior_source IN ('cookbook', 'noetrix_stats', 'argus', 'default')),
    llm_floor_s     double precision CHECK (llm_floor_s IS NULL OR llm_floor_s >= 0),
    outcome         text CHECK (outcome IN ('observed', 'excluded')),
    excluded_reason text CHECK (excluded_reason IN ('not_succeeded', 'redriven', 'quota_wait', 'zero_work')),
    actual_s        double precision CHECK (actual_s IS NULL OR actual_s >= 0),
    pit             double precision CHECK (pit IS NULL OR (pit >= 0 AND pit <= 1)),
    settled_at      timestamptz,
    PRIMARY KEY (run_id, step_id, attempt),               -- attempt numbers are unique per (run, step) (ADR-0011)
    FOREIGN KEY (run_id, revision, step_id, attempt) REFERENCES core.step_attempts (run_id, revision, step_id, attempt),
    CONSTRAINT eta_predictions_p80 CHECK (p80_s >= p50_s),
    CONSTRAINT eta_predictions_settled CHECK ((outcome IS NULL) = (settled_at IS NULL)),
    CONSTRAINT eta_predictions_observed CHECK (coalesce(outcome = 'observed', false) = (actual_s IS NOT NULL AND pit IS NOT NULL)),
    CONSTRAINT eta_predictions_excluded CHECK (coalesce(outcome = 'excluded', false) = (excluded_reason IS NOT NULL))
);
CREATE INDEX eta_predictions_open ON core.eta_predictions (run_id) WHERE outcome IS NULL;
CREATE INDEX eta_predictions_family ON core.eta_predictions (family, settled_at) WHERE outcome = 'observed';

ALTER TABLE core.step_stats ADD COLUMN recent_kernel_share double precision[] NOT NULL DEFAULT '{}';   -- §2.5, last 50

CREATE TABLE core.eta_runs (                              -- per run: the first estimate (calibration) and the latest (surfaces)
    run_id          text PRIMARY KEY REFERENCES core.runs (id),
    population      text NOT NULL CHECK (population IN ('production', 'bench')),
    first_at        timestamptz,                          -- when the first non-gate step had started
    first_revision  integer,
    first_mc_p50_s  double precision, first_mc_p80_s double precision,
    first_cp_p50_s  double precision, first_cp_p80_s double precision,
    first_basis     text CHECK (first_basis IN ('history', 'prior')),
    run_outcome     text CHECK (run_outcome IN ('observed', 'excluded')),
    actual_s        double precision CHECK (actual_s IS NULL OR actual_s >= 0),
    revision        integer NOT NULL,
    computed_at     timestamptz NOT NULL DEFAULT now(),
    seen_seq        bigint NOT NULL,
    method          text NOT NULL CHECK (method IN ('monte_carlo', 'critical_path')),
    p50_s           double precision NOT NULL CHECK (p50_s >= 0),
    p80_s           double precision NOT NULL,
    basis           text NOT NULL CHECK (basis IN ('history', 'prior')),
    n               integer NOT NULL CHECK (n >= 0),
    owner_wait      boolean NOT NULL,
    step_id         text,
    step_p50_s      double precision,
    step_p80_s      double precision,
    queue_s         double precision NOT NULL DEFAULT 0 CHECK (queue_s >= 0),
    seed            bigint NOT NULL CHECK (seed >= 0 AND seed < 9007199254740992),
    emitted_seq     bigint,                               -- seq of the latest eta.updated
    CONSTRAINT eta_runs_p80 CHECK (p80_s >= p50_s),
    CONSTRAINT eta_runs_step CHECK ((step_id IS NULL) = (step_p50_s IS NULL) AND (step_id IS NULL) = (step_p80_s IS NULL)),
    CONSTRAINT eta_runs_first CHECK ((first_at IS NULL) = (first_mc_p50_s IS NULL)),
    CONSTRAINT eta_runs_outcome CHECK (coalesce(run_outcome = 'observed', false) = (actual_s IS NOT NULL))
);

CREATE TABLE core.eta_calibration (                       -- M8-D14
    family        text PRIMARY KEY,
    c             double precision NOT NULL DEFAULT 1 CHECK (c >= 0.5 AND c <= 3),
    window_n      integer NOT NULL DEFAULT 0 CHECK (window_n >= 0),
    coverage_80   double precision CHECK (coverage_80 IS NULL OR (coverage_80 >= 0 AND coverage_80 <= 1)),
    adjusted_for  date,                                   -- the first day of the UTC month of the last adjustment
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE core.export_cursors (                        -- the span exporter (§5.4): per run, on the gapless seq (M8-D25)
    run_id      text PRIMARY KEY REFERENCES core.runs (id),
    last_seq    bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX events_kind_ts ON core.events (kind, ts);   -- the ETA service's start scan, the views (§4)

INSERT INTO core.ledger_kinds (kind, unit, since) VALUES ('judge_usd', 'usd', 'M8');            -- = budget/kinds.d/M8.json
INSERT INTO core.projects (id, title, goal, data_policy) VALUES
    ('bench', 'Benchmark', 'Synthetic-truth benchmark runs (docs/EVALUATION.md)', 'cloud_ok') ON CONFLICT (id) DO NOTHING;
INSERT INTO core.settings (key, value, updated_by) VALUES
    ('eta.method', '"monte_carlo"'::jsonb, 'migration:0080'),
    ('bench.nightly_usd', '3.0'::jsonb, 'migration:0080'),                     -- §13 Q1
    ('bench.judge_usd', '1.0'::jsonb, 'migration:0080')                        -- §13 Q1
ON CONFLICT (key) DO NOTHING;

-- M8-D24: the same signature (privileges kept), the body of 0002 plus the two ids
CREATE OR REPLACE FUNCTION core.append_event(p_run text, p_kind text, p_actor text, p_data jsonb,
        p_step text DEFAULT NULL, p_attempt integer DEFAULT NULL, p_call_seq integer DEFAULT NULL,
        p_level text DEFAULT 'info', p_summary text DEFAULT '', p_cost jsonb DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE v_seq bigint; v_span text;
BEGIN
    UPDATE core.runs SET last_seq = last_seq + 1, updated_at = now() WHERE id = p_run RETURNING last_seq INTO v_seq;
    IF v_seq IS NULL THEN RAISE EXCEPTION 'append_event: unknown run %', p_run; END IF;
    v_span := CASE
        WHEN p_kind = 'llm.call' THEN 'dsa:span:llm:' || p_run || ':' || v_seq
        WHEN p_kind IN ('tool.call', 'tool.result', 'tool.refused') AND p_step IS NOT NULL AND p_attempt IS NOT NULL
             AND p_call_seq IS NOT NULL THEN 'dsa:span:tool:' || p_run || ':' || p_step || ':' || p_attempt || ':' || p_call_seq
        WHEN p_step IS NOT NULL AND p_attempt IS NOT NULL THEN 'dsa:span:step:' || p_run || ':' || p_step || ':' || p_attempt
        ELSE 'dsa:span:run:' || p_run END;
    INSERT INTO core.events (run_id, seq, kind, step_id, attempt, call_seq, actor, level, summary, data, cost, trace_id, span_id)
    VALUES (p_run, v_seq, p_kind, p_step, p_attempt, p_call_seq, p_actor, p_level, p_summary, p_data, p_cost,
            left(encode(sha256(convert_to('dsa:trace:' || p_run, 'UTF8')), 'hex'), 32),
            left(encode(sha256(convert_to(v_span, 'UTF8')), 'hex'), 16));
    PERFORM pg_notify('run_events', p_run || ':' || v_seq);
    RETURN v_seq;
END $$;

GRANT ALL ON core.eta_predictions, core.eta_runs, core.eta_calibration, core.export_cursors TO dsa_orchestrator;
GRANT SELECT ON core.eta_predictions, core.eta_runs, core.eta_calibration TO dsa_api;   -- RunCard and Ops (dsa_gateway: none)
