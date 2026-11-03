-- 0001_core_tables.sql (M1): the core tables of docs/TRD.md "Database schema", as amended by docs/contracts/M1.md §5.
-- Schema core and core.schema_migrations are created by the runner (ds_agents.db.migrate) before any numbered file.

CREATE TABLE core.projects (
    id            text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{1,39}$'),
    title         text NOT NULL,
    goal          text NOT NULL DEFAULT '',
    data_policy   text NOT NULL DEFAULT 'cloud_ok' CHECK (data_policy IN ('cloud_ok', 'redacted', 'local_only')),
    no_retention  boolean NOT NULL DEFAULT false,          -- true excludes Fable 5.1 (30-day retention)
    settings      jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE core.runs (
    id                text PRIMARY KEY CHECK (id ~ '^run_[0-9A-HJKMNP-TV-Z]{26}$'),   -- run_<ULID>
    project_id        text NOT NULL REFERENCES core.projects (id),
    tier              text NOT NULL CHECK (tier IN ('T0', 'T1', 'T2', 'T3')),
    status            text NOT NULL CHECK (status IN ('created', 'planning', 'awaiting_gate', 'running', 'draining',
                                                      'paused', 'paused_quota', 'completed', 'failed', 'cancelled')),
    title             text NOT NULL DEFAULT '',
    request           jsonb NOT NULL,                       -- text, attachments (art:// refs), flags, actor
    origin            text NOT NULL CHECK (origin IN ('telegram', 'console', 'cli', 'bench', 'fork')),
    data_policy       text NOT NULL CHECK (data_policy IN ('cloud_ok', 'redacted', 'local_only')),
    engines_profile   text NOT NULL,
    engines_snapshot  text,                                 -- art://<project>/sha256/<hex> of the resolved snapshot
    current_revision  integer,
    budget            jsonb NOT NULL DEFAULT '{}'::jsonb,   -- caps per ledger kind (docs/contracts/M1.md §7)
    last_seq          bigint NOT NULL DEFAULT 0,            -- per-run event counter (gapless)
    driver_epoch      bigint NOT NULL DEFAULT 0,            -- ADR-0001 items 1-2: bumped by every run-lease claim
    drain_requested   boolean NOT NULL DEFAULT false,
    parent_run_id     text REFERENCES core.runs (id),
    fork_of           jsonb,                                -- {run, revision, at_step}
    error             jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    finished_at       timestamptz
);
CREATE INDEX runs_project_created ON core.runs (project_id, created_at DESC);
CREATE INDEX runs_active ON core.runs (status)
    WHERE status IN ('planning', 'awaiting_gate', 'running', 'draining', 'paused', 'paused_quota');

CREATE TABLE core.plan_revisions (
    run_id           text NOT NULL REFERENCES core.runs (id),
    revision         integer NOT NULL CHECK (revision >= 1),
    parent_revision  integer,
    digest           text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    ir               jsonb NOT NULL,                        -- PlanRevision.model_dump(mode="json")
    reason           text NOT NULL,
    status           text NOT NULL CHECK (status IN ('draft', 'gated', 'approved', 'superseded', 'rejected')),
    approved_by      text,                                  -- 'owner:<tg id>' | 'auto:<policy id>'
    locked_at        timestamptz,                           -- pre-registration lock
    created_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, revision),
    FOREIGN KEY (run_id, parent_revision) REFERENCES core.plan_revisions (run_id, revision)
);
CREATE UNIQUE INDEX plan_one_approved ON core.plan_revisions (run_id) WHERE status = 'approved';

CREATE TABLE core.step_attempts (
    run_id         text NOT NULL,
    revision       integer NOT NULL,
    step_id        text NOT NULL,
    attempt        integer NOT NULL CHECK (attempt >= 1),
    step_key       text NOT NULL CHECK (step_key ~ '^[0-9a-f]{64}$'),
    status         text NOT NULL CHECK (status IN ('ready', 'running', 'waiting_gate', 'succeeded', 'degraded',
                                                   'failed', 'skipped', 'cancelled')),
    substrate_ref  text NOT NULL,                           -- "<run>:<rev>:<step>:<attempt>" (ADR-0001)
    resource       text NOT NULL CHECK (resource IN ('interactive', 'batch', 'gpu', 'argus')),
    outputs        jsonb NOT NULL DEFAULT '[]'::jsonb,      -- [{name, alias, sha256}]
    checks         jsonb NOT NULL DEFAULT '[]'::jsonb,      -- [{id, status, detail}]
    degradation    text,
    error          jsonb,
    started_at     timestamptz,
    finished_at    timestamptz,
    PRIMARY KEY (run_id, revision, step_id, attempt),
    FOREIGN KEY (run_id, revision) REFERENCES core.plan_revisions (run_id, revision)
);
CREATE UNIQUE INDEX step_one_live ON core.step_attempts (run_id, step_id)
    WHERE status IN ('running', 'waiting_gate');            -- never two live attempts of one step
CREATE INDEX step_memo ON core.step_attempts (step_key) WHERE status = 'succeeded';

CREATE TABLE core.event_kinds (                             -- the event kind registry (docs/contracts/M1.md §8)
    kind   text PRIMARY KEY CHECK (kind ~ '^[a-z_]+(\.[a-z0-9_]+)+$'),
    since  text NOT NULL CHECK (since ~ '^M[0-9]+[a-z]?$')   -- the piece whose migration added it
);

CREATE TABLE core.events (
    id        bigserial PRIMARY KEY,
    run_id    text NOT NULL REFERENCES core.runs (id),
    seq       bigint NOT NULL,
    ts        timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind      text NOT NULL REFERENCES core.event_kinds (kind) CHECK (kind ~ '^[a-z_]+(\.[a-z0-9_]+)+$'),
    step_id   text,
    attempt   integer,
    call_seq  integer,
    actor     text NOT NULL,                                -- system | owner:<id> | agent:<id> | service:<name>
    level     text NOT NULL DEFAULT 'info' CHECK (level IN ('debug', 'info', 'warn', 'error')),
    summary   text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 140),
    data      jsonb NOT NULL DEFAULT '{}'::jsonb
              CHECK (octet_length(data::text) <= 65536),    -- backstop; the wrapper offloads > 8 KB to the CAS (§8)
    cost      jsonb,
    trace_id  text,
    span_id   text,
    schema_v  smallint NOT NULL DEFAULT 1,
    UNIQUE (run_id, seq)
);

