-- 0040_sandbox_executions.sql (M4a; ADR-0008 §1.3 c): one row per committed execute call. Written by M4b's sandbox tool in
-- durable_call's phase (c) on_commit, never by sandboxd (M4a-D2). The DDL is ADR-0008 §1.3 c's, verbatim.
CREATE TABLE core.sandbox_executions (
    call_key          text PRIMARY KEY REFERENCES core.journal (call_key),
    run_id            text NOT NULL,
    revision          integer NOT NULL,
    step_id           text NOT NULL,
    attempt           integer NOT NULL,
    kernel_id         text NOT NULL,
    profile           text NOT NULL CHECK (profile IN ('small', 'medium', 'large', 'gpu')),
    image_digest      text NOT NULL CHECK (image_digest ~ '^sha256:[0-9a-f]{64}$'),
    status            text NOT NULL CHECK (status IN ('ok', 'error', 'timeout', 'oom', 'interrupted', 'lost')),
    duration_ms       bigint NOT NULL,
    queued_ms         bigint NOT NULL,
    cpu_s             numeric(16, 6),              -- NULL in a measurement column: not measured, or replaced (§1.3 b)
    cpu_s_between     numeric(16, 6),
    cpu_contended     boolean NOT NULL,
    mem_peak          bigint,
    mem_need_peak     bigint,
    mem_need_start    bigint,
    oom_killed        boolean NOT NULL,
    oom_cause         text CHECK (oom_cause IN ('limit', 'vm', 'unknown')),
    disk_write_bytes  bigint,
    disk_write_bytes_between bigint,
    prev_execute      jsonb,                       -- {run_id, step_id, attempt} of the kernel's previous execute, or NULL
    kernel_seq        bigint,
    input_bytes       bigint NOT NULL,             -- sum of size_bytes of the inputs the task was launched with: StartStep.inputs
                                                   -- for a new attempt; on a resume (StartStep.inputs is ()), the inputs
                                                   -- M3a's applier rebuilds and checks against the step key
    inputs            jsonb NOT NULL,              -- [[name, sha256], ...] sorted; rows and columns come from these artifacts
    measured_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sandbox_executions_oom_cause_iff_killed CHECK ((oom_cause IS NULL) = (NOT oom_killed)),
    FOREIGN KEY (run_id, revision, step_id, attempt) REFERENCES core.step_attempts (run_id, revision, step_id, attempt)
);

CREATE INDEX sandbox_executions_attempt ON core.sandbox_executions (run_id, step_id, attempt);
GRANT SELECT, INSERT ON core.sandbox_executions TO dsa_orchestrator;