CREATE TABLE core.journal (
    call_key         text PRIMARY KEY CHECK (call_key ~ '^[0-9a-f]{64}$'),
    run_id           text NOT NULL,
    revision         integer NOT NULL,
    step_id          text NOT NULL,
    attempt          integer NOT NULL,
    call_seq         integer NOT NULL CHECK (call_seq >= 1),
    kind             text NOT NULL CHECK (kind IN ('llm', 'tool', 'sandbox', 'knowledge')),
    name             text NOT NULL,                         -- role id or tool name
    side_effect      text NOT NULL CHECK (side_effect IN ('L0', 'L1', 'L2', 'L3', 'L4')),
    request_sha256   text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),    -- canonical request body in the CAS
    response_sha256  text CHECK (response_sha256 ~ '^[0-9a-f]{64}$'),             -- response body in the CAS
    status           text NOT NULL CHECK (status IN ('issued', 'ok', 'error', 'retryable')),
                     -- ADR-0001 item 4: ok and error are final (never re-issued); issued and retryable are re-issued
    epoch            bigint NOT NULL,                       -- core.runs.driver_epoch of the latest issue
    issue_count      integer NOT NULL DEFAULT 1 CHECK (issue_count >= 1),   -- the latest issue's number (core.ledger.issue)
    error            jsonb,                                 -- {type, message} of the latest issue's failure
    started_at       timestamptz NOT NULL DEFAULT now(),    -- first issue
    finished_at      timestamptz,                           -- end of the latest issue
    UNIQUE (run_id, revision, step_id, attempt, call_seq),
    FOREIGN KEY (run_id, revision, step_id, attempt) REFERENCES core.step_attempts (run_id, revision, step_id, attempt),
    CONSTRAINT journal_ok_has_response CHECK ((status = 'ok') = (response_sha256 IS NOT NULL)),
    CONSTRAINT journal_issued_unfinished CHECK ((status = 'issued') = (finished_at IS NULL)),
    CONSTRAINT journal_failure_has_error CHECK ((status IN ('error', 'retryable')) = (error IS NOT NULL))
);

CREATE TABLE core.ledger_kinds (                            -- the ledger kind registry (docs/contracts/M1.md §7)
    kind   text PRIMARY KEY CHECK (kind ~ '^[a-z][a-z0-9_]*$'),
    unit   text NOT NULL CHECK (unit IN ('usd', 'count', 'cpu_s', 'bytes')),
    since  text NOT NULL CHECK (since ~ '^M[0-9]+[a-z]?$')
);

CREATE TABLE core.ledger (
    id         bigserial PRIMARY KEY,
    ts         timestamptz NOT NULL DEFAULT now(),
    run_id     text NOT NULL REFERENCES core.runs (id),
    step_id    text,
    call_key   text NOT NULL CHECK (call_key ~ '^[0-9a-f]{64}$'),   -- a journal call_key, or a keyed counter (§7)
    issue      integer NOT NULL DEFAULT 1 CHECK (issue >= 1),        -- core.journal.issue_count of that issue
    kind       text NOT NULL REFERENCES core.ledger_kinds (kind),
    phase      text NOT NULL CHECK (phase IN ('reserve', 'commit', 'release')),
    qty        numeric(24, 8) NOT NULL                              -- 8 decimals: llm.py prices to 1e-8 USD
               CONSTRAINT ledger_qty_check CHECK (qty >= 0 AND qty <> 'NaN'),   -- NaN sorts above every number
    estimated  boolean NOT NULL DEFAULT false,                      -- commit of a call whose price is unknown (TRD Budgets)
    provider   text,
    model      text,
    role       text,
    usage      jsonb,                                       -- prompt/completion/cache_read/cache_write/reasoning tokens
    price_ref  text,                                        -- pricing block "as_of" used
    UNIQUE (call_key, issue, kind, phase)
);
CREATE INDEX ledger_run_kind ON core.ledger (run_id, kind);
CREATE INDEX ledger_kind_ts ON core.ledger (kind, ts);
CREATE VIEW core.ledger_open AS
    SELECT r.* FROM core.ledger r
     WHERE r.phase = 'reserve'
       AND NOT EXISTS (SELECT 1 FROM core.ledger c
                        WHERE c.call_key = r.call_key AND c.issue = r.issue AND c.kind = r.kind
                          AND c.phase IN ('commit', 'release'));

CREATE TABLE core.gates (
    id              text PRIMARY KEY CHECK (id ~ '^gate_[0-9A-HJKMNP-TV-Z]{26}$'),
    run_id          text NOT NULL REFERENCES core.runs (id),
    revision        integer NOT NULL,
    step_id         text,                                   -- NULL for plan, report and phase gates
    kind            text NOT NULL CHECK (kind IN ('plan', 'report', 'phase', 'approve_l2', 'approve_l3', 'confirm_l4',
                                                  'review', 'deviation', 'method_choice', 'argus_plan')),
    status          text NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'approved', 'edited', 'rejected', 'expired', 'cancelled')),
    payload         jsonb NOT NULL,                         -- exactly what the owner is shown
    payload_sha256  text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),   -- a decision binds to this hash
    default_action  text NOT NULL CHECK (default_action IN ('approve', 'reject', 'choose_default')),
    decision        jsonb,                                  -- GateDecision (docs/contracts/M1.md §2.8)
    decided_by      text CHECK (decided_by ~ '^(owner:[0-9]+|auto:[a-z0-9_.-]+|timeout)$'),
    deadline_at     timestamptz,                            -- database clock (ADR-0001 item 5)
    created_at      timestamptz NOT NULL DEFAULT now(),
    decided_at      timestamptz,
    CONSTRAINT gates_decided_by_set CHECK ((status IN ('open', 'cancelled')) = (decided_by IS NULL)),
    CONSTRAINT gates_decision_set CHECK ((status IN ('open', 'cancelled')) = (decision IS NULL)),
    CONSTRAINT gates_confirm_l4_default CHECK (kind <> 'confirm_l4' OR default_action = 'reject'),
    CONSTRAINT gates_confirm_l4_owner CHECK (kind <> 'confirm_l4' OR status <> 'approved'
                                             OR coalesce(decided_by, '') LIKE 'owner:%'),
    CONSTRAINT gates_confirm_l4_not_edited CHECK (kind <> 'confirm_l4' OR status <> 'edited')
);
CREATE INDEX gates_open ON core.gates (run_id) WHERE status = 'open';
CREATE INDEX gates_deadline ON core.gates (deadline_at) WHERE status = 'open';

CREATE TABLE core.questions (
    id              text PRIMARY KEY CHECK (id ~ '^q_[0-9A-HJKMNP-TV-Z]{26}$'),
    batch_id        text NOT NULL,                          -- one card per batch (PRD FR-2)
    run_id          text NOT NULL REFERENCES core.runs (id),
    step_id         text,
    question        text NOT NULL,
    options         jsonb NOT NULL DEFAULT '[]'::jsonb,     -- [{id, label}]
    default_option  text,
    consequence     text NOT NULL DEFAULT '',               -- what the default does
    status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'defaulted', 'cancelled')),
    answer          jsonb,
    answered_by     text,
    deadline_at     timestamptz,                            -- database clock
    created_at      timestamptz NOT NULL DEFAULT now(),
    answered_at     timestamptz
);
CREATE INDEX questions_open ON core.questions (run_id, batch_id) WHERE status = 'open';

CREATE TABLE core.commands (
    id          bigserial PRIMARY KEY,
    kind        text NOT NULL CHECK (kind IN ('start_run', 'gate_decision', 'answer', 'cancel', 'continue', 'fork',
                                              'retry_step', 'replan', 'ingest', 'set_engines', 'set_setting')),
    run_id      text,
    payload     jsonb NOT NULL,
    actor       text NOT NULL,                              -- telegram:<id> | console:<id> | cli | system
    dedupe_key  text UNIQUE,                                -- callback_query id, client request id
    status      text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'taken', 'done', 'rejected')),
    result      jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    taken_at    timestamptz,
    done_at     timestamptz
);
CREATE INDEX commands_new ON core.commands (id) WHERE status = 'new';

CREATE TABLE core.outbox (
    id               bigserial PRIMARY KEY,
    dedupe_key       text NOT NULL UNIQUE,                  -- call_key for L3+, "<run>:<card>:<seq>" for chat
    kind             text NOT NULL,                         -- tg.send | tg.edit | tg.document | publish | sql.write | ... (M2)
    side_effect      text NOT NULL CHECK (side_effect IN ('L1', 'L2', 'L3', 'L4')),
    consumer         text NOT NULL CHECK (consumer IN ('gateway', 'orchestrator')),
    run_id           text REFERENCES core.runs (id),
    gate_id          text REFERENCES core.gates (id),
    payload          jsonb NOT NULL,
    status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'in_flight', 'done', 'failed', 'unknown')),
    attempts         integer NOT NULL DEFAULT 0,
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    lease_until      timestamptz,
    result           jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    done_at          timestamptz,
    CONSTRAINT outbox_l3_needs_gate CHECK (side_effect NOT IN ('L3', 'L4') OR gate_id IS NOT NULL)
);
CREATE INDEX outbox_due ON core.outbox (consumer, next_attempt_at) WHERE status IN ('pending', 'failed');

CREATE TABLE core.artifacts (
    alias           text PRIMARY KEY
                    CHECK (alias ~ '^art://[a-z0-9][a-z0-9-]{1,39}/run_[0-9A-HJKMNP-TV-Z]{26}/(_run|[a-z][a-z0-9_]*(\.[a-z0-9_]+)+)/[a-z][a-z0-9_]*$'),
    sha256          text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    project_id      text NOT NULL REFERENCES core.projects (id),
    run_id          text NOT NULL REFERENCES core.runs (id),
    revision        integer NOT NULL CHECK (revision >= 0),  -- the binding's (revision, attempt); (0, 0) for "_run" aliases
    attempt         integer NOT NULL CHECK (attempt >= 0),   -- rebinding only moves forward (docs/contracts/M1.md §6)
    kind            text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),   -- ArtifactKind (docs/contracts/M1.md §2.2)
    media_type      text NOT NULL,
    size_bytes      bigint NOT NULL CHECK (size_bytes >= 0),
    storage         text NOT NULL CHECK (storage IN ('cas', 'lake')),
    location        text NOT NULL,                          -- relative to the store root
    contract        text,                                   -- schema id, e.g. split_spec.v1
    meta            jsonb NOT NULL DEFAULT '{}'::jsonb,     -- columns, rows, preview alias, figure size...
    lineage         jsonb NOT NULL DEFAULT '{}'::jsonb,     -- {run, revision, step, attempt, inputs[sha], cells[], image, seed}
    checks_passed   text[] NOT NULL DEFAULT '{}',
    published_path  text,                                   -- relative to workspace\, once published
    created_at      timestamptz NOT NULL DEFAULT now(),     -- first binding
    bound_at        timestamptz NOT NULL DEFAULT now(),     -- latest binding
    CONSTRAINT artifacts_alias_project CHECK (split_part(alias, '/', 3) = project_id),
    CONSTRAINT artifacts_alias_run CHECK (split_part(alias, '/', 4) = run_id),
    CONSTRAINT artifacts_run_input_binding CHECK ((split_part(alias, '/', 5) = '_run') = (revision = 0 AND attempt = 0)),
    CONSTRAINT artifacts_step_binding CHECK (revision = 0 OR attempt >= 1)
);
CREATE INDEX artifacts_identity ON core.artifacts (project_id, sha256);
CREATE INDEX artifacts_run ON core.artifacts (run_id);

CREATE TABLE core.step_stats (
    key        text PRIMARY KEY,                            -- '<cookbook.step>|<agent>|<profile>/<tier>|<size_bucket>'
    n          integer NOT NULL DEFAULT 0,
    mu         double precision NOT NULL,                   -- Normal-inverse-gamma posterior on log seconds
    kappa      double precision NOT NULL,
    alpha      double precision NOT NULL,
    beta       double precision NOT NULL,
    prior      jsonb NOT NULL,                              -- {p50_s, p80_s, source: cookbook|noetrix_stats|argus}
    recent_s   double precision[] NOT NULL DEFAULT '{}',    -- last 50 durations
    p80_hits   integer NOT NULL DEFAULT 0,
    p80_total  integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE core.settings (
    key         text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_.]*$'),    -- budget.daily_usd, gates.auto_approve, ...
    value       jsonb NOT NULL,
    updated_by  text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- support tables
CREATE TABLE core.sessions (token_sha256 text PRIMARY KEY, user_id bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL, revoked boolean NOT NULL DEFAULT false);
CREATE TABLE core.tg_messages (chat_id bigint NOT NULL, message_id bigint NOT NULL,
    kind text NOT NULL CHECK (kind IN ('progress', 'gate', 'question', 'result', 'problem', 'notice')),
    run_id text REFERENCES core.runs (id), gate_id text REFERENCES core.gates (id), batch_id text,
    step_id text, revision integer, last_render_sha256 text, last_edit_at timestamptz,
    PRIMARY KEY (chat_id, message_id));
CREATE TABLE core.heartbeats (service text NOT NULL, instance text NOT NULL,
    beat_at timestamptz NOT NULL DEFAULT now(), detail jsonb NOT NULL DEFAULT '{}'::jsonb, PRIMARY KEY (service, instance));
