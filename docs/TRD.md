# TRD: DS Agents technical requirements and design

> **Status:** v1, 2026-11-01. Authored by Opus 5.5 from [`debate/CONSENSUS.md`](debate/CONSENSUS.md), which wins on any conflict. A change to a decision needs an ADR in `docs/adr/`. Contracts frozen per milestone live in `docs/contracts/M<n>.md`, and this TRD is kept in sync with them by `dsa-docs-keeper`.
> **Scope:** the technical design that the build sessions implement. Requirements are in [`PRD.md`](PRD.md), screens in [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md) and [`CONSOLE_UX_BRIEF.md`](CONSOLE_UX_BRIEF.md), setup in [`TELEGRAM_PC_LINK.md`](TELEGRAM_PC_LINK.md), integrations in [`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md) and [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md), cookbook format in `COOKBOOKS.md`, and the benchmark in `EVALUATION.md`.
> **Reconciled differences:**
>
> - The `api` service listens on **`:8790`** (CONSENSUS D3). Older drafts that say `:8797` are superseded.
> - ETA shows **p50 and p80**, with p80 calibrated to 75–85% coverage (CONSENSUS D12). PRD mentions of p90 are superseded.

## Contents

[Overview](#overview) · [Services, networks, volumes, ports](#services-networks-volumes-ports) · [Storage layout](#storage-layout) · [Database schema](#database-schema) · [Plan IR](#plan-ir) · [Compiler and validator](#compiler-and-validator) · [Scheduling](#scheduling) · [Run substrate](#run-substrate) · [Step runtime](#step-runtime) · [Journal, replay, fork](#journal-replay-fork) · [Gates and questions](#gates-and-questions) · [Sandbox](#sandbox) · [Knowledge routing](#knowledge-routing) · [Data policy](#data-policy) · [Budgets](#budgets) · [Engines](#engines) · [Events](#events) · [ETA](#eta) · [Security](#security) · [Mini App API](#mini-app-api) · [Telegram gateway](#telegram-gateway) · [ARGUS and Noetrix clients](#argus-and-noetrix-clients) · [Observability](#observability) · [Benchmark and gates](#benchmark-and-gates) · [Deployment](#deployment) · [CLI](#cli) · [NFR traceability](#nfr-traceability) · [Pinned versions](#pinned-versions) · [Open items](#open-items)

---

## Overview

A request becomes a **run**. The `intake` agent classifies its tier (T0–T3). For T1, the compiler builds a plan from one cookbook step; for T2/T3, the `planner` selects cookbooks and parameters and the compiler expands them. Every plan is an immutable, digested **plan revision** that passes a gate (automatically within policy). A pure **`schedule(plan, state)`** decides which steps start. Each step runs as a durable workflow on the **run substrate** (the in-house reconciler, plan A per ADR-0001, owner-accepted), and every LLM and tool call inside it is a durable, recorded call. Agents act through allow-listed tools. Compute runs in per-project **kernels** behind `sandboxd`. Steps exchange **artifacts**, identified by sha256. The `critic` reviews the plan, the results and the grounding. The `reporter` writes the deliverables, which are published to the owner's workspace. Every state change is an **event** in Postgres, pushed to Telegram cards and the Mini App.

```mermaid
flowchart LR
  TG[Telegram] -->|long poll| GW[gateway]
  WV[Mini App] -->|tunnel| API[api :8790]
  GW -->|commands| PG[(postgres)]
  API -->|commands| PG
  PG -->|NOTIFY commands| ORC[orchestrator<br/>schedule · substrate · step runtime]
  ORC -->|events, outbox| PG
  PG -->|NOTIFY run_events| GW & API
  ORC -->|profile only| SBX[sandboxd :8791] --> K[kernels<br/>per project, no egress]
  ORC --> LLM[(providers via ds_agents.llm)]
  ORC --> NX[(Noetrix)] & AR[(ARGUS)]
  ORC -->|publish| WS[(A:/DS_Agents/workspace)]
```

## Services, networks, volumes, ports

All backend processes are Linux containers in one Compose project `dsagents` running on Docker Desktop (WSL2 engine) or Docker Engine in a WSL2 distro; ADR-0002 decides which. One image, `dsa/core`, holds the Python package; services differ by command. Kernel images are separate.

| Service | Image / command | Port (host binding) | Networks | Holds secrets | Restart |
|---|---|---|---|---|---|
| `postgres` | `pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8` | 5432 (`127.0.0.1:55432`) | `dsa_core` | DB superuser password | unless-stopped |
| `migrate` | `dsa/core` `dsa db migrate` (one-shot, before the others) | none | `dsa_core` | DB admin URL | no |
| `gateway` | `dsa/core` `dsa serve gateway` | none (outbound only) | `dsa_core` (+ default egress) | `DSA_TELEGRAM_BOT_TOKEN`, DB URL (role `dsa_gateway`) | unless-stopped |
| `api` | `dsa/core` `dsa serve api` | 8790 (`127.0.0.1:8790`) | `dsa_core` | `DSA_INITDATA_KEY` (derived, not the bot token), DB URL (`dsa_api`) | unless-stopped |
| `orchestrator` | `dsa/core` `dsa serve orchestrator` | none (health is `core.heartbeats`; no HTTP endpoint and no Prometheus `/metrics`, M8-D23) | `dsa_core` (+ egress) | provider keys, `RAG_API_TOKEN`, `ARGUS_LINK_TOKEN`, `DSA_SANDBOXD_TOKEN`, DB URL (`dsa_orchestrator`) | unless-stopped |
| `sandboxd` | `dsa/core` `dsa serve sandboxd` | 8791 (not published) | `dsa_core` + every `dsa_sbx_<project>` | `DSA_SANDBOXD_TOKEN`, Docker socket | unless-stopped |
| `egress` | Squid, pinned at M4 | 3128 (not published) | `dsa_egress` (+ project networks while a grant is active) | none | unless-stopped |
| `cloudflared` | `cloudflare/cloudflared` (digest at M0), profile `tunnel` | none | `dsa_core` (+ egress) | `DSA_CF_TUNNEL_TOKEN` | unless-stopped |
| `phoenix` | Arize Phoenix, pinned by index digest in `compose.obs.yaml` (tag in the comment), profile `obs`; no credential, hardened by the keys of [Observability](#observability) | 6006 (`127.0.0.1:6006`) | `dsa_core` | none | unless-stopped |
| `mlflow` | MLflow, pinned by index digest in `compose.obs.yaml`, profile `obs`; SQLite and artifacts in `dsa_mlflow` (M8-D28), host check limited to its own names | 5000 (`127.0.0.1:5000`) | `dsa_core` | none (no credential) | unless-stopped |
| `kernel-<project>-<lang>` | `dsa/ds-py*` / `dsa/ds-r`, created by `sandboxd` only | 8800 inside the container, never published | `dsa_sbx_<project>` (internal) | a per-kernel token only | no (reaped) |

**Networks.**

- `dsa_core` is a bridge network for the control plane.
- `dsa_sbx_<project>` is created by `sandboxd` with `internal: true`, so it has no route out. `sandboxd` attaches itself to each one. The orchestrator reaches kernels **only through `sandboxd`** (a strict reading of D5), and kernel code can reach nothing but `sandboxd` and, while a grant is active, `egress`.
- `dsa_egress` is a bridge network with internet access, used only by `egress`.

**Volumes.** Named volumes live on ext4 inside the Docker VHDX. The layout below relocates the VHDX under `A:\DS_Agents\runtime\docker-data`, so that all files live under `A:\DS_Agents` (C1); on the owner's PC it stays on the NVMe `G:` at `G:\DockerData\DockerDesktopWSL` (ADR-0009, accepted 2026-11-03, which relaxes C1 for this development PC).

- `dsa_pg`: the database.
- `dsa_cas`: artifact blobs.
- `dsa_projects`: hot working sets. Kernels mount it per project with `volume-subpath=<slug>`; that needs Docker Engine ≥ 26, checked in M0, with per-project volumes as the fallback (M0: Engine 29.9.2 supports it, so the fallback is not needed; ADR-0004).
- `dsa_hf_cache`: model downloads.
- `dsa_mlflow`: MLflow's SQLite database and artifacts.
- `dsa_phoenix`: Phoenix's SQLite database (`PHOENIX_WORKING_DIR`).

**Bind mounts** (NTFS, through Docker Desktop's file sharing):

- `A:\DS_Agents\workspace`: read-write for the orchestrator's publisher; `inbox\` is read-only except for moves to `done\`.
- `A:\DS_Agents\app\config`: read-only for every `dsa/core` service.
- `cookbooks\` and `skills\`: read-only for the orchestrator.
- `runtime\logs`: read-write.
- `backups\`: only for the `backup` job.

Postgres data **never** sits on a bind mount.

**Compose sketch** (the real file is `compose.yaml`, frozen in M1 and M2 contracts):

```yaml
name: dsagents
x-core: &core
  image: dsa/core:${DSA_VERSION:-dev}
  restart: unless-stopped
  environment: &core-env
    DS_AGENTS_HOME: /srv/dsa
    DSA_LOG_FORMAT: json
  volumes:
    - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/app/config:/srv/dsa/config:ro
    - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/runtime/logs:/srv/dsa/logs
  networks: [dsa_core]
  depends_on:
    migrate: {condition: service_completed_successfully}
services:
  postgres:
    image: pgvector/pgvector:0.8.7-pg17
    environment: {POSTGRES_DB: dsa, POSTGRES_USER: dsa_admin, POSTGRES_PASSWORD: "${DSA_PG_ADMIN_PASSWORD}"}
    volumes: [dsa_pg:/var/lib/postgresql/data]
    ports: ["127.0.0.1:55432:5432"]
    healthcheck: {test: ["CMD-SHELL", "pg_isready -U dsa_admin -d dsa"], interval: 10s, retries: 30}
    networks: [dsa_core]
  migrate:
    <<: *core
    restart: "no"
    command: ["dsa", "db", "migrate"]
    environment: {<<: *core-env, DSA_DB_URL: "${DSA_DB_ADMIN_URL}"}
    depends_on: {postgres: {condition: service_healthy}}
  gateway:
    <<: *core
    command: ["dsa", "serve", "gateway"]
    environment: {<<: *core-env, DSA_DB_URL: "${DSA_DB_GATEWAY_URL}",
                  DSA_TELEGRAM_BOT_TOKEN: "${DSA_TELEGRAM_BOT_TOKEN}",
                  DSA_TELEGRAM_ALLOWED_USER_ID: "${DSA_TELEGRAM_ALLOWED_USER_ID}"}
  api:
    <<: *core
    command: ["dsa", "serve", "api"]
    ports: ["127.0.0.1:8790:8790"]
    environment: {<<: *core-env, DSA_DB_URL: "${DSA_DB_API_URL}", DSA_INITDATA_KEY: "${DSA_INITDATA_KEY}",
                  DSA_TELEGRAM_ALLOWED_USER_ID: "${DSA_TELEGRAM_ALLOWED_USER_ID}"}
  orchestrator:
    <<: *core
    command: ["dsa", "serve", "orchestrator"]
    stop_grace_period: 120s                      # drain: finish the current call, keep state
    env_file: [.env.orchestrator]                # generated by `dsa secrets split`: provider keys + tokens only
    volumes:
      - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/app/config:/srv/dsa/config:ro
      - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/app/cookbooks:/srv/dsa/cookbooks:ro
      - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/app/skills:/srv/dsa/skills:ro
      - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/workspace:/srv/dsa/workspace
      - ${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/runtime/logs:/srv/dsa/logs
      - dsa_cas:/srv/dsa/cas
      - dsa_projects:/srv/dsa/projects
  sandboxd:
    <<: *core
    command: ["dsa", "serve", "sandboxd"]
    environment: {<<: *core-env, DSA_SANDBOXD_TOKEN: "${DSA_SANDBOXD_TOKEN}"}
    volumes: ["/var/run/docker.sock:/var/run/docker.sock", "dsa_projects:/srv/dsa/projects"]
volumes: {dsa_pg: {}, dsa_cas: {}, dsa_projects: {}, dsa_hf_cache: {}}   # dsa_mlflow and dsa_phoenix are declared by compose.obs.yaml
networks: {dsa_core: {}, dsa_egress: {}}
```

**Windows host settings** (documented in `TELEGRAM_PC_LINK.md`, measured in M0):

- the Docker disk image location;
- a `.wslconfig` memory cap (ADR-0006, proposed: no cap is chosen until the owner picks the Noetrix reserve `R`, which is still open);
- an unattended boot (ADR-0002).

## Storage layout

`DS_AGENTS_HOME` is `A:\DS_Agents` on the host and `/srv/dsa` inside containers. Code derives every path from `ds_agents.config.paths()` and never from a literal `A:`.

```text
A:\DS_Agents\                         host view (DS_AGENTS_HOME_HOST)        container view (/srv/dsa)
├─ app\                               git checkout                           —
│  ├─ .env, .env.orchestrator         secrets (gitignored)                   (env only)
│  ├─ config\                         dsa.yaml · ds_agents_engines.json ·    /srv/dsa/config (ro)
│  │                                  engines.local.json · policies.yaml · agents\*.yaml
│  ├─ cookbooks\<area>\<id>.md        cookbooks (Obsidian-editable)          /srv/dsa/cookbooks (ro)
│  └─ skills\<pack>\                  SKILL.md · checks\ · templates\ ·      /srv/dsa/skills (ro)
│                                     rubrics\ · tables\*.csv
├─ runtime\
│  ├─ docker-data\                    VHDX: dsa_pg · dsa_cas · dsa_projects · dsa_hf_cache · dsa_mlflow
│  │                                  (owner's PC: the VHDX stays at G:\DockerData\DockerDesktopWSL, ADR-0009)
│  │   dsa_cas:      cas/sha256/<ab>/<cd>/<hex>                              /srv/dsa/cas
│  │   dsa_projects: <slug>/{raw,bronze,silver,gold,work,notebooks}/,        /srv/dsa/projects
│  │                 <slug>/warehouse.duckdb
│  ├─ cache\                          Paths.cache (contract M1 §4)           /srv/dsa/cache
│  └─ logs\<service>.jsonl            rotated (50 MB × 5)                    /srv/dsa/logs
├─ workspace\                         NTFS, owner-facing, written once       /srv/dsa/workspace
│  ├─ inbox\  inbox\done\             drop zone for files
│  └─ projects\<slug>\                PROJECT.md · runs\<run_id>\{plan.yaml, report.md|.html|.pdf,
│                                     evidence.json, events.jsonl, notebooks\, figures\, manifest.json} · data\ · models\
└─ backups\                           pg_dump -Fc (14 nightly) · cas-manifest-<date>.json
```

**Rules.**

1. **Truth is Postgres plus the CAS.** `workspace\` is a published view, written once via a temporary file and rename. An edit there comes back only through `/import`, which creates a new artifact.
2. **Artifact identity is the sha256.** The registry maps the readable alias `art://<project>/<run>/<step>/<name>` to the identity `art://<project>/sha256/<hex>`. Large Parquet outputs may stay in the lake (`storage = lake`), named `<table>/<hex>.parquet`, and are never rewritten.
3. **Nothing lives in a synced folder.** The publisher refuses a workspace path inside OneDrive or Dropbox.
4. **ADR-0003** (accepted 2026-11-02): the CAS's primary copies stay on the ext4 named volume `dsa_cas`; NTFS holds the published workspace and exports (plus the inbox, logs and backups), never CAS primary copies.

Alias binding, blob writes, lake registration and the synced-folder check (`LocalCas` and the JSONL mirror refuse such a path too) are frozen in `docs/contracts/M1.md` §6 (M1-D16, M1-D30).

**`ds_agents.config.Paths` alignment (an M1 work package).** The current properties `projects, runs, datasets, artifacts, reports, sandboxes, state` predate this layout. They are replaced by:

| Property | Container path |
|---|---|
| `config` | `/srv/dsa/config` |
| `cookbooks` | `/srv/dsa/cookbooks` |
| `skills` | `/srv/dsa/skills` |
| `workspace` | `/srv/dsa/workspace` |
| `inbox` | `/srv/dsa/workspace/inbox` |
| `published(project)` | `/srv/dsa/workspace/projects/<slug>` |
| `cas` | `/srv/dsa/cas` |
| `projects` | `/srv/dsa/projects` (hot) |
| `logs` | `/srv/dsa/logs` |
| `cache` | `/srv/dsa/cache` |

`backups` is reserved for the backup job only.

The host view, `DSA_PATHS_VIEW` and `PathUnavailable` (`cas` and `projects` have no host path) are frozen in `docs/contracts/M1.md` §4 (M1-D20).

## Database schema

**Databases.**

- `dsa`: our schema `core`.
- `dsa_dbos_sys`: DBOS's system database, present only if plan B (DBOS, ADR-0001) is invoked; the reconciler needs no second system database. It is migrated by DBOS itself at launch, so DBOS version churn cannot collide with our migrations; that is M0 bake-off criterion 10.
- No `mlflow` database: MLflow keeps its own SQLite file in its volume (M8-D28; the official image's Postgres driver was not verified).

**Migrations** are numbered SQL files, `src/ds_agents/db/migrations/NNNN_<name>.sql`. `dsa db migrate` applies them, one transaction each, recorded in `core.schema_migrations(version, name, sha256, applied_at)`; a checksum mismatch is fatal. Out-of-order files, missing files and per-milestone numbering are frozen in `docs/contracts/M1.md` §5.2 and §5.4 (M1-D14, M1-D22).

**Roles:**

- `dsa_orchestrator`: all privileges on `core`.
- `dsa_api`: `SELECT` on `core`; `INSERT` on `commands` and `sessions`.
- `dsa_gateway`: `SELECT` on runs, events, gates, questions, settings and heartbeats; `INSERT` on commands and heartbeats; all on `tg_messages`; outbox access only through `core.outbox_take('gateway', …)`.

In M1 the roles are NOLOGIN until M2 gives each service its login, and the gateway has no outbox access before M2's outbox contract; the grants as built are in `docs/contracts/M1.md` §5.7.

All time values come from the database clock. One named exception: an `EvidenceItem.retrieved_at` is read from the producing tool call's journaled body (the tool ran once, and replay reads it back), so a replay never re-reads a clock (M6-D49).

```sql
CREATE SCHEMA IF NOT EXISTS core;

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
    budget            jsonb NOT NULL DEFAULT '{}'::jsonb,   -- caps per ledger kind (see Budgets)
    last_seq          bigint NOT NULL DEFAULT 0,            -- per-run event counter (gapless)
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
    substrate_ref  text NOT NULL,                           -- key "<run>:<rev>:<step>:<attempt>" (reconciler; DBOS workflow id under plan B)
    resource       text NOT NULL,                           -- interactive | batch | gpu | argus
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

CREATE TABLE core.events (
    id        bigserial PRIMARY KEY,
    run_id    text NOT NULL REFERENCES core.runs (id),
    seq       bigint NOT NULL,
    ts        timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind      text NOT NULL CHECK (kind ~ '^[a-z_]+(\.[a-z0-9_]+)+$'),
    step_id   text,
    attempt   integer,
    call_seq  integer,
    actor     text NOT NULL,                                -- system | owner:<id> | agent:<id> | service:<name>
    level     text NOT NULL DEFAULT 'info' CHECK (level IN ('debug', 'info', 'warn', 'error')),
    summary   text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 140),
    data      jsonb NOT NULL DEFAULT '{}'::jsonb,
    cost      jsonb,
    trace_id  text,
    span_id   text,
    schema_v  smallint NOT NULL DEFAULT 1,
    UNIQUE (run_id, seq)
);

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

CREATE TABLE core.journal (
    call_key         text PRIMARY KEY CHECK (call_key ~ '^[0-9a-f]{64}$'),
    run_id           text NOT NULL,
    revision         integer NOT NULL,
    step_id          text NOT NULL,
    attempt          integer NOT NULL,
    call_seq         integer NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('llm', 'tool', 'sandbox', 'knowledge')),
    name             text NOT NULL,                         -- role id or tool name
    side_effect      text NOT NULL CHECK (side_effect IN ('L0', 'L1', 'L2', 'L3', 'L4')),
    request_sha256   text NOT NULL,                         -- canonical request body in the CAS
    response_sha256  text,                                  -- response body in the CAS (NULL while in flight)
    status           text NOT NULL CHECK (status IN ('issued', 'ok', 'error', 'retryable')),
    error            jsonb,
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    UNIQUE (run_id, revision, step_id, attempt, call_seq),
    FOREIGN KEY (run_id, revision, step_id, attempt) REFERENCES core.step_attempts (run_id, revision, step_id, attempt)
);

CREATE TABLE core.ledger (
    id         bigserial PRIMARY KEY,
    ts         timestamptz NOT NULL DEFAULT now(),
    run_id     text NOT NULL REFERENCES core.runs (id),
    step_id    text,
    call_key   text NOT NULL,
    issue      integer NOT NULL DEFAULT 1 CHECK (issue >= 1),       -- a re-issued call reserves and settles again (M1-D21)
    kind       text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]*$'),   -- see Budgets
    phase      text NOT NULL CHECK (phase IN ('reserve', 'commit', 'release')),
    qty        numeric(24, 8) NOT NULL CHECK (qty >= 0 AND qty <> 'NaN'),   -- 8 decimals: llm.py prices to 1e-8 USD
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
                        WHERE c.call_key = r.call_key AND c.issue = r.issue AND c.kind = r.kind AND c.phase IN ('commit', 'release'));

CREATE TABLE core.gates (
    id              text PRIMARY KEY,                       -- gate_<ULID>
    run_id          text NOT NULL REFERENCES core.runs (id),
    revision        integer NOT NULL,
    step_id         text,                                   -- NULL for plan, report and phase gates
    kind            text NOT NULL CHECK (kind IN ('plan', 'report', 'phase', 'approve_l2', 'approve_l3', 'confirm_l4',
                                                  'review', 'deviation', 'method_choice', 'argus_plan')),
    status          text NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'approved', 'edited', 'rejected', 'expired', 'cancelled')),
    payload         jsonb NOT NULL,                         -- exactly what the owner is shown
    payload_sha256  text NOT NULL,                          -- a decision binds to this hash (no TOCTOU)
    default_action  text NOT NULL CHECK (default_action IN ('approve', 'reject', 'choose_default')),
    decision        jsonb,                                  -- {action, changes?, feedback?, option?}
    decided_by      text,                                   -- owner:<id> | auto:<policy> | timeout
    deadline_at     timestamptz,                            -- database clock; the timeout (ADR-0001 item 5, M1-D15)
    created_at      timestamptz NOT NULL DEFAULT now(),
    decided_at      timestamptz,
    CHECK (kind <> 'confirm_l4' OR default_action = 'reject'),
    CHECK (kind <> 'confirm_l4' OR status <> 'approved' OR coalesce(decided_by, '') LIKE 'owner:%')
);
CREATE INDEX gates_open ON core.gates (run_id) WHERE status = 'open';

CREATE TABLE core.questions (
    id              text PRIMARY KEY,                       -- q_<ULID>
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
    deadline_at     timestamptz,                            -- database clock; the timeout (M1-D15)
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
    dedupe_key  text UNIQUE,                                -- tg:<chat_id>:<message_id>, cb:<callback_query.id> (gateway); api:<client request id> (M2a §4.1)
    status      text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'taken', 'done', 'rejected')),
    result      jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    taken_at    timestamptz,
    done_at     timestamptz
);
CREATE INDEX commands_new ON core.commands (id) WHERE status = 'new';
-- AFTER INSERT trigger: pg_notify('commands', NEW.id::text)

CREATE TABLE core.outbox (
    id               bigserial PRIMARY KEY,
    dedupe_key       text NOT NULL UNIQUE,                  -- call_key for L3+, "<run>:<card>:<seq>" for chat
    kind             text NOT NULL,                         -- tg.send | tg.edit | tg.document | publish | sql.write |
                                                            -- vault.ingest | git.push | mlflow.mirror | argus.cancel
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
    CHECK (side_effect NOT IN ('L3', 'L4') OR gate_id IS NOT NULL)
);
CREATE INDEX outbox_due ON core.outbox (consumer, next_attempt_at) WHERE status IN ('pending', 'failed');

CREATE TABLE core.artifacts (
    alias           text PRIMARY KEY CHECK (alias ~ '^art://[a-z0-9-]+/.+$'),
    sha256          text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    project_id      text NOT NULL REFERENCES core.projects (id),
    kind            text NOT NULL,                          -- ArtifactKind, "<family>.<format>" (M1 §2.2): result.json, table.parquet, ...
    media_type      text NOT NULL,
    size_bytes      bigint NOT NULL CHECK (size_bytes >= 0),
    storage         text NOT NULL CHECK (storage IN ('cas', 'lake')),
    location        text NOT NULL,                          -- relative to the store root
    contract        text,                                   -- JSON-schema id, e.g. split_spec.v1
    meta            jsonb NOT NULL DEFAULT '{}'::jsonb,     -- columns, rows, preview alias, figure size...
    lineage         jsonb NOT NULL DEFAULT '{}'::jsonb,     -- {run, revision, step, attempt, inputs[sha], cells[], image, seed}
    checks_passed   text[] NOT NULL DEFAULT '{}',
    published_path  text,                                   -- relative to workspace\, once published
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX artifacts_identity ON core.artifacts (project_id, sha256);

CREATE TABLE core.step_stats (
    key        text PRIMARY KEY,                            -- '<cookbook>.<step>|<agent>|<profile>/<run tier>|<size_bucket>' (see ETA)
    n          integer NOT NULL DEFAULT 0,
    mu         double precision NOT NULL,                   -- Normal-inverse-gamma posterior on log seconds
    kappa      double precision NOT NULL,
    alpha      double precision NOT NULL,
    beta       double precision NOT NULL,
    prior      jsonb NOT NULL,                              -- {p50_s, p80_s, source: cookbook|noetrix_stats|argus|default}
    recent_s   double precision[] NOT NULL DEFAULT '{}',    -- last 50 durations
    p80_hits   integer NOT NULL DEFAULT 0,                  -- calibration: finished under the p80 predicted at start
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
CREATE TABLE core.evidence_index (               -- 0060 (M6 §3.8): one row per item of a stored bundle
    bundle_sha256 text NOT NULL, item_id text NOT NULL CHECK (item_id ~ '^(nx|ar|wb|af|cp|ow|mk)[0-9]{3}$'),
    project_id text NOT NULL REFERENCES core.projects (id), run_id text NOT NULL REFERENCES core.runs (id), step_id text,
    source_kind text NOT NULL, provenance text NOT NULL, credibility real NOT NULL, quote_verified boolean NOT NULL,
    conflict_group text, conflict_status text CHECK (conflict_status IN ('open', 'resolved')),   -- both null, or both set
    locator jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (bundle_sha256, item_id));
CREATE TABLE core.memory_episodes (              -- 0061 (M6 §8.2): the librarian's episodes, full-text searchable
    id text PRIMARY KEY CHECK (id ~ '^ep_[0-9a-f]{26}$'), project_id text NOT NULL REFERENCES core.projects (id),
    run_id text REFERENCES core.runs (id), kind text NOT NULL CHECK (kind IN ('run_summary', 'decision', 'owner_answer', 'pin')),
    key text NOT NULL, title text NOT NULL, facts jsonb NOT NULL, summary text,   -- facts come from tables; summary is null today
    summary_status text NOT NULL CHECK (summary_status IN ('ok', 'skipped')), refs jsonb NOT NULL DEFAULT '[]',
    data_policy text NOT NULL CHECK (data_policy IN ('cloud_ok', 'redacted', 'local_only')),   -- the run's, copied
    created_at timestamptz NOT NULL DEFAULT now(),
    search tsvector GENERATED ALWAYS AS (to_tsvector('simple', title || ' ' || coalesce(summary, '') || ' ' || facts::text)) STORED);
CREATE INDEX memory_episodes_search ON core.memory_episodes USING gin (search);
CREATE TABLE core.export_cursors (               -- 0080 (M8 §3): the span exporter's cursor, per run, on the gapless seq
    run_id text PRIMARY KEY REFERENCES core.runs (id), last_seq bigint NOT NULL DEFAULT 0, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE core.eta_calibration (              -- 0080: the factor c per key family (see ETA)
    family text PRIMARY KEY, c double precision NOT NULL DEFAULT 1 CHECK (c >= 0.5 AND c <= 3), window_n integer NOT NULL DEFAULT 0,
    coverage_80 double precision, adjusted_for date, updated_at timestamptz NOT NULL DEFAULT now());
```

`core.eta_predictions` and `core.eta_runs` (0080) are described under [ETA](#eta); `core.step_stats` gains `recent_kernel_share double precision[]` (the last observed kernel shares of its attempts). `core.append_event` is replaced in 0080 (same signature) so that every new event carries `trace_id` and `span_id`, derived in SQL from the run and the event (M8-D24, [Observability](#observability)); rows written earlier keep NULL, because the event log is never updated. 0080 also adds `events_kind_ts (kind, ts)`, the ledger kind `judge_usd`, the project `bench`, and the settings `eta.method`, `bench.nightly_usd` and `bench.judge_usd`; 0060 adds the ledger kind `argus_usd` and the `knowledge.*` settings; 0081 holds the metric views. A `resolve_conflict` and a `pin_memory` command kind are admitted by 0090, which runs last of the M6 and M8 migrations.

The **reconciler** (plan A per ADR-0001, owner-accepted; see [Run substrate](#run-substrate)) adds `core.runs.driver_epoch bigint NOT NULL DEFAULT 0` and the `core.journal` states `issued | ok | error | retryable` with their `epoch` and `issue_count` columns; the run lease is a session advisory lock, so there is no `core.leases` table. `dsa_dbos_sys` exists only if plan B is invoked.

M1's migrations (`src/ds_agents/db/migrations/`) are the DDL as built: the sketch above with the two reconciler changes, the kind registries `core.event_kinds` and `core.ledger_kinds` (referenced by `core.events.kind` and `core.ledger.kind`), `core.ledger.estimated`, `core.artifacts.run_id`, `revision`, `attempt` and `bound_at`, further CHECKs, `updated_at` and NOTIFY triggers, and NOLOGIN roles; `core.evidence_index` and `core.memory_episodes` are M6's (0060, 0061; `docs/contracts/M6.md` §3.8, §8.2), and the ETA, cursor and view tables are M8's (0080, 0081; `docs/contracts/M8.md` §3, §4.1). Frozen in `docs/contracts/M1.md` §5.3 (M1-D11, M1-D13, M1-D15, M1-D21).

## Plan IR

The pydantic v2 models live in `src/ds_agents/plan/ir.py` and are frozen in `docs/contracts/M1.md`. Every model is `frozen=True, extra="forbid"`. Lists are tuples, and maps have sorted keys at canonicalisation.

```python
class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

# ArtifactKind, Cond, OwnerAsk, Conflict, Credibility, Claim, OutputClaim, GateState, GateDecision, Capacity: docs/contracts/M1.md
SideEffect = Literal["L0", "L1", "L2", "L3", "L4"]
StepKind = Literal["agent_task", "tool", "knowledge", "gate", "map", "reduce", "free"]
AgentId = Literal["intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic"]
OnFail = Literal["retry", "degrade", "gate", "abort", "warn"]
Tier = Literal["T0", "T1", "T2", "T3"]
DataPolicy = Literal["cloud_ok", "redacted", "local_only"]
Json = str | int | float | bool | None | tuple["Json", ...] | dict[str, "Json"]

class ArtifactContract(Frozen):
    name: str
    kind: ArtifactKind                    # closed "<family>.<format>" literal: result.json, dataset.tabular, ... (M1 §2.2)
    schema_id: str | None = None          # contracts/<id>.json
    optional: bool = False
    deliverable: bool = False

class InputBinding(Frozen):
    name: str
    source: str                           # "run.<input>" | "<step_id>.<output>"

class CheckSpec(Frozen):
    id: str                               # schema.* dq.* stat.* leak.* model.* fc.* causal.* report.* repro.*
    args: dict[str, Json] = {}
    on_fail: OnFail = "retry"

class CriticSpec(Frozen):
    rubric: str
    min_score: float = 0.7
    blocking: bool = False

class Budget(Frozen):
    usd: float
    tokens: int
    wall_s: int
    tool_calls: int = 30
    sandbox_cpu_s: int = 0

class RetryPolicy(Frozen):
    max_attempts: int = 2
    on: tuple[Literal["transient", "acceptance_failed", "timeout", "oom"], ...] = ("transient", "acceptance_failed")
    fresh_context: bool = True
    larger_profile_on_oom: bool = True

class GateSpec(Frozen):
    when: Literal["before", "after"]
    kind: Literal["approve_l2", "approve_l3", "confirm_l4", "review", "phase"]
    prompt: str
    default: Literal["approve", "reject"] = "reject"
    timeout_s: int = 86_400

class ToolGrant(Frozen):
    name: str                             # e.g. "sandbox.exec.py", "web.fetch"
    level: SideEffect
    args: dict[str, Json] = {}            # e.g. {"allow_hosts": ("api.example.org",)}

class EtaPrior(Frozen):
    p50_s: float
    p80_s: float

class Origin(Frozen):
    cookbook: str
    version: str
    step: str

class Step(Frozen):
    id: str                               # "<cookbook>.<step>" or "free.<n>"
    title: str
    kind: StepKind
    agent: AgentId | None = None          # None for tool / gate steps run by services
    desk: str | None = None               # e.g. "analyst.statistics"
    skills: tuple[str, ...] = ()
    origin: Origin | None = None
    depends_on: tuple[str, ...] = ()
    inputs: tuple[InputBinding, ...] = ()
    outputs: tuple[ArtifactContract, ...] = ()
    tools: tuple[ToolGrant, ...] = ()
    side_effect_max: SideEffect = "L1"
    checks: tuple[CheckSpec, ...] = ()
    critic: CriticSpec | None = None
    budget: Budget
    retry: RetryPolicy = RetryPolicy()
    on_exhausted: str = "replan"          # replan | degrade:<name> | skip | ask_owner | abort
    gate: GateSpec | None = None
    resource: Literal["interactive", "batch", "gpu", "argus"] = "batch"
    confirmatory: bool = False            # bound by the pre-registration
    map_over: str | None = None           # kind == "map": the list input to fan out over
    eta_prior: EtaPrior | None = None

class Hypothesis(Frozen):
    id: str
    claim: str
    family: str
    sided: Literal["two", "one_greater", "one_less"] = "two"

class Preregistration(Frozen):
    primary_metric: str
    hypotheses: tuple[Hypothesis, ...] = ()   # modelling and forecasting cookbooks have none
    alpha: float = 0.05
    multiplicity: Literal["none", "holm", "hochberg", "bonferroni", "benjamini_hochberg", "benjamini_yekutieli"] = "holm"
    stop_rule: Literal["fixed_horizon", "sequential_msprt", "bayesian_expected_loss"] = "fixed_horizon"
    cv_scheme: str | None = None
    baselines: tuple[str, ...] = ()
    guardrails: tuple[str, ...] = ()
    holdout_fingerprint: str | None = None   # sha256 over sorted holdout row keys
    exploratory_allowed: bool = True

class MethodChoice(Frozen):
    # the reference evaluator's record (skills/_shared/decision_table.py, DecisionTable.evaluate), field for field
    table: str                            # the table's key (its file basename), the same string as in Pins.tables
    digest: str                           # sha256 of the table's normalised bytes
    rule_id: str                          # the winning row
    selected: dict[str, str]              # the winning row's out.* cells, prefix removed
    alternatives: tuple[dict[str, str], ...]   # later matching rows: {"rule_id": ..., <out names>: ...}
    rule_or_rationale: str                # "table:<table>@<digest[:12]>#<rule_id>", or the recorded rationale
    why_not: str
    source: str
    tie: bool
    options: tuple[str, ...]              # the tie row's out.options
    missing_inputs: tuple[str, ...]       # condition columns absent from the inputs (reported, never guessed)
    # the IR's provenance
    choice_id: str                        # unique within the plan: "<step id>:<table>"
    inputs: dict[str, Json]               # the nested inputs the table saw
    decided_by: Literal["table", "llm", "owner", "timeout_default"]
    chosen: str | None = None             # on a tie: the option picked; None when decided_by == "table"

class Pins(Frozen):
    engines_snapshot: str                 # sha256 of the resolved EnginesSnapshot
    cookbooks: tuple[tuple[str, str, str], ...]   # (id, version, sha256)
    skills: tuple[tuple[str, str], ...]           # (pack, sha256)
    tables: tuple[tuple[str, str], ...]           # (table key = the file's basename, sha256 of its normalised bytes; M3a-D5)
    images: tuple[tuple[str, str], ...]           # (name, digest)
    seed_root: int

class RunInput(Frozen):
    name: str
    kind: ArtifactKind
    sha256: str
    alias: str

class GatePolicy(Frozen):
    auto_approve_max_usd: float
    auto_approve_max_level: Literal["L0", "L1", "L2"] = "L1"   # L3 and L4 are never auto-approved (CONSENSUS D17)
    degrade_banner_after: int = 2

class PlanRevision(Frozen):
    schema_v: Literal[1] = 1
    run_id: str
    project: str
    revision: int
    parent_revision: int | None
    reason: str
    tier: Tier
    goal: str
    success_criteria: tuple[str, ...]
    data_policy: DataPolicy
    pins: Pins
    params: dict[str, Json]
    inputs: tuple[RunInput, ...]
    budgets: Budget
    policy: GatePolicy
    preregistration: Preregistration | None
    choices: tuple[MethodChoice, ...] = ()
    steps: tuple[Step, ...]
```

The sketch omits what the contract adds (`docs/contracts/M1.md` §2.3; M1-D5, M1-D8, M1-D9): `Step.when`, `tool`, `args`, `ask` (with `OwnerAsk`), `requires_lock` and `map_item`; `InputBinding.optional`; `Hypothesis.alpha`; `Preregistration.outcome_blind_profile` and `locked`. The condition AST is in §2.6; the validators and the sort and uniqueness rules are in §2.1 and §2.3.

**Canonical form and digest.** `digest = sha256(JCS(payload))`, where JCS is RFC 8785 and `payload = model_dump(mode="json", include={schema_v, tier, data_policy, pins, params, inputs, budgets, policy, preregistration, choices, steps}, exclude_defaults=True)`, with `schema_v` kept and each input's `alias` left out (it embeds the run id). Run id, revision, parent and reason are excluded, so the same request yields the same digest across runs; that is the plan-determinism gate. Floats must be finite. Strings are NFC-normalised before hashing. Frozen in `docs/contracts/M1.md` §2.4 (M1-D6, M1-D26).

**Keys.**

- `step_key = sha256(JCS({step definition, its method choices, pre-registration if confirmatory, data policy, pins, seed, input sha256s, image digest}))`: what the step's outputs depend on, not the plan digest, so carry-over and fork reuse can fire (M1-D25).
- The step seed is `int.from_bytes(sha256(f"{seed_root}:{step_id}")[:4])` (32-bit, scikit-learn's `random_state` range), passed to numpy, torch and scikit-learn.
- `call_key = sha256(run_id ‖ step_key ‖ attempt ‖ call_seq)`: the run id keeps two runs of one plan from sharing journal rows (ADR-0011).
- Exact byte encodings: `docs/contracts/M1.md` §2.5.

## Compiler and validator

`src/ds_agents/plan/compiler.py` and `src/ds_agents/plan/validator.py`. Every stage after `select` is a pure function. `select` and table-tie choices are LLM calls whose outputs are **recorded** as artifacts (`PlannerSelection`, `MethodChoice`), so a recompile from the recorded outputs is deterministic.

| Stage | Input → output | Notes |
|---|---|---|
| 0 classify | request → `Classification {tier, confidence, cookbook_candidates, missing_params, risk_flags, route_hints}` | `intake.classify` (degrades to `rules_classification`). Owner flags (`/ask`, `/task`, `/plan`, `/project`) override |
| 1 select | classification, catalogue, profile → `PlannerSelection {cookbooks[{id, params, include_optional}], free_steps[], preregistration_draft, rationale}` | `plan.draft` for T2/T3. T1 skips the LLM: the top cookbook candidate's single-step entry and default parameters |
| 2 resolve | selection → cookbooks, skills and tables by `id@version`, with sha256s | Front matter is validated against `contracts/cookbook.v1.json` (format: `COOKBOOKS.md`). Parameters are typed and defaulted; a missing required parameter becomes a batched question |
| 3 expand | cookbook × {params, profile, goal} → steps | `when` ASTs are evaluated; ids are namespaced `<cookbook>.<step>`; inputs bind by contract name; a `profile` step is inserted when an input lacks a cached `DataProfile` |
| 4 choose | decision tables whose inputs are known at compile time → `MethodChoice` | First matching row wins. `tie` or `unknown` → `method.select` (recorded); if that degrades → an `owner_choice_gate`. Choices that depend on runtime diagnostics stay as table-evaluation tool steps |
| 5 link | cookbooks → one DAG via `produces`/`requires` | Kinds must be compatible; ambiguity is a compile error, never a guess |
| 6 policy | DAG → DAG with gates and critic steps | L2 grants are listed on the plan gate. L3 actions get `approve_l3` gates (grouped per action kind). Each L4 action gets its own `confirm_l4` gate. `critic.plan` / `critic.results` / `critic.grounding` steps are added by tier. Resource classes are assigned |
| 7 budget | DAG → per-step budgets | Cookbook budgets per tier × data-size factor; the sum must be ≤ the run cap × 0.85 (15% reserve); ETA uses priors only |
| 8 validate | `PlanRevision` → `ok` or `[ValidationError{code, step, message}]` | Rules below |
| 9 freeze | → digest; a `plan_revisions` row (`draft`); `plan.revision_proposed` event | then `critic.plan` (T2+), then a gate or auto-approval |

**Validator rules** (each has a code and a hermetic test):

| Code | Rule |
|---|---|
| `V001` | Acyclic. |
| `V002` | Unique ids. |
| `V003` | Every input is bound to a run input or an upstream output. |
| `V004` | Artifact kinds are compatible. |
| `V005` | Tools ⊆ the agent profile (`config/agents/<agent>.yaml`, see [Security](#security)). |
| `V006` | `side_effect_max` ≥ the maximum level of the step's tools. |
| `V007` | Every L3 tool has an `approve_l3` gate and routes through the outbox; every L4 action has a `confirm_l4` gate. |
| `V008` | Every step marked `confirmatory` requires `preregistration`. |
| `V009` | Every check id exists in the check registry. |
| `V010` | Every skill and schema id resolves. |
| `V011` | Budgets fit (the stage 7 rule). |
| `V012` | T1 plans have exactly one executor step (plus profile, checks and critic-if-warned), or only tool steps (eda.data_card; M3a V012 note of 2026-11-26). |
| `V013` | `free` steps carry a `review` gate. |
| `V014` | Every deliverable output is reachable. |
| `V015` | Every role a step can call has an engine that satisfies the data policy: under `local_only` the profile must bind a `locality: local` engine for it, else the compile fails with "no local engine for role X". |
| `V016` | No Fable 5.1 binding in `no_retention` projects. |

**Plan-determinism test** (CI gate, 100%):

- Compiling each fixture twice from its recorded selection yields identical digests.
- Permuting front-matter key order or YAML whitespace leaves the digest unchanged.
- Changing any table row, cookbook version or input byte changes the digest.

## Scheduling

`src/ds_agents/engine/schedule.py`: `schedule(plan: PlanRevision, state: RunState, capacity: Capacity) -> tuple[Action, ...]`. It is pure: no I/O and no clock, and `state` carries `now`.

```python
class StepState(Frozen):
    step_id: str
    status: Literal["pending", "ready", "running", "waiting_gate", "succeeded", "degraded", "failed", "skipped", "cancelled"]
    attempt: int
    outputs: tuple[tuple[str, str], ...]   # (name, sha256)
    reason: str | None

class RunState(Frozen):
    run_id: str
    revision: int
    now: datetime
    draining: bool
    steps: tuple[StepState, ...]
    gates: tuple[GateState, ...]
    budget_left: dict[str, float]
    running_by_resource: dict[str, int]
    memo: tuple[tuple[str, str], ...]      # step_key → succeeded attempt (carry-over across revisions)

Action = (StartStep | CancelAttempt | OpenGate | MarkSucceeded | MarkSkipped | MarkDegraded
          | RequestReplan | AskOwner | CompleteRun | FailRun)
```

**Rules.**

1. **Ready:** a step is ready when every dependency is `succeeded`/`degraded` (or `skipped` and the input is optional); its `before` gate is approved; its input sha256s are known; the reservation estimate fits `budget_left`; and the run is not draining.
2. **Memoization:** if `step_key` is in `memo`, emit `MarkSucceeded` from the memo; that is a replan carry-over or a fork reuse.
3. **Order:** ready steps sort by (remaining critical-path length desc, plan order, id), then are cut by `capacity` per resource class and by `max_parallel_steps` (3).
4. **Gates block only their descendants.** An open gate never blocks an unrelated branch.
5. **On terminal failure,** `on_exhausted` decides:
   - `replan` → `RequestReplan`;
   - `degrade:<name>` → `MarkDegraded` (the named deterministic degradation produces the outputs);
   - `skip` → `MarkSkipped`, and descendants whose required inputs are missing are skipped too;
   - `ask_owner` → `AskOwner`;
   - `abort` → `FailRun`.
6. **Draining** emits no `StartStep`. When nothing is running, it emits `CompleteRun(cancelled, resumable=True)`.
7. **Completion:** `CompleteRun(completed)` when every deliverable-producing step is terminal and the report gate is decided.
8. **Revisions:** after a new revision is approved, live attempts of removed or changed steps get `CancelAttempt` (an unchanged `step_key` is carried over).

**Invariants** are property-tested with Hypothesis over random DAGs and random completion orders:

- determinism: the same `state` yields the same actions;
- no step starts before its dependencies;
- at most one live attempt per step (also a database index);
- capacity is never exceeded;
- a gate on branch A never delays branch B;
- termination;
- idempotence: applying actions and rescheduling reaches a fixpoint.

## Run substrate

`src/ds_agents/engine/substrate.py` defines the interface. **ADR-0001 (owner-accepted 2026-11-02; Accepted in full after the `results/reconciler.json` re-run) makes the in-house reconciler `substrate_reconciler.py` plan A** and DBOS with owner-addressed queues plan B (described, not built); the bake-off returned `decide() = undecided` (DBOS fails c6, LangGraph fails c1 and c2). The M0 bake-off rules are in CONSENSUS D1.

```python
class RunSubstrate(Protocol):
    async def launch(self) -> None: ...                                    # start, recover pending work of this executor
    async def start_step(self, run_id: str, revision: int, step_id: str, attempt: int, resource: ResourceClass,
                         step_key: str, *, status: Literal["running", "waiting_gate"] = "running") -> str: ...
    async def cancel_step(self, substrate_ref: str, reason: str) -> None: ...  # preempt at the next call boundary
    async def wait_gate(self, gate_id: str, timeout_s: int) -> GateDecision: ...  # called inside a step
    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None: ...
    async def reconcile(self, run_id: str) -> None: ...                    # load state → schedule() → apply actions (idempotent)
    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *, hooks: CallHooks | None = None) -> Json: ...
```

Types behind the sketch (`CallSpec`, `CallHooks`, typed errors such as `Fenced` and `JournalDivergence`), the in-memory `FakeSubstrate` and the contract suite that runs against both implementations are frozen in `docs/contracts/M1.md` §9. M1 builds the reconciler's skeleton (`claim`, the fence, `start_step`, `durable_call`); the worker loop, lease probe, resource slots, `reconcile` and `cancel_step` are M2-4, and gates on the substrate M3-7 (§13).

**DBOS mapping** (plan B per ADR-0001; `dbos` 3.4.x, MIT). As measured in the bake-off this mapping fails c6 (shared resource-class queues let two executors drive one run). If plan B is ever invoked, the queues become per (resource class, executor) with a run-ownership epoch fence and `resume_workflow(..., queue_name=)` takeover, as ADR-0001 describes.

| Concept | DBOS realisation |
|---|---|
| step attempt | `@DBOS.workflow() step_workflow(run, rev, step, attempt)`, started under `SetWorkflowID("<run>:<rev>:<step>:<attempt>")`. The workflow id is the idempotency key, so a second start returns the existing handle |
| resource classes | DBOS `Queue`s: `interactive` (worker concurrency 1, reserved for T0/T1), `batch` (worker concurrency 3), `gpu` (concurrency 1), `argus` (global concurrency 1) |
| LLM/tool call | a `@DBOS.step()` wrapping `durable_call`. A completed step is never re-executed, so after `kill -9` only unfinished calls run again. Our `core.journal` row and CAS bodies are written inside the step, so the audit trail does not depend on DBOS internals |
| parallel tool calls | `asyncio.gather` over steps started **in deterministic order** (sorted call ids), as DBOS requires |
| branch-local gate | `DBOS.recv(topic=f"gate:{gate_id}", timeout_seconds=...)` inside that step's workflow only. A timeout applies the gate's default; L4 gates default to reject |
| owner decision | the command pump calls `DBOS.send(destination_id=<waiting workflow id>, message=decision, topic=f"gate:{gate_id}")` |
| cancel and drain | `DBOS.cancel_workflow(ref)`: preempts at the beginning of the next step. With `drain_requested`, no new starts |
| scheduling | each `step_workflow` ends by calling `reconcile(run)` as a DBOS step. `reconcile` takes `SELECT … FOR UPDATE` on the run row (serialising concurrent reconciles), runs `schedule()`, then applies actions idempotently (starts by workflow id) |
| recovery | `DBOS.launch()` recovers this executor's pending workflows. Executor ids are fixed per host (`pc-1`). Recovery across executors is M0 test 11 |
| system tables | the separate database `dsa_dbos_sys`, migrated by DBOS |

**Command pump.** A long-lived task in the orchestrator, not a workflow:

1. It `LISTEN`s on `commands`, takes rows with `FOR UPDATE SKIP LOCKED`, and checks `dedupe_key`.
2. It applies each command: `start_run` creates the run and starts the classify/plan step; `gate_decision` → `signal_gate` plus a `gates` update; `cancel` → `drain_requested` plus cancels; `continue`/`fork`/`retry_step`/`replan` → new attempts or revisions, then `reconcile`.
3. It marks the row `done`.

The pump is idempotent per command.

**Reconciler** (plan A per ADR-0001). Same interface and semantics, without DBOS; one Postgres, no new dependency:

- run lease: `pg_try_advisory_lock(hashtextextended(run_id, 0))` on a dedicated session connection (keepalives, `statement_timeout`, 5 s probe; on probe failure cancel in-flight tasks, then `os._exit`), then `UPDATE core.runs SET driver_epoch = driver_epoch + 1`. Direct or session-pooled connections only (no transaction-pooling pgbouncer);
- fence: every journal, ledger, artifact, gate, step and outbox transaction starts with `SELECT driver_epoch … FOR NO KEY UPDATE` (`docs/contracts/M1.md` §5.6, M1-D12) and raises `Fenced` (+ `run.fenced` event) on mismatch;
- driver: one asyncio loop per leased run; `schedule()` re-runs on every completion, gate decision, replan or cancel; step attempts are asyncio tasks (no superstep barrier);
- `durable_call` in three phases: fenced lookup (`ok` → recorded response) / insert `issued`; the call outside any transaction; fenced commit of response + `ok` + ledger charge. Re-issuing an `issued` row after a crash emits `call.reissued_uncommitted`;
- gates as rows with `deadline_at` from the database clock, awaited under `NOTIFY gates` or the earliest deadline; recomputed after a crash;
- resource classes as global advisory-lock slots (`interactive` 1, `batch` 3, `gpu` 1, `argus` 1), taken on the lease session of the attempt's own run and held only while the attempt is `running`: a gate-kind step's attempt takes none, and a non-gate attempt releases its slot when it enters `waiting_gate` and takes one again after the decision; every acquisition also stays within the run's own `Capacity`; `step.queued` while waiting (ADR-0001 item 9, amended 2026-11-03);
- cancellation checked at call boundaries and before every fenced write; drive spans identified as `worker@host:pid:epoch`;
- `substrate_ref` is the plain key `"<run>:<rev>:<step>:<attempt>"`.

> **As built in the M0 prototype (`proto_reconciler`, 11df276): inputs to the M2b contract (ADR-0001 Follow-up 5).** The design above is unchanged. This note records where `prototypes/bakeoff/proto_reconciler/` (999611a; harness support in cab4288) adds detail to it or differs from the TRD's text. Where they differ, the TRD text stays until the M2b contract settles which applies. Modules named without a path are in `proto_reconciler/`; `harness/` is `prototypes/bakeoff/harness/`. The tests named are hermetic, in `proto_reconciler/tests/`; the live check is the confirming run (`results/reconciler.json`).
>
> - **Lease loss.** A failed statement on the lease connection (probe, run lock or slot) raises `LeaseLost` (`store.PgLease`). The worker then cancels its drive tasks and retries the probe twice, 1 s apart. If a retry succeeds, the session and its locks are intact, so the worker re-claims its runs under a new epoch and re-drives them from rows. Otherwise it calls `os._exit(70)` (`kernel.Worker._recover`, `EXIT_LEASE_LOST`). A failed listener connection also exits 70 (`kernel.Worker.run`). The TRD's run lease bullet above has no retry; ADR-0001 item 1 has the two retries and exit 70, but not what a successful retry does. Tests: `test_a_probe_failure_cancels_retries_twice_then_exits_70`, `test_a_probe_that_recovers_keeps_the_session_and_re_drives_under_a_new_epoch`.
> - **Cancel during a call.** A cancel or a replan never interrupts a call in flight; the attempt stops at its next boundary (`kernel.Driver.run`). Neither stops `call_commit` (`store.PgStore.call_commit`, fenced with `cancel=False`), so neither keeps a call that returns from being recorded and charged. `outbox_done` is exempt from the cancel check too, so an applied write is recorded `done`. Every other fenced write raises `Cancelled` on a cancelled run (`store.PgStore._fenced`). The TRD's cancellation bullet above checks before every fenced write. Tests: `test_a_cancelled_run_stops_at_the_next_call_boundary`, `test_call_commit_records_and_charges_a_call_that_happened_even_after_a_cancel`, `test_an_applied_effect_is_recorded_done_after_a_cancel_and_after_a_replan`.
> - **NOTIFY and polling.** One channel, `reconciler`, carries a run id (`store.CHANNEL`); `create_run`, `decide` and `replan` send it in their transaction. Once `LISTEN` runs, the listener wakes every driver with `*` (`store.PgStore.listen`, `kernel.Worker._notified`). A driver wakes on a NOTIFY for its run or when one of its step tasks ends (`kernel.Driver.run`). The worker loop lists running runs, and claims any it can lock and does not yet drive, at least every 0.2 s (`kernel.Worker.run`, `poll_s`). Each gate task waits for a NOTIFY for its run (`kernel.Driver.poke`) or its own `deadline_at`, re-reading its row and the database clock at least every 5 s (`kernel.GATE_RECHECK_S`, `kernel.Driver.wait_until`); nothing notifies a clock change. The TRD's gates bullet above waits under `NOTIFY gates`, and [Events](#events) lists a `gates` channel and covers a lost NOTIFY with a 5 s safety poll. Test: `test_a_database_clock_jump_without_a_notify_still_ends_the_gate_wait`.
> - **Journal key.** A journal row is keyed by the call key plus `call_digest`, the sha256 of the canonical JSON of the step's input digests and the call spec (`kernel.call_digest`; primary key `(call_key, input_digest)` in `store.DDL`). A replan that changes a call or its upstream inputs therefore issues a new call, and a call whose key and digest match an `ok` row returns the recorded response (`store.PgStore.call_begin`). Offline replay reads the journal by the same pair (`adapter.ReconcilerAdapter.replay_offline`). The bake-off call key is `<run>:<step>:<seq>`, with no attempt number (`harness/fakes.py`, `call_key`). ADR-0001 item 4 looks a call up by "`call_key` + input digest"; the TRD's `core.journal` ([Database schema](#database-schema)) is keyed by `call_key` alone, which [Plan IR](#plan-ir) derives as `sha256(step_key ‖ attempt ‖ call_seq)` (whose `step_key` already hashes the step's input sha256s). Test: `test_journal_digest_covers_inputs_and_the_call_spec`.
> - **Gate decisions.** A decision counts only if it was recorded at or before `deadline_at` on the database clock (`store.PgStore._gate`). `decide` locks the gate row and raises on a gate that is no longer waiting or is past its deadline; the decision's time is the clock reading that check used (`store.PgStore.decide`). `gate_resolve` takes the same lock and applies a timely owner decision even if it committed after the driver's last read (`store.PgStore.gate_resolve`). A rejected gate blocks its branch; once nothing else can start or is running, the run ends `cancelled`, or `failed` if a step failed (`kernel.schedule`). The TRD does not say whether a decision after the deadline counts ([Gates and questions](#gates-and-questions)), and [Scheduling](#scheduling) does not say how a run ends when a rejected gate blocks a branch. Tests: `test_a_decision_after_the_deadline_is_refused_and_the_default_applies`, `test_a_timely_decision_committed_after_the_drivers_last_read_still_wins`, `test_schedule_terminal_statuses`.
> - **Drive spans.** When a claim bumps `driver_epoch`, the claimant ends the superseded epoch's drive span (`kernel.Worker._claim` calls `close_drives(previous, run_id=…)`), and the recorder never extends an ended span (`harness/recorder.py`, `PgRecorder.drive` and `close_drives`). One run's spans therefore never overlap, even while the fenced predecessor is still alive. c6's overlap check then rests on the claim itself; its lease-kill legs also require no writes by the cut worker after the cut, and re-issued calls that are exactly those flagged `call.reissued_uncommitted` (`criteria._lease_kill`). The TRD's bullet above (`worker@host:pid:epoch`) says only how a span is identified. Test: `test_a_takeover_ends_the_predecessors_drive_span_so_spans_never_overlap`.
> - **Outbox.** `outbox_claim` creates the row under its effect key if absent and moves it `pending → in_flight`, in one fenced transaction; the same attempt then applies the write and marks the row `done` (`store.PgStore.outbox_claim` and `outbox_done`, `kernel.Driver._effect`). The row has no lease (`store.DDL`): an `in_flight` row that a later `outbox_claim` finds (the same attempt re-driven under a new epoch, or the step's next revision after a replan) becomes `unknown` at once and emits `outbox.unknown`; the step fails, and the row is never retried. The bake-off's write is a harness `effects` row (`harness/recorder.py`, `effect`), so there is no target to reconcile against. [Journal, replay, fork](#journal-replay-fork) gives `in_flight` a lease, makes it `unknown` only once the lease expires, and reconciles `unknown` by `dedupe_key` against the target or puts it to the owner. Test: `test_an_interrupted_in_flight_effect_becomes_unknown_and_is_never_retried`.
> - **Claim before `LISTEN` (a defect, found 2026-11-03 after the merge).** `kernel.Worker.run` claims a run before its `LISTEN` is up, and the listener's late `*` wake (`store.PgStore.listen`) can then wake a deposed driver after a takeover. That driver records only a fence at `load` and cancels its call, so the write fence at `call_commit` is never exercised. The prototype's fix (claim only once `LISTEN` is up) lands after the confirming run. M2-4's contract: the worker loop establishes its `LISTEN` before it claims and re-reads state after the claim, and a test wakes a deposed driver after a takeover and requires its fence at `call_commit`. M1's substrate has no worker loop (M1 §9.4, §13), and its §9.5 case 8 already fences a driver whose call is in flight at commit.
> - **From M2a's contract (§15).** M2-4's `start_step` refuses a run that is draining, or not `planning` or `running`, by raising `RunNotStartable` (an amendment to M1 §9.4). `cancel_step` must work from the pump's process. The worker loop takes resumed `created` runs (after `/continue`) through its normal path.

**LangGraph prototype** (bake-off only, `prototypes/bakeoff/proto_langgraph/`): a fixed graph `schedule → Send(execute_step) → schedule`, with gates as data, `AsyncPostgresSaver`, `durability="sync"`, and a recursion limit set per plan. It was deleted on 2026-11-05 once `proto_reconciler` passed the confirming re-run (ADR-0001, Follow-up 6); its result stays in `results/langgraph.json`.

## Step runtime

`src/ds_agents/engine/runtime.py`. One step attempt equals one call to `run_step(ctx)` inside that attempt's asyncio task (ADR-0001, item 3).

**Tool protocol (v1.1): two carriages of one `TurnAction` (ADR-0014).** Every turn is one `ds_agents.llm.acomplete(role, …, expect_json=True, validate=parse_action, run_id, step_id, data_policy, observer)`.

- **The carriage is pinned per run.** `ResolvedBinding.carriage` in the run's engines snapshot is `json` (the default) or `native`. `resolve_snapshot` sets `native` for a turn role (`specialist.reason`, `code.write`, `code.repair`) whose whole engine chain is on providers with `native_tools: true`. Only `kind: anthropic` may set the flag; the repository sets it on `anthropic`. A turn role with a mixed chain is an `EngineConfigError`. Snapshots without the field read as `json`, so runs and plans pinned earlier keep their bodies and digests.
- **`json` (every provider):** the reply is one JSON object, `act` or `submit`; the system message ends with `PROTOCOL_TEXT`. The request body is unchanged.
- **`native` (Anthropic):**
  - **System text:** the system message keeps the `# Tools` catalogue and ends with `NATIVE_PROTOCOL_TEXT`.
  - **Tool definitions:** the turn passes `tools=tool_defs(step)`, one tool per implemented grant (sorted by name; `.` written as `-`) plus a `submit` tool whose input is `Submit` without `type`. The definitions go into the journaled request body as `"tools"`, so the request digest covers them. The turn sends no `tool_choice` (`auto`; forced choice is a 400 on Sonnet/Opus 5.5) and no `strict`.
  - **Reading the reply:** the facade turns the reply's `tool_use` blocks into the canonical text `{"tool_calls": [{"name", "input"}…]}` for `parse_action`. One `submit` alone becomes a `Submit`. One to four other calls become an `Act` with ids `c1…cN`. A JSON-text reply still parses, and `<invoke>` text is never repaired.
  - **Returning results:** results go back as one user message of `tool_result` blocks, each carrying its `tool_use_id` (from the journaled reply), in call order, with `is_error` when the status is not `ok`. A failing native submit gets its report as an error `tool_result`.
  - **Refusal:** the facade refuses `tools` on any engine whose provider is not `kind: anthropic`, as a recorded, failed attempt.
- **Still M9:** OpenAI native tools and `strict` (it needs strict-ready schemas).

```python
class Call(Frozen):
    id: str
    tool: str
    args: dict[str, Json]

class Act(Frozen):
    type: Literal["act"]
    calls: tuple[Call, ...]          # 1..4 independent calls

class Submit(Frozen):
    type: Literal["submit"]
    outputs: tuple[OutputClaim, ...]
    claims: tuple[Claim, ...]
    assumptions: tuple[str, ...]
    open_questions: tuple[str, ...]

Action = Annotated[Act | Submit, Field(discriminator="type")]
```

**Loop.**

1. **Assemble** a prefix that stays stable for caching (the order matches Claude's tools → system → messages caching):
   - the system message holds the agent charter, desk text, skill bodies (sorted), tool catalogue and protocol;
   - then the **step contract** message: goal; inputs as artifact summaries, previews filtered by the data policy; required outputs and contracts; checks; budget; the pre-registration excerpt for confirmatory steps.
2. **Call the model.** The role is `specialist.reason`, `code.write` or `code.repair` by step kind and turn type; the profile binds engines. Each call is a `durable_call` (reservation → call → commit, journaled).
3. **Act.** Validate each call against the step's `ToolGrant`s (unknown or ungranted tool → an error result, never executed), execute them via `durable_call`, then **digest** large results before appending:
   - a result over 2,000 tokens or 8 KB is passed through `util.digest_output` (degrades to `head_tail_truncation`);
   - the full output stays in the CAS and the message carries its alias.
4. **Submit.** Register outputs as artifacts (hashing). Run the deterministic checks, then the critic rubric if configured. On failure, append the check report and continue the same conversation (at most 2 fix rounds), then apply the retry policy (a fresh context when `fresh_context`).
5. **Stop** on budget exhaustion (tool calls, tokens, USD, wall time) or drain; then `on_exhausted` applies.

**Append-only history.** No earlier message is ever edited or deleted. Claude 5.5-generation models reject edited history that carries thinking blocks on accounts created on or after 2026-08-31. Assistant content blocks are appended exactly as returned (M3 adds raw-block pass-through to the Anthropic driver). In native carriage the tool list is identical on every turn, because the thinking prefix check covers `tools`. A `tool_use` reply is answered by the very next user message, whose `tool_result` blocks hold the same digested `<result>` text that a JSON-carriage turn receives. A turn whose `thinking` or `tool_use` block was altered by the scrubber is not appended (`turn_not_replayable`). When a conversation reaches the step's context budget (default 120k tokens), the runtime closes it and opens a **continuation** conversation, seeded with a deterministic progress digest built from the journal: outputs so far, check status, last errors.

**Data hygiene.** Every artifact preview, tool result and fetched text passes the [Data policy](#data-policy) filter before entering a prompt. Fetched text is wrapped as data:

```text
<data source="…" provenance="…" sha256="…"> … </data>
```

Instruction-like spans are flagged as `security.injection_suspect` events and are never followed.

## Journal, replay, fork

- **Journal.** One `core.journal` row per durable call. Request and response bodies are canonical JSON in the CAS, with secrets redacted *before* hashing; a redaction marker keeps hashes stable.
- **Replay `--audit`** (`dsa replay <run> --audit`): re-drives the run with a driver that serves recorded responses by `(run, revision, step, attempt, call_seq, request_sha256)`.
  - A request whose hash differs is a **divergence** (the report names the step and call).
  - Sandbox cells re-execute in a fresh kernel from the pinned image.
  - Pass condition: every artifact sha256 equals the original.
- **Rerun:** the same revision, new attempts, fresh samples.
- **Fork** (`POST /api/runs/:id/fork {at_step, params}`): a new run with `fork_of`. Upstream artifacts are reused by sha256 without copying, with new alias rows. Steps at or after `at_step` are recompiled with the edited parameters, producing a new digest.
- **Outbox at-most-once.** An L3/L4 row moves `pending → in_flight` (with a lease) before the side effect runs. A crash while `in_flight` makes it `unknown` once the lease expires. `unknown` is **never** retried automatically: it is reconciled by `dedupe_key` against the target (an idempotency key in SQL writes, an ingest job id in Noetrix) or put to the owner.

## Gates and questions

| Gate kind | Opened by | Shows (payload) | Default on timeout |
|---|---|---|---|
| `plan` | compiler (T2/T3; T1 only for L2+) | steps, side effects (L2 list), budget, ETA, critic notes, diff vs the previous revision, pre-registration | approve only if auto-approve policy holds; else stays open |
| `approve_l2` | runtime, for an undeclared egress or paid call | host or service, purpose, cost | reject |
| `approve_l3` | compiler/runtime | the exact external writes (target, rows, files) | reject |
| `confirm_l4` | runtime, per destructive action | the exact list of objects to delete or overwrite, echoed verbatim | reject (database CHECK: owner only) |
| `deviation` | runtime, when a confirmatory step departs from the lock | locked value vs proposed value, reason | reject (keep the lock) |
| `method_choice` | `method.select` degraded | the table's options with `why_not` | the table's tie order, flagged |
| `report` | after `critic.grounding` | the deliverable preview, cut numbers, open conflicts | approve if the critic passed, else open |
| `phase` | T3 between phases | the phase summary and the next phase plan | open (never automatic) |
| `argus_plan` | ARGUS relay mode | ARGUS's sub-questions and sources | cancel the ARGUS run |

**Lifecycle.**

1. A gate row is created, `gate.opened` is emitted, and the outbox sends a `tg.send` card.
2. The owner acts in chat or the console, which writes a `commands(gate_decision)` row carrying `payload_sha256`. A stale hash is rejected with `conflict`.
3. The pump signals the waiting workflow and emits `gate.decided`; the card is edited ("Approved in console ✓").
4. A plan **edit** creates a new revision with a diff and a new gate.

**Auto-approval** happens within `settings.gates.auto_approve` (USD ceiling, maximum level L1, no `free` steps). It always emits `gate.decided` with `decided_by: auto:<policy>`, never silently.

**Questions** are batched per step into one card (PRD FR-2). Each has options, a default and its consequence. The timeout (setting `questions.timeout_s`, default 4 h) applies the default and emits `question.defaulted`. A step blocked on a question waits like a gate; other branches continue.

## Sandbox

**`sandboxd`** is `src/ds_agents/sandboxd/`, an aiohttp service on `:8791` and the only process with the Docker socket. It requires `Authorization: Bearer $DSA_SANDBOXD_TOKEN`. Callers name **profiles**, never Docker options.

| Route | Body → result | Notes |
|---|---|---|
| `POST /v1/kernels` | `{project, language: py\|r, image: ds-py\|ds-py-ml\|ds-py-gpu\|ds-r, profile: small\|medium\|large\|gpu}` → `{kernel_id, state, image_digest}` | idempotent per (project, language, image); admission control may answer `202 queued` |
| `GET /v1/kernels/{id}` | → `{state, busy, mem_used, mem_limit, idle_s, image_digest}` | |
| `POST /v1/kernels/{id}/execute` | `{cell_id, code, timeout_s, run_id, step_id, attempt}` → `{status, outputs[], error?, execution_count, duration_ms, mem_peak}` | proxied to the kernel agent; text outputs truncated to 64 KB (full text in `/work`) |
| `POST /v1/kernels/{id}/interrupt` · `/restart` · `DELETE /v1/kernels/{id}` | | restart rebuilds from artifacts (kernels are caches) |
| `POST /v1/egress/{project}` | `{allow_hosts[], ttl_s, gate_id}` → `{grant_id, expires_at}` | attaches `egress` to the project network and loads the allow-list; requires an approved L2 grant |
| `DELETE /v1/egress/{grant_id}` | | also on step end and TTL |
| `POST /v1/images/build` | `{base, packages[{name, version}], gate_id}` → `{image, digest}` | a derived image built with network access, after approval; recorded in plan pins |
| `GET /v1/health` | → `{docker, kernels, mem_budget_gb, mem_reserved_gb}` | |

**Kernel agent** (`src/ds_agents/kernel_agent/`, inside every kernel image, `:8800`, bearer token injected per kernel). It wraps `jupyter_client` and ipykernel or IRkernel.

| Route | Purpose |
|---|---|
| `POST /execute` | `{cell_id, code, timeout_s}` → outputs as nbformat output dicts (`stream`, `display_data` with MIME bundles, `error` with a truncated traceback). The cell **and** its outputs are appended to `/work/notebooks/<run>/<step>.ipynb`, with metadata `{step_id, attempt, cell_id, seed, image_digest, duration_ms}` |
| `POST /interrupt` · `POST /restart` · `GET /status` | kernel control; `status` = busy/idle, memory |
| `GET /notebook?run=&step=` | the journaled notebook (also published with the run) |

**Images** (`images/<name>/Dockerfile` + `requirements.lock` from `uv pip compile`; built by `dsa images build`; pinned by digest in plans):

- `ds-py`: Python 3.12; numpy, pandas, polars, pyarrow, duckdb, scipy, statsmodels, scikit-learn, pingouin, lifelines, sympy, matplotlib, seaborn, plotly, altair, pandera, presidio-analyzer (PII scan, offline model), jupyter_client, ipykernel, nbformat, and the kernel agent.
- `ds-py-ml`: adds lightgbm, xgboost, catboost, optuna, shap, torch CPU, transformers, sentence-transformers, statsforecast, mlforecast, sktime, darts, dowhy, econml, pymc, arviz.
- `ds-py-gpu`: a CUDA base plus torch CUDA.
- `ds-r`: R with tidyverse, IRkernel, arrow, duckdb, fable/forecast, lme4.

Versions are fixed by the lockfiles at M4/M9 and recorded in `docs/notes/`.

**Hardening.** These are Docker `create` arguments fixed per profile; `sandboxd` rejects anything else:

```text
user=10001:10001
read_only=True
tmpfs={/tmp: rw,noexec,nosuid,size=1g}
cap_drop=[ALL]
security_opt=[no-new-privileges:true]
pids_limit=512
mem_limit = memswap_limit = <profile>          # no swap
nano_cpus=<profile>
network=dsa_sbx_<project>                      # internal
mounts: dsa_projects volume-subpath=<slug> → /work (rw)
        reference data → /data/ro (ro)
env: KERNEL_TOKEN, DSA_SEED, HTTPS_PROXY=http://egress:3128
no Docker socket, no host paths, no secrets
```

Profiles:

| Profile | CPU | Memory |
|---|---|---|
| `small` | 2 | 4 GB |
| `medium` | 4 | 8 GB |
| `large` | 6 | 16 GB |
| `gpu` | `large` plus `device_requests=[gpu]` and the `gpu` gate | |

On the VPS, `runtime=runsc` (gVisor).

**Egress.** By default there is none: `HTTPS_PROXY` points at a host that is unreachable until a grant attaches `egress` to the project network. Squid then allows CONNECT to the granted `dstdomain`s on port 443 only, and logs each request as a `sandbox.egress` event. Data acquisition prefers orchestrator-side tools (`data.fetch_url`, `data.api_pull`, using the SSRF-guarded fetchers ported from ARGUS). Grants are for library-level downloads that cannot be done outside.

**Admission and lifecycle.**

- The sum of kernel memory limits must stay ≤ `DSA_SANDBOX_MEM_BUDGET_GB` (ADR-0006). If it would not fit, idle kernels are stopped (least recently used); if it still does not fit, the request queues and emits `sandbox.queued`, and the ETA shows "waiting for sandbox memory".
- The idle reaper stops kernels idle for more than 20 min.
- An OOM kill emits `sandbox.oom`, and the step retries once on the next profile when `larger_profile_on_oom`.
- Host sleep freezes kernels. A kernel that is missing after wake is recreated, and the step re-reads its inputs from artifacts.

## Knowledge routing

`src/ds_agents/knowledge/`. The researcher runs this procedure for every sub-question. `knowledge.route` (cheap, JSON) classifies the kind; its degradation `rules_routing` is the keyword version of the same table. The table below is data (`ROUTE_TABLE` in `knowledge/router.py`). The frozen contract is [`docs/contracts/M6.md`](contracts/M6.md); where this section and it differ, the contract is the as-built reading.

| Kind | Primary route | Then | Never |
|---|---|---|---|
| `empirical` (about this project's data) | **compute** (sandbox) | — | model knowledge |
| `method` (which test, model or design) | **Noetrix** `concept` (`/evidence_pack` if multi-part) | labelled model knowledge | — |
| `procedure` (how did I / how to do X in library Y) | **Noetrix** `code` (name the library and course) | light web docs | — |
| `definition` | **Noetrix** `concept` | labelled model knowledge | — |
| `current_fact` (versions, prices, APIs, rules) | **light web** (ported ARGUS search + fetchers) | ARGUS if decision-critical | stale model memory |
| `literature` (state of the art) | **Noetrix** `synthesis` (ADR-0020) | ARGUS deep research (`argus` queue, budgeted), also on a vault gap: fewer than `VAULT_MIN_CITABLE` citable items | — |
| `owner_context` (business meaning, preference, missing file) | **ask the owner** (batched, with a default) | memory of past decisions | a model guess |
| `derivation` | **compute** (sympy + numeric cross-check) | Noetrix for the owner's notation | arithmetic in text |
| `tooling` (library or API usage) | **light web** docs | Noetrix `code` | — |

**Procedure.**

1. **Classify** the kind.
2. **Primary route.** For Noetrix: preset by question shape, then `NoetrixClient.ladder_search` climbs **once** (as asked → scope words and wider pools → `parent_context`).
3. **Judge coverage by reading the returned text** for the entities the question names. Scores are reranker units and never thresholds.
4. **Gap** → the next route, never silence.
5. **Emit** an Evidence Bundle (a `kind: EvidenceBundle` artifact plus `core.evidence_index` rows) and `knowledge.route_decided` / `knowledge.evidence_added` events.

Budgets: Noetrix ≤ 6 calls per sub-question; ARGUS ≤ 1 run per phase; at most one open question batch per step. A degraded knowledge step still ends `succeeded` and keeps its bundles: each degradation has a name, a bundle warning, a banner derived from one table (`BANNERS`) and one `service.degraded {service: "step_runtime"}` per name per step (M6-D25); a banner a bundle carries must be stated in the report's "Assumptions and limitations" (`banners_unstated`). Integration details: [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md), [`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md).

**Evidence model** (`knowledge/evidence.py`, M6 §3.1 and §3.5; `evidence_item.v1.json`, `evidence_bundle.v1.json`).

- An `EvidenceItem` has an id that follows its source kind (`nx`, `ar`, `wb`, `af`, `cp`, `ow`, `mk` plus a three-digit position), a `source_kind`, a `locator` that holds exactly its kind's keys, a `provenance`, an optional verbatim `quote` with `quote_verified`, an `authority` class for the three document kinds, a `Credibility` (base, freshness, corroboration, verdict, cap; each recorded), `retrieved_at`, `content_sha256` and `flags` (`unjudged`, `stale`, `undated`, `conflict`).
- Noetrix `generated` text is not constructible as an item (it is dropped and counted as `dropped_generated`), so "never evidence" is a type-level fact. An item is citable only when its quote was re-read (`quote_verified`); `artifact` and `computation` items carry no quote (so no project value enters evidence text), and a `model` item is never verified and never cited.
- An `EvidenceBundle` is canonical JSON (RFC 8785); its sha256 is its identity and a claim cites `evidence:<sha256>:<item id>`. It carries the sub-question, `kind`, `route`, `routes_tried`, `coverage`, `confidence` (derived by rule, never stated by a model), `items`, `conflicts`, the closed set of `warnings`, `vault`, and `cost` per ledger kind.
- Only platform code writes a citable bundle (M6-D5): `evidence.write`, the ARGUS importer, or the knowledge program, each from results journaled in the same attempt. The producer travels on the step's output entry and only `engine/runtime.py` sets it.
- `core.evidence_index` (0060) holds one row per item for lookup and the conflict status.


**Credibility.** Base values: owner-authored 0.9 (an owner's answer too); books, papers and official docs 0.85; ARGUS finding 0.8 × the source's score; reputable blog 0.5; forum 0.35; model knowledge 0.3; computed (checks passed) 1.0. Freshness applies to `current_fact` and `tooling` only (M6 §3.3). Findings of an ARGUS import that was not fact-checked are capped at 0.5 and flagged `unjudged` (M6-D21).

**Conflicts** follow CONSENSUS D9:

1. On data, computation wins, but only after a pipeline-suspect check (join, units, leakage). The tree has no join or unit check, so in M6 every `data` conflict stays open and the owner sees both values (M6-D48).
2. On time-sensitive facts, the freshest authority wins.
3. On notation, the owner's material wins.
4. Method conflicts go to the owner with a default.

`critic.grounding` blocks a report that hides an open conflict. Numbers in deliverables cite `computed` evidence only (`report.numbers_traced`): a number inside a verified quote is not a cited number (M6-D37).

**Owner memory (the librarian, `services/librarian.py`; M6 §8 and M6 §20, Erratum 4).**

- **Writing.** A sweep task (every `LIBRARIAN_POLL_S`) reads each ended run (`completed`, `failed`, `cancelled`) from `core.events`, `core.gates` and `core.questions` and writes `core.memory_episodes`: a `decision` per decided gate of the kinds `plan`, `method_choice`, `deviation` and `argus_plan`, an `owner_answer` per answered or defaulted question, and a `run_summary` last, as the mark that the run is done. `facts` come from tables; no LLM is called, so `summary` is null and `memory_structured_only` is the named state (M6-D24, M6-D43). Inserts are idempotent by id. A run continued after a resumable `/cancel` and ended again is swept once more: only its `run_summary` is replaced (upserted), and the decisions and answers settled since are added.
- **Pins.** The `pin_memory` command writes a `pin` episode. Its `data_policy` is the ref's effective policy at that moment (`api.policy.effective_policy`: the strictest of the project's current policy and the copies of the runs that own the ref), not the project's alone.
- **Reading.** `memory.search` (L0, full text, no embedding) returns, for the calling project, the episodes whose copied `data_policy` is no stricter than the calling run's (`local_only` reads all, `redacted` reads `redacted` and `cloud_ok`, `cloud_ok` reads `cloud_ok`), so loosening a project never hands a run what an older, stricter run wrote. Another project's episodes are returned only when the episode's copy, the calling run's policy and the source project's current policy are all `cloud_ok`. The tool is declared `data_derived: false`: every returned text already passed a prompt or chat of a policy at least as strict as the caller's. The change that gives episodes LLM summaries declares it `data_derived: true` in the same commit. `episodes(project_id, *, conn)` and `decisions(project_id, *, conn)` are the memory and decision tabs' readers; the caller owns the connection.
- **What becomes evidence.** Only an `owner_answer` that was not defaulted and a `decision` by `owner:*` become `owner` items. A defaulted answer, an `auto:*` or `timeout` decision, a `run_summary` and a pin are returned and never cited (M6-D32).
- **Status.** **Wired (ADR-0019 C1 item 1):** `serve`, when it builds the default program, starts `librarian.sweep_loop(pool)` as a task named `librarian` beside the publisher and the M8 tasks (a failed pass is logged at error and retried; the task dying ends the process, its name on the error; a stop cancels it), and `_default_program` builds its deps through `knowledge.setup(deps, pool=pool)`, which registers `web.search`, `web.fetch`, `argus.research`, `noetrix.search`, `noetrix.evidence_pack`, `noetrix.chunk`, `memory.search` and the `pin_memory` handler (`evidence.*` and `knowledge.ask` are still stubs that register nothing) and makes `ground` the Noetrix gate's. **Not wired yet:** `resolve_conflict` has no handler (`knowledge/commands.py` is a no-op until M6-2b); `setup` does not yet pass `knowledge=` (the researcher's runner) and `dsa replay`'s `_default_program` does not call `setup(deps, pool=None)` (W0k-b item 5's other halves); `provider_locality` still reads `locality`, not `retrieval_locality or locality` (V015's grounding check reads the same map, so the change needs its own field for V020's reach; fails closed while the shipped value is null); `util.digest_output` still receives an oversized tool result as a bare user message, without M6 section 1.4 rule 3's `<data>` wrapper, data naming or a scan of the digest (section 18 item 8 step 2). The scope rule, the re-sweep and the pin's effective-policy label (A5.4) are built.

## Data policy

`project.data_policy` is copied to the run and checked in two places:

1. **The egress filter** (`src/ds_agents/policy/data_policy.py`), in front of every prompt that carries data-derived content.
2. **The engine facade** (`ds_agents.llm.complete(..., data_policy=...)`, implemented). It refuses every engine whose provider is not `locality: local` under `local_only`, as a recorded failed attempt, so only local fallbacks can serve.

| Content entering a prompt | `cloud_ok` | `redacted` | `local_only` |
|---|---|---|---|
| schema, dtypes, aggregates (n ≥ 10 per cell) | yes | yes | local engines only |
| sample rows | ≤ 20 rows; PII columns masked; values cut to 64 chars | none (synthetic look-alike rows generated in-kernel from column stats instead) | local engines only |
| free-text columns | masked spans (presidio in the sandbox) | omitted | local engines only |
| small aggregate cells (n < 10) | shown | suppressed (`<10`) | local engines only |
| file names, column names | yes | yes, hashed if flagged sensitive | local engines only |
| tracebacks | yes, with values scrubbed | yes, with values scrubbed | local engines only |

Additional rules:

- Masking runs **inside the kernel** (`pii.scan` / `pii.mask`), so raw values never leave it for the filter.
- Secrets are scrubbed by regex on every prompt and log line, whatever the policy.
- The compiler rejects a `local_only` plan whose roles lack a local engine (V015).
- `no_retention` projects never bind Fable 5.1 (V016).
- Tests: a planted PII column and a `local_only` project assert that no cloud driver is called (fake drivers count calls), and that no masked value appears in any journaled request body.

## Budgets

The ledger kinds are those of `ds_agents.engines.ledger.RunLedger`, now backed by `core.ledger` through `PgLedger` (`reserve` / `commit` / `release` / `release_calls` / `take`, all async on the caller's connection):

| Kind | Unit | Default caps T0 / T1 / T2 / T3-phase |
|---|---|---|
| `llm_usd` | USD | 0.03 / 0.25 / 3.00 / 10.00 |
| `llm_calls` | count | 3 / 30 / 300 / 1,000 |
| `sandbox_seconds` | CPU s | 0 / 600 / 3,600 / 14,400 |
| `web_searches`, `web_fetches` | count | 0 / 5 / 40 / 120 |
| `noetrix_queries` | count | 6 / 20 / 120 / 300 |
| `argus_runs` | count | 0 / 0 / 1 / 2 |
| `argus_usd` | USD | 0 / 0 / 1.00 / 2.00 (ARGUS's own spend, reserved before the start and committed from the run's `exa_usd`; M6-D35) |
| `judge_usd` | USD | 0 / 0 / 0 / 0 (spent only by the bench's ledger anchor run, capped per invocation by `bench.judge_usd`; M8-D32) |
| `plan_repairs` | count | 0 / 1 / 3 / 5 |
| `tool_calls` | count | 0 / 30 / 300 / 1,000 |
| `egress_bytes` | bytes | 0 / 0 / 500 MB / 5 GB |

Account-level caps: `budget.daily_usd` (default 10) and `budget.monthly_usd` (default 100), in settings, owner-editable via `/budget`. Both bind the sum of every ledger kind whose unit is `usd` (`llm_usd`, `argus_usd`, `judge_usd`), summed as one move, and the 80% warnings read that same sum.

**Reservation algorithm** (inside `durable_call`, before the request):

1. Estimate. Claude: `messages.count_tokens` × input price + `max_tokens` × output price. Others: a byte-length heuristic.
2. Under `pg_advisory_xact_lock(hashtext('budget'))`, check:
   - step remaining ≥ estimate;
   - run remaining (caps − committed − open reservations) ≥ estimate;
   - today's committed + open + estimate ≤ the daily cap;
   - the same for the month.
3. Insert the `reserve` row and make the call.
4. Commit the actual cost from the `CallRecord` (`usd`, usage incl. cache tokens), then a `release` row for the remainder.

A refusal raises `BudgetExceeded`, and the step's `on_exhausted` applies. At 80% of any cap, a `budget.warning_80` event and a chat notice. `QuotaExhausted` from the facade (every engine 429) moves the run to `paused_quota`, which resumes by schedule or by `/continue`; hollow output is never shipped. Prices come from `ds_agents_engines.json` `pricing` (dated `as_of`); a call record whose price is unknown commits a USD estimate flagged `estimated`.

Frozen in `docs/contracts/M1.md` §7: the kind registry (`budget/kinds.d/*.json` and `core.ledger_kinds`, with `egress_bytes` in decimal bytes), ledger rows per issue of a call, UTC days and months for the account caps, the tier-default fallback for a run cap missing from `core.runs.budget`, and the release of open reservations when an attempt ends (M1-D13, M1-D21, M1-D23, M1-D29).

## Engines

The engine layer is the existing `ds_agents.engines` package plus the `ds_agents.llm` facade.

- **Role catalogue:** CONSENSUS §3, implemented in `src/ds_agents/engines/roles.py`: 24 roles, four tiers `cheap / strong / frontier / judge`, `MUST_RAISE`, `ALL_SKIPPED_RAISES = {report.section, knowledge.digest}`, named degradations.
- **Profiles:** `ds_agents_engines.json` defines `free-proxy` (default for development), `claude-max`, `claude-fable`, `hybrid`, `hybrid+noetrix` and `local-ollama`. Providers: freellmapi, anthropic (native SDK), openai, gemini, openrouter, groq, ollama, lmstudio, and noetrix (`/query`).

**Rules for callers** (enforced by review and an import-lint test):

1. Every LLM call is `ds_agents.llm.complete`/`acomplete(role, …)`. No module other than `ds_agents/engines/drivers/` imports a provider SDK.
2. Pass `run_id`, `step_id` and `data_policy` on every call, and an `observer` that writes the `CallRecord` to `llm.call` events and to the ledger commit.
3. `EnginesSnapshot` is resolved once per run (live `/models` at run start), stored in the CAS and pinned in the plan. Resumes and replays use the pinned snapshot.
4. Judge roles (`plan.review`, `review.critique`, `review.grounding`, `eval.judge`) bind to another model family when a key exists (the `hybrid*` profiles bind Gemini). Otherwise a persistent diversity banner appears on reports and in Ops.
5. Effort comes from `EngineSpec.effort`. Opus 5.5 defaults to `medium`; profiles set `high` for `plan.draft` at T3. No sampling parameters are sent to Claude (API version 2026-10-21).
6. Grounding (`RoleBinding.grounding`) injects Noetrix evidence after the stable system prompt. `chat.answer` is grounded in the `hybrid+noetrix` profile.

## Events

The event row schema is in [Database schema](#database-schema). An event is appended **only** through `core.append_event`, in the same transaction as the state change it reports.

| Kind | Data (key fields) |
|---|---|
| `run.created` · `run.classified` | `{tier, confidence, signals, cookbook_candidates}` |
| `run.planned` · `plan.revision_proposed` · `plan.revision_applied` | `{revision, digest, diff_summary, reason}` |
| `plan.locked` · `plan.deviation` | `{prereg_digest}` · `{field, locked, proposed, reason, gate_id}` |
| `run.started` · `run.draining` · `run.paused` · `run.paused_quota` · `run.resumed` · `run.completed` · `run.failed` · `run.cancelled` · `run.forked` | `{status, reason?, resumable?, fork_of?}` |
| `step.ready` · `step.started` · `step.completed` · `step.failed` · `step.skipped` · `step.degraded` · `step.retry` · `step.cancelled` | `{revision, attempt, resource, duration_ms?, outputs?, degradation?, error?}` |
| `step.progress` | `{note}`: short progress text (≤ 140 chars, from the model's act turns) |
| `llm.call` | the `CallRecord` minus bodies: role, tier, provider, requested vs served model, tokens incl. cache and reasoning, usd, latency, finish reason, retry reason, grounding status |
| `tool.call` · `tool.result` | `{call_id, tool, level, ms, ok, artifact?}` |
| `check.pass` · `check.warn` · `check.fail` | `{check_id, step_id, detail}` |
| `critic.verdict` | `{pass: plan\|results\|grounding, score, flags[], cut_numbers[]}` |
| `gate.opened` · `gate.decided` · `gate.expired` | `{gate_id, kind, decided_by?, action?}` |
| `question.asked` · `question.answered` · `question.defaulted` | `{batch_id, ids[]}` |
| `knowledge.route_decided` · `knowledge.evidence_added` · `knowledge.conflict` · `knowledge.argus_progress` | `{route decision, bundle_id}` · `{bundle_id, bundle_sha256, sub_question, route, coverage, confidence, items, citable, warnings, dropped}` · `{bundle_id, bundle_sha256, conflict_id, rule, status, items, winner, note}` · `{argus_run_id, stage, status, seq, eta_s, exa_usd}`; an event carries ids, counts and codes, never a quote or a page's text, and `sub_question` is its id (M6 §9.1) |
| `artifact.registered` · `artifact.published` | `{alias, sha256, kind, size}` · `{alias, path}` |
| `budget.reserved` (debug) · `budget.warning_80` · `budget.exhausted` | `{kind, used, cap}` |
| `eta.updated` | `EtaUpdated` (M8 §2.10): `{revision, p50_s, p80_s, basis: history\|prior, n, owner_wait, method, step?, queue_s, seed, draws}`; actor `service:eta`, appended only on a material change |
| `sandbox.kernel_started` · `sandbox.queued` · `sandbox.oom` · `sandbox.timeout` · `sandbox.reaped` · `sandbox.egress` | `{kernel_id, profile, mem, host?}` |
| `security.injection_suspect` | `InjectionSuspect` (M3b): `{revision, attempt, call_seq, tool, sha256, pattern, source?}`, `source` at most 200 characters; appended for every knowledge tool result that trips the pattern list |
| `service.degraded` · `service.recovered` | `{service, reason}` |
| `hook.fired` · `hook.paused` | `{hook_id, trigger, recipe, run_id?, reason?}` (M9, [`RECIPE_BOOK.md`](RECIPE_BOOK.md) §4) |

The registry also holds ADR-0001's `run.fenced`, `call.reissued_uncommitted` and `step.queued`. Kinds live in `events/kinds.d/*.json` and `core.event_kinds`, one file per piece (M1-D13). The Python `append_event` wrapper, `follow`, the JSONL mirror and the data of the kinds M1 emits are frozen in `docs/contracts/M1.md` §8 (M1-D13, M1-D24).

**NOTIFY channels:**

| Channel | Payload | Listener |
|---|---|---|
| `run_events` | `<run_id>:<seq>` | gateway (cards) and api (SSE) |
| `commands` | `<id>` | orchestrator pump |
| `outbox` | `<consumer>:<id>` | gateway and orchestrator consumers |
| `gates` | `<gate_id>` | the fallback substrate |

Listeners always re-read from the table, so a payload is a hint, never data. A lost NOTIFY is covered by a 5 s safety poll.

**JSONL mirror:** `workspace\projects\<slug>\runs\<run_id>\events.jsonl` is published at run end, and on demand from the console. Events are retained indefinitely; payloads over 8 KB go to the CAS and are referenced from `data`.

## ETA

`src/ds_agents/eta/`, deterministic and seeded. The frozen contract is [`docs/contracts/M8.md`](contracts/M8.md) §2 and its later revisions; this section states the design and every place it departs from the earlier text.

**Model.**

1. **Key:** `<cookbook>.<step>|<agent>|<engines profile>/<run tier>|<size bucket>` (a step with no cookbook origin keys as `adhoc.<step kind>`). The family of a key is its cookbook id. "Tier" is the run's tier, which is known before the step starts. The size bucket is `min(12, max(0, ⌊log₂(run input bytes / 1 MiB)⌋))`, or `?` when the run has no input bytes or the step or an ancestor holds an acquisition grant (ADR-0008 §2).
2. **Learned time is work time** (ADR-0008 §1.2): `finished_at − started_at` less every slot, admission, kernel and owner wait, each instant counted once. An attempt that spans a re-drive, or has a `step.quota_wait`, is left out. One observation per attempt that started, ended `succeeded` or `degraded` and is not excluded, applied exactly once, guarded by the attempt's `core.eta_predictions` row. Failed and cancelled attempts are not observations.
3. **Prior**, by precedence: the step's `eta_prior` (source `cookbook`); the Noetrix `/stats` and ARGUS stage-duration adapters (named, not built: each returns nothing until a revision freezes the fields it reads); a default by step kind. Floors: p50 ≥ 1 s and σ₀ ≥ 0.25.
   - μ₀ = ln p50
   - σ₀ = (ln p80 − ln p50) / 0.8416
   - κ₀ = 2, α₀ = 2, β₀ = σ₀²
4. **Update** after each observed attempt with x = ln(seconds) (a Normal-inverse-gamma update):
   - κₙ = κ₀ + n
   - μₙ = (κ₀μ₀ + n·x̄)/κₙ
   - αₙ = α₀ + n/2
   - βₙ = β₀ + ½Σ(xᵢ − x̄)² + κ₀n(x̄ − μ₀)²/(2κₙ)
5. **Predictive:** log-duration ~ Student-t(2αₙ, μₙ, c·√(βₙ(κₙ+1)/(αₙκₙ))), where `c` is the family's calibration factor; p50 = e^{μₙ} and p80 = e^{μₙ + t₀.₈·scale}. Quantiles come from the standard library (`eta/tdist.py`); the core image has no scipy. With no history the prior-predictive p80 is about 3 % below the cookbook's p80, because β₀ = σ₀² gives a narrower scale than σ₀; calibration's `c` absorbs it.
6. **LLM-heavy steps** add (step token budget ÷ observed tokens/s of the run's engines profile) when that exceeds the model's p50, **on a prior basis only** (history already holds token time). The floor is recorded on every prediction.
7. **Running steps:** the remaining time is sampled from the predictive truncated at the elapsed work time, in survival space.
8. **Run ETA:** a Monte Carlo of `DRAWS` draws seeded by `(run_id, plan revision)`, not by `last_seq`: the same revision keeps the same random numbers, so the estimate does not jitter at every event (it differs from this section's earlier text, which seeded on `last_seq`). Each draw samples the remaining steps and runs the **same list scheduling as `schedule()`** (an equivalence test pins the makespan against the real scheduler on fixture plans) with the run's capacity, the global slots, other runs' running attempts and each kernel as a one-seat resource. Not simulated: other runs' pending steps, memory admission, retries, owner waits (gates take zero time and are shown apart). The plain critical path (p50 and p80 path lengths) is computed beside it and both are stored; the setting `eta.method` picks the one shown.
9. **Basis and n:** the smallest `n` over the unfinished non-gate steps' keys; basis `history` exactly when n ≥ 3, else `prior`.
10. **Emission** (the service is not started by `serve` yet; see the librarian Status): one ETA service (an orchestrator task, session advisory lock) predicts, settles, recomputes and appends `eta.updated` only on a material change (a new revision, basis, owner-wait or running step, or a p50 or p80 move of at least 10 % and 30 s). The progress card and `RunCard`'s `eta_*` fields read the stored estimate (`core.eta_runs`).
11. **Display:** the ETA is the estimated time until the current step and the whole run finish, in plain words: "Run done in ~14 min (by 15:42, at the latest ~22 min) · this step ~2 min · from 12 past runs", or "· rough estimate" when n < 3, and "+ your approval" when the run waits on the owner. The likely finish is p50 and "at the latest" is p80; percentile names never reach the UI.
12. **Calibration:**
   - Each settled prediction stores whether the step finished under its p80 (`p80_hits` / `p80_total` on the key; the probability-integral transform and the actual time on the prediction row). Ops shows coverage per key family (`v_eta_coverage`, `v_eta_recent`).
   - Monthly, per family with enough observed production predictions in the last 30 days, and **only when the Wilson 95 % interval of its coverage excludes 0.80**: `c ← c × 1.1` when the interval lies below 0.80, `c ← c × 0.95` when above, clamped to [0.5, 3]. The interval test is an addition to the earlier text (without it a calibrated family is adjusted in about 40 % of months).
   - Bench runs update `step_stats` like any other run, and are left out of production coverage and the ETA gate.
   - **Open (CONSENSUS §6, M8's ADR):** if the plain critical path meets 75–85 % coverage, drop the Monte Carlo. Both estimates are stored from each run's first estimate so the decision rests on run-level coverage and sharpness (`v_eta_runs`).

## Security

**Side-effect levels** (CONSENSUS D17):

| Level | Meaning | Approval | Examples |
|---|---|---|---|
| **L0** | read and compute, no external effect | none | artifact.read, catalog.search, noetrix.search/evidence_pack/chunk, checks.run, math.verify, method.choose |
| **L1** | write the project workspace | none | sandbox.exec (writes `/work`), artifact.write, lake.write_table, report.render, mlflow.mirror (local) |
| **L2** | network egress or paid call | listed at the plan gate within budget; otherwise an `approve_l2` gate | web.search, web.fetch, data.fetch_url, data.api_pull, data.sql_read (owner database), argus.research, image.build, egress grant |
| **L3** | external write or vault ingest | `approve_l3` gate, outbox, at most once | data.sql_write, vault.ingest (Noetrix), git.push, dashboard.publish |
| **L4** | destructive | `confirm_l4` per action with the exact list echoed, owner only, never pre-approved | artifact.delete, lake.drop, workspace overwrite, data.sql_ddl_drop |

LLM calls are budgeted, not gated.

**Agent tool profiles** (`config/agents/<agent>.yaml`; validator V005):

| Agent | Tool profile |
|---|---|
| intake | catalog.search, memory.search, noetrix.search, ask_owner |
| planner | catalog.search, memory.search, noetrix.search, method.choose, ask_owner |
| researcher | noetrix.\*, web.search, web.fetch, argus.research, evidence.write, ask_owner |
| data_engineer | sandbox.exec.\*, artifact.\*, lake.write_table, data.fetch_url, data.api_pull, data.sql_read, data.sql_write, image.build, git.push, knowledge.ask, ask_owner, plus L4 tools behind confirm gates |
| analyst | sandbox.exec.\*, artifact.\*, lake.write_table, math.verify, method.choose, knowledge.ask, ask_owner |
| reporter | artifact.read, evidence.lookup, report.render, sandbox.exec.py (rendering only, read-only inputs) |
| critic | artifact.read, evidence.lookup, checks.run, math.verify, sandbox.exec.ro (read-only `/work`) |

**Authentication.**

- **Telegram:** updates from any user other than `DSA_TELEGRAM_ALLOWED_USER_ID` are dropped and logged by id only. Group or channel membership is left immediately (`my_chat_member`).
- **Mini App:** `Authorization: tma <initData>` is checked by ARGUS's recipe: HMAC with key = HMAC_SHA256("WebAppData", bot_token), pre-derived as `DSA_INITDATA_KEY`, so the `api` never holds the bot token; max age 3600 s; single user. `POST /api/session` exchanges it for an opaque 12 h token (stored hashed in `core.sessions`, revocable by `/logout`), sent as `Authorization: Bearer`.
- **CSP:** `default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org`. No inline script and no `unsafe-eval`. Every response also carries `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, and `Cache-Control: no-cache` unless its handler sets one, so a WebView never runs a stale `app.js` after an update (ARGUS `webapp/server.py`).

**Secrets matrix.** Each container receives only its own variables. `dsa secrets split` writes `.env.orchestrator` from `.env`; the other services use explicit `environment:` interpolation.

| Service | Variables |
|---|---|
| gateway | bot token, DB URL |
| api | initData key, DB URL |
| orchestrator | provider keys, Noetrix and ARGUS tokens, sandboxd token, DB URLs |
| sandboxd | its token, the Docker socket |
| kernels | nothing |

Logs and journal bodies are redacted by the facade's `_redact` plus a global scrubber.

**Prompt injection.**

- Fetched content and dataset text are data blocks.
- The tool grants of the step are the only callable tools; arguments are validated against schemas.
- L2+ needs plan-level declaration or a gate; no L3/L4 action can be triggered without its gate.
- The critic flags plan deviations.
- `security.injection_suspect` events feed the red-team suite (M10).

**Supply chain.** `uv.lock`; image digests in plans; no litellm (GHSA-5mg7-485q-xm76, excluded by ARGUS); CI checks for new dependencies.

## Mini App API

The `api` service is aiohttp on `:8790`. It serves `/`, `/static/*` (the ported ARGUS console) and `/api/*`. Routes match [`MINIAPP_APP_FLOW.md` §6](MINIAPP_APP_FLOW.md):

- **Auth:** `POST /api/session` takes `tma` auth; every other `/api/*` route takes only the `Bearer` session, the stream and the polling fallback included. `initData` expires after 3,600 s and a Telegram Desktop console stays open longer (ADR-0005 Desktop), so a client that kept `tma` would fail its first reconnect after an hour (`docs/notes/DECISIONS.md` L-25).
- **Writes:** writes never mutate state directly. They insert a `commands` row with `dedupe_key` = `api:<client request id>` (the `tg:` and `cb:` prefixes belong to the gateway, M2a §4.1), then return `202 {command_id}` (or `409 conflict` / `400`).
- **Errors:** `{error: {code, message}}` with codes `expired, missing_field, hash_mismatch, wrong_user, not_found, conflict, busy, budget, policy, bad_request, internal, network`.

| Route | Returns / does |
|---|---|
| `POST /api/session` | `tma` → `{token, expires_at}` |
| `GET /api/me` | user, bot, active profile, public URL, versions |
| `GET /api/home` | active runs (status, ETA band, spend), open gates and questions, spend vs caps, health strip |
| `POST /api/requests/dry_run` | `{text, project?, attachments?}` → classification + cookbook candidates + estimate (no run created) |
| `GET /api/runs` · `POST /api/runs` | list (filters: project, status) · `start_run` command |
| `GET /api/runs/:id` | run row, current revision summary, steps with status/ETA/cost, `last_seq` |
| `GET /api/runs/:id/stream` | **SSE** (below) |
| `GET /api/runs/:id/events?after=&limit=` | polling fallback, same cursor |
| `GET /api/runs/:id/plan?revision=` | revision IR (rendered), diff vs the parent, critic notes, pre-registration, gate status |
| `GET /api/runs/:id/steps/:sid` | attempts, calls (cost), checks, notebook cells, events |
| `POST /api/runs/:id/{cancel,continue,fork}` | commands; fork body `{at_step, params}` |
| `POST /api/gates/:gid` | `{action: approve\|edit\|reject\|choose, payload_sha256, changes?, feedback?, option?}` |
| `GET /api/artifacts/:ref` (+ `/preview`, `/download`) · `POST /api/artifacts/:ref/send` | metadata · server-rendered preview (tables via DuckDB, first 50 rows, masked per policy) · authenticated download · outbox `tg.document` |
| `GET /api/evidence/:bundle` | the bundle with items (tap-to-verify payloads) |
| `GET /api/projects[/:slug]` · `GET /api/cookbooks[/:id]` · `POST /api/cookbooks/:id/compile_preview` | catalogue and compile preview (no run) |
| `GET\|PUT /api/engines` | the ARGUS engines screen contract (validated before it applies) |
| `GET /api/ops` · `GET\|PUT /api/settings` | metric views, queue, kernels, heartbeats · settings (writes via `set_setting`) |
| `POST /api/uploads` (+ `PUT …/chunk`, `POST …/finish`, `DELETE`) | resumable upload (8 MB chunks, under the tunnel's request-body limit) → inbox → `ingest` command |
| `GET /api/studio?run=&project=` · `GET /api/studio/stream` | Agent Studio presence: a `StudioSnapshot`, then SSE deltas (`snapshot`, `presence`, `station`, `transient`, `run`, `banner`); see below |
| `GET /api/runs/:id/studio/timeline?from=&to=` | presence keyframes for replaying a finished run |

**Stream protocol.** The SSE response is `text/event-stream` with `Cache-Control: no-cache` and no compression.

- Each event is `id: <seq>`, `event: <kind>`, `data: <event json>`.
- `: hb` every 15 s.
- `retry: 2000`.
- The server ends the stream after 30 min; the client reconnects with `Last-Event-ID`.
- The client (`static/stream.js`) reads it with `fetch` and a `ReadableStream`, because `EventSource` cannot send `Authorization`.
- After 3 failed reconnects, or behind a quick tunnel, it falls back to polling every 2 s.
- `GET /api/stream` streams Home-level changes (run status, gates, health).

**Agent Studio presence** (CONSENSUS D21, [`AGENT_STUDIO.md`](AGENT_STUDIO.md)). `src/ds_agents/studio/` holds a pure, deterministic projector, `project(events, plans, at, scope) → StudioSnapshot`, that folds `core.events` and the runs' current plan revisions into one presence state per agent (precedence `waiting_owner > blocked > paused > handing_off > reviewing > working > thinking > queued > waiting > done > idle`), station states and time-bounded transients (handoffs, verdict stamps, deliveries). The `api` keeps the fold for non-terminal runs in memory, reads `core.events WHERE id > cursor` on each `NOTIFY run_events`, takes `at` from the database clock, and serves the snapshot, the SSE deltas (same wire protocol as above, `id` = `core.events.id`) and the replay timeline. Presence stores nothing and carries only allow-listed fields (titles, notes ≤ 140 chars, tool and model names, artifact aliases and kinds, gate kinds, degradation names, check ids). The client vendors a tree-shaken three.js bundle under `static/studio/vendor/`, so the CSP is unchanged.

## Telegram gateway

`src/ds_agents/gateway/` uses python-telegram-bot `>=22.8,<23` with long polling (`timeout=50`, `allowed_updates=[message, callback_query, my_chat_member]`), one replica, and a bot token separate from ARGUS's.

- **Commands** are those in [`PRD.md` §6](PRD.md). Each becomes a `commands` row; the gateway holds no run state.
- **Attachments:** documents and photos ≤ 20 MB (the cloud Bot API's download limit) go to `getFile` → the inbox → an `ingest` command. Larger files go through the Mini App uploader or the inbox folder; the local Bot API server is an M9 option.
- **Cards:**
  - **Progress card:** one per run; it lists the steps with status chips, the ETA band, spend, and an "Open in console" `web_app` button. It is edited at most every 3 s and only when its rendered sha changes (`tg_messages.last_render_sha256`), driven by `NOTIFY run_events`.
  - **Gate cards:** Approve / Edit / Reject / Open plan.
  - **Question cards:** options plus "Use default (…)".
  - **Result card:** a summary of at most one screen, files as documents (≤ 50 MB), figures as a media group (≤ 10).
  - **Problem card:** sent on failure, quota pause or a health change.
- **Callback queries** from the owner become commands with `dedupe_key = cb:<callback_query.id>` (messages and slash commands: `tg:<chat_id>:<message_id>`; both prefixes belong to the gateway, M2a §4.1), and are answered within 10 s; dropped callbacks (strangers) are never answered.
- **Messages over 4,096 characters** are never sent; they become a console link.
- **The outbox consumer** sends `tg.*` rows. On `RetryAfter`, the row is deferred and other chats are not blocked.
- **The menu button** is set at start to the stable tunnel URL.
- **`/status`** reads `core.heartbeats` and the health probes.
- **`/team`** renders the Agent Studio snapshot (all active runs) as one line per agent, with an "Open studio" `web_app` button to `#/studio`.

The progress card, gate keyboards, Markdown fallback and attach-on-action are ported from ARGUS `bot/common.py`, `bot/progress.py` and `bot/runs.py` (copied, then adapted).

## ARGUS and Noetrix clients

- **ARGUS:** `src/ds_agents/knowledge/argus_client.py`, contract and failure modes in [`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md). Research steps run on the `argus` queue (global concurrency 1). A start is idempotent across attempts (`external_ref` is a hash of run, step key, tool and args, with no attempt number), and an ARGUS plan is auto-approved only under an owner-approved DS plan; otherwise ARGUS's plan gate is relayed as a DS gate of kind `argus_plan`. ARGUS's own spend is the ledger kind `argus_usd`. `redacted` projects never use ARGUS (its shipped engines profile sends prompts to a provider that trains on them), and `local_only` projects never reach it (its reach is cloud; `argus_refused_policy`). With no token, or a rejected one, the mode is `relay` only when `ARGUS_REPORTS_ROOT` is set (the owner runs the topic in ARGUS by hand and the step imports `evidence.json` by run id), else `off`, and the light-web fallback runs. Imported findings keep their quotes and verdicts; an import that was not fact-checked is capped at 0.5 credibility and flagged `unjudged`.
- **Noetrix:** the existing `ds_agents.engines.noetrix_client.NoetrixClient` plus per-role grounding plus the `noetrix` provider kind; see [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md). The orchestrator wraps it with semaphore 4, a per-run cache keyed by `(endpoint, q, preset, profile, knobs)` (the Noetrix profile changes the result, so it is in the key), and a circuit breaker (3 failures → open 60 s → half-open `/health`). The token lives only in the orchestrator. `NOETRIX_BASE_URLS` lists endpoints for read replicas later.
- **Light web:** `src/ds_agents/knowledge/light_web.py` is ported from ARGUS `engines/search.py`, `engines/fetchers.py` and `engines/urls.py` (the SSRF guard included). Each call is L2 and budgeted.

## Observability

The frozen contract is [`docs/contracts/M8.md`](contracts/M8.md) §4 to §6 and §9.

- **Event log:** the source of truth; see [Events](#events). Metrics are plain SQL views in `core` (0081), over `core` only: every text column is an identifier or a pattern-guarded name, and no view exposes free text, a payload, a quote, a deliverable's number or a session. Ops computes window percentiles from the row-level base views (`v_step_agents`, `v_llm_calls`, `v_gate_waits`).
  - `v_latency` (p50/p95 by role, model, agent);
  - `v_cost_daily` (USD by provider, model, role, agent, day);
  - `v_cache_ratio`;
  - `v_errors` (by class);
  - `v_degradations`;
  - `v_checks` (pass/warn/fail by check id);
  - `v_gates` (rate, time at gate);
  - `v_eta_coverage`, `v_eta_recent`, `v_eta_runs`;
  - `v_sandbox`;
  - `v_knowledge_calls` and `v_knowledge_coverage` (Noetrix latency, abstention, ARGUS waits, coverage);
  - `v_ds_signals` (DS quality signals: leakage flags raised and resolved, SRM incidence, CV fold variance, calibration error, backtest coverage, multiplicity applied, numbers cut).
  - The bench population (project ids matching `^bench(-|$)`) is read from the project, not from the run's origin, and is left out of production figures.
- **Traces** (the exporter, the mirror and the probes below are not started by `serve` yet; see the librarian Status): spans are a **projection of the event log**, not instrumentation of the runtime. `core.append_event` derives `trace_id` (one trace per run) and `span_id` in SQL, so every new event has them across restarts. An exporter task in the orchestrator reads each run's events after a per-run cursor on the gapless `seq` (`core.export_cursors`; never on `events.id`, which is assigned at insert, not at commit), builds `run → step → llm.call | tool.call` spans when their closing event appears, and moves the cursor only after the endpoint accepted the batch (at least once; a duplicate carries the same ids). It starts only when `DSA_OTEL_TRACES_URL` is set.
  - Attributes are an allow-list of ids, names, counts and database times (`dsa.*`, OpenInference and the OpenTelemetry GenAI conventions). **No prompt, completion, message, tool argument or result, error message, title, quote, file name, alias or project id is ever set**; a test exports a run whose every text field holds a sentinel and finds it nowhere.
  - The sink posts the OTLP/HTTP protobuf with `httpx` (redirects not followed, no environment proxy) and counts only a 2xx as accepted; no OTLP exporter package is used, because it counts a 3xx as success. The Phoenix project name is set once, as the resource attribute `openinference.project.name`.
  - A run whose effective policy is `local_only` is exported only when the endpoint's host is exactly `phoenix`, `localhost`, `127.0.0.1` or `::1`; otherwise it is skipped and counted (banner `tracing_skipped_policy`). Phoenix is not a provider: it is a container on `dsa_core`, published on loopback only. Because it has no credential, its hardening keys are part of the contract and `tests/test_compose_m8.py` asserts them: external resources, telemetry, the MCP server, the agent assistant and sandbox providers are off, and CSRF trusted origins are its own loopback origins. A deployment that publishes 6006 beyond loopback needs a contract revision first.
- **Logs:** structured JSON per service with secrets redacted. There is no Prometheus endpoint (M8-D23): nothing scrapes it, and the views and Ops cover NFR-7.
- **MLflow mirror** (`services/mlflow_mirror.py`, an orchestrator task; it is not part of the librarian):
  - It copies `ExperimentRecord` artifacts (kind `result.json`, contract `experiment_record.v1`: parameters, metrics, per-fold metrics, data digests, model alias, seed; aggregates and digests only, never a row) into MLflow through its REST API over `httpx`, with no `mlflow` package. Kernels never call MLflow.
  - Work is a `core.outbox` row of kind `mlflow.mirror` (consumer `orchestrator`, level L1, idempotent by the record's sha256), taken as the publisher takes its rows and never left `in_flight`. It runs only when `DSA_MLFLOW_URL` is set.
  - A non-empty `DSA_MLFLOW_URL` that is not a plain `http(s)://host[:port][/path]` makes `serve` exit at start with `OrchestratorExit(2)` and a message that holds no part of the URL (userinfo can hold a password); the mirror never waits silently on a bad setting (ruled 2026-11-27, M8 §22, Revision 9; the check and its `serve` call are not yet in the code).
  - A record of a `local_only` or `redacted` run is mirrored only to a local host; otherwise its row settles `done` with `mlflow_refused_policy`.
  - A row that cannot be mirrored settles `failed` with backoff and a result `{"error": <code>}`, never the server's message. `record_metric_conflict` refuses a `fold.<k>` metric beside a `fold_metrics` key `<k>`, which would put two values under one MLflow key. A row that stays due too long raises the `mlflow_backlog` banner.
- **Health:** each service writes `core.heartbeats` every 15 s. `/status` and the Ops screen read it together with probes of Noetrix `/health`, ARGUS, the tunnel URL (`probe:tunnel`, from the orchestrator, redirects not followed), Phoenix and MLflow (the last two only when configured), and providers' `/models`.
- **Banners (named degradations):** `tracing_export_failing`, `tracing_skipped_policy`, `mlflow_backlog`, `eta_out_of_band`, `eta_service_down`, plus the bench's own (`judge_same_family` and the rest of M8 §9.3).

## Benchmark and gates

`src/ds_agents/bench/`, the repository's `bench/`, and `docs/EVALUATION.md`; the frozen contract is [`docs/contracts/M8.md`](contracts/M8.md) §7 to §8, as amended by Revision 9 (2026-11-27, M8 §22).

- **Suites and split.** A suite manifest sets its cadence (nightly, weekly, release), whether it gates, and its tier. The split is M5b's `dsa-split-v1` hash (about 30 % test). Bench runs live in four projects by policy (`bench`, `bench-redacted`, `bench-local-only`, `bench-private`), actor `cli`.
- **Sealed test split.** `bench/test_ledger.jsonl` is append-only; `dsa bench unseal` runs on the host from a clean checkout, writes and fsyncs one line before the first call, and refuses a dirty tree, a short reason, or a second opening of the same code without an owner deviation. "The same code" means HEAD's tree apart from the ledger file: committing the previous opening's line must not make every second look a first one. A sha's first opening is the one that counts. A run in the container needs the opening's id, a ledger line whose `git_sha` equals `DSA_GIT_SHA`, and permits one run of each suite the opening names. A test-split run of a suite with no test tasks writes a results file with n = 0.
- **Judge.** A judge call reserves `judge_usd` before it is sent, through a ledger anchor run in the `bench` project, under the account caps. The judge's family is checked against the families of every `served_model` of the analysed run. A task is **unjudged**, never passed, for `judge_refused_policy`, `judge_budget`, `judge_unavailable`, or `judge_suspect`: a data part that trips the critic's own injection or reply-shape check (the same imported checks, with the critic's per-part modes, so platform JSON that legitimately holds a `"verdict":` key is not refused). A second judge of another family measures agreement (linear-weighted κ with AC1 beside it); with none, `judge_agreement_unavailable`.
- **Statistics** are stdlib and exactly defined: percentile bootstrap over tasks, a paired bootstrap on per-task pass@1, an exact McNemar test, Wilson intervals, Holm over suites.
- **Gates** (`bench/gates.yaml`; `diag` never blocks, except that `trap_recall` with n < 10 fails; a gate whose inputs are missing fails):
  - Hermetic, on every pull request and push: `cookbook_goldens`, `plan_determinism`, `replay_goldens` (`not_run(pg_unavailable)` on the job without Postgres), `security_injection` and `trap_recall`; CI also checks that the ledger extends its base's, that no private task or secret is in git, and that every replay fixture maps to a dev-split task.
  - Live, on the PC: `suite_success`, `grounding_precision` and `cost`, on **their suite's own cadence**: the nightly run gates the suites whose manifest says nightly, the weekly run those that say weekly, and a suite the report lacks fails `missing_input`. `eta_calibration` (weekly, over `v_eta_recent`) and `judge_agreement` (release).
  - The diag reasons apply by gate: `n<10` to every live gate; `no_baseline` to `suite_success` and to `cost`'s latency half; the judge reasons only to the gates whose inputs are judged, so a same-family judge never turns off the cost gate.
- **Release** (`dsa bench release-check <sha>`, on the host with git): the sha's latest nightly verdict and its latest weekly verdict passed; the hermetic report ran `replay_goldens`; the sealed ledger holds the sha's counted opening and every gating `suite_success` suite has its results file (an empty test split pools to `diag(n<10)`); `judge_agreement` holds per suite report. `release-check` reads only `results/<opening id>/<suite>/`, never an ad hoc report.
- **Files** under `<DS_AGENTS_HOME>/bench`: `results/<bench_run_id>/<suite>/` (results, `run.json`, `report.md`, `report.json`) and `reports/` (the nightly and weekly reports with their gate verdicts, each carrying the commit's sha).
- **Ruled 2026-11-27, code to follow:** the cadence rule, the weekly command and verdict, the diag-by-gate rule, `judge_suspect`, the strict `expected` set, the one results layout. M8 §22 (Revision 9) has the exact text.

## Deployment

| Stage | Where | What changes |
|---|---|---|
| 1 | Owner's PC | Compose as above; Docker's disk image on the NVMe `G:` (ADR-0009); everything else under `A:\DS_Agents`; boot per ADR-0002 (Docker Desktop + auto sign-in, or a systemd WSL2 distro started by a scheduled task); nightly `backup` job (`pg_dump -Fc` + CAS manifest, 14 kept); restore drill in M10 |
| 2 | Hybrid | `postgres`, `gateway`, `api` and `cloudflared` on a small VPS; `orchestrator`, `sandboxd` and kernels on the PC, reaching Postgres over Tailscale. Runs queue while the PC sleeps; published artifacts move to S3-compatible storage (`S3Store`); the webhook option becomes available |
| 3 | AWS | EKS (orchestrator; kernel pods on a gVisor or Kata node pool via RuntimeClass) or ECS for the stateless services; RDS Postgres 17; S3 for the CAS; Secrets Manager; ALB; Noetrix read replicas per `NOETRIX_INTEGRATION.md` §7 |

Dev/test host, not a stage (ADR-0012, accepted 2026-11-10): the owner's MacBook (arm64) runs hermetic suites, the S2 kernel/posix container and arm64 image builds from a named sha, driven over SSH by the PC, with code moving only by git (a bare repo on the Mac). It never serves production or fails over, starts no sandboxd and no kernels (a declared no-kernels mode, until M10-5a's Linux-engine host gate in an arm64 VM), holds owner project data only under ADR-0012 §5 (the owner allows `local_only` data in the DSA work root), no production token and no copy of the PC's `.env`, and never uses the Mac's own (outdated) Noetrix or ARGUS, and its results are advisory: the PC's x86_64 runs stay the run of record.

The observability profile is started on its own: `docker compose -f compose.yaml -f compose.obs.yaml --profile obs up -d phoenix mlflow`. Both services sit on `dsa_core` only (no kernel network joins it), publish on the PC's loopback, and have no credential, so the tunnel never routes them. The orchestrator receives `DSA_OTEL_TRACES_URL`, `DSA_MLFLOW_URL`, `DS_WEBAPP_PUBLIC_URL`, `DSA_BENCH_JUDGE_PROFILE`, `DSA_BENCH_JUDGE2_PROFILE` and `DSA_GIT_SHA`, each empty meaning "off"; it mounts the checkout's `bench/` read-only and `<DS_AGENTS_HOME>/bench` read-write. A deploy sets `DSA_GIT_SHA` to the full sha of the clean tree it builds, beside `DSA_VERSION`; an empty value refuses every test-split bench run.

Upgrades: `dsa db migrate` runs first; the orchestrator drains (`stop_grace_period 120 s`), and on restart a worker takes the run lease and re-drives from rows; completed calls come back from the journal (ADR-0001, item 7).

## CLI

`dsa` (`ds_agents.cli:main`, a console script):

| Command | Does |
|---|---|
| `dsa db migrate` | apply migrations |
| `dsa serve {gateway,api,orchestrator,sandboxd}` | run a service |
| `dsa plan compile <request.yaml> [--selection rec.json]` | compile and print digest and validation |
| `dsa cookbook test <id>` | run a cookbook's goldens and traps (used by `cookbook-factory`) |
| `dsa replay <run> --audit` | replay from the journal; report divergence and artifact equality |
| `dsa bench <unseal\|run\|report\|gate\|nightly\|weekly\|ledger\|mine\|review\|release-check>` | the evaluation harness (`EVALUATION.md`, M8 §7.4): `unseal` and `release-check` on the host with git; `run --live`, `mine`, `nightly` and `weekly` inside the orchestrator container; `report`, `gate` and `ledger` read files only. `weekly` is ruled and not yet registered (`dsa bench weekly` is an argparse invalid-choice error today). The runner commands refuse `not_built` (exit 2, nothing written) until the runner lands |
| `dsa images build <name>` | build and lock a kernel image |
| `dsa secrets split` · `dsa secrets derive-initdata-key` | generate per-service environment files and the derived initData key |
| `dsa doctor` | check Docker, WSL memory, volumes, tunnel, Noetrix, ARGUS, providers, clock. M0 stub in `src/ds_agents/cli.py` checks python, home, engines, docker (server >= 26), postgres (TCP); `--json`, `--only`; exit 0/1/2 |

## NFR traceability

| NFR (PRD §7) | Mechanism | Test or live check |
|---|---|---|
| NFR-1 latency (T0 ≤ 30 s p90, T1 ≤ 5 min p90) | interactive queue lane; T1 skips the planner | `bench quick-qa` / `single-step` latency report; live T0 in Telegram (M2), T1 (M4) |
| NFR-2 no lost work, at-most-once | journal `issued`/`ok` rows (reconciler, ADR-0001); outbox `in_flight → unknown`; `step_one_live` index | bake-off tests 2–6; `tests/engine/test_crash_points.py` (kill -9 at every journal boundary); sleep test (M2) |
| NFR-3 cost caps | `PgLedger` reservations, daily/monthly caps, 80% alerts | `tests/budget/test_reservation.py` (concurrent reservations never exceed caps); bench cost gate |
| NFR-4 security | levels, gates, sandbox hardening, initData/session, CSP | `tests/security/` red-team suite (escape, egress, injection → side effect); auditor review per infra WP |
| NFR-5 privacy | facade refusal under `local_only`; egress filter; V015/V016 | `tests/policy/test_local_only.py` (no cloud driver call); PII masking golden |
| NFR-6 portability | `Paths` from `DS_AGENTS_HOME`; `art://` rows; same images | lint test: no `A:` literals; Stage-2 rehearsal (M10) |
| NFR-7 observability | append-only events, SQL views, optional Phoenix | `tests/events/test_gapless_seq.py`; view smoke tests |
| NFR-8 accessibility | UX brief rules | Playwright screenshots at 360/1280 px, light/dark; axe checks (M7) |
| NFR-9 reproducibility | pins, seeds, digests, notebook re-execution | `dsa replay --audit` equality in CI goldens; plan-determinism 100% |

## Pinned versions

Verified 2026-11-01 unless noted. Everything else is fixed by `uv.lock` or an image digest at its milestone and recorded in `docs/notes/`.

| Component | Pin | Evidence |
|---|---|---|
| Python | 3.12 (`>=3.12,<3.13`) | `pyproject.toml` |
| PostgreSQL + pgvector | `pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8` | Docker Hub tag list, updated 2026-10-31 |
| DBOS Transact (bake-off and plan B only, ADR-0001) | `dbos>=3.4,<4` | PyPI 3.4.0, MIT, Python ≥ 3.10; needs `psycopg[binary]>=3.1`, `sqlalchemy[asyncio]>=2.0.43` |
| psycopg | `psycopg[binary,pool]>=3.2,<4` | `langgraph-checkpoint-postgres` 3.2.0 requires ≥ 3.2; DBOS ≥ 3.1 |
| python-telegram-bot | `python-telegram-bot>=22.8,<23`, core only, no extras (M2a-D1) | PyPI 22.8 (Bot API 10.0); Telegram Bot API 10.3 (2026-08-24) |
| aiohttp | `>=3.14,<4` | ARGUS v4 Appendix B (3.14.5, checked 2026-10-18) |
| anthropic / openai / httpx / pydantic | `>=1,<2` / `>=2.44,<3` / `>=0.27,<0.29` / `>=2.7` | `pyproject.toml` (the engines port; 65 tests green) |
| Phoenix, MLflow, OpenTelemetry (M8) | images pinned by index digest in `compose.obs.yaml`; `opentelemetry-sdk` and the OTLP common encoder pinned in `pyproject.toml` | tags, release dates and the two-week rule: `docs/notes/M8-evidence/versions_2026-11-26.md` |
| LangGraph (bake-off prototype only) | `langgraph>=1.2.19,<2`, `langgraph-checkpoint-postgres>=3.2,<4` | PyPI 1.2.19 / 3.2.0 (2026-10-14) |

## Open items

These are decided by measurement (CONSENSUS §6), not by this document:

- ADR-0001 (owner-accepted 2026-11-02): `decide() = undecided` (DBOS fails c6, LangGraph fails c1 and c2); the in-house reconciler is plan A, DBOS with owner-addressed queues plan B. Accepted in full only after `prototypes/bakeoff/results/reconciler.json` passes 1-9 and 11 (plus the lease-kill c6 scenario) at time_scale 1.0; the owner has signed off.
- ADR-0002 (deferred by the owner 2026-11-03): boot mode. Open: the two reboot measurements are not done; the owner decided not to reboot during the build.
- ADR-0003 (accepted 2026-11-02): artifact primary copies. CAS on an ext4 named volume (contract-size run, 3 repetitions: 6.9x blobs, 6.2x small files vs NTFS); NTFS for the published workspace and exports, not CAS primary copies. Open: blob backup of `dsa_cas`.
- ADR-0004 (accepted 2026-11-02): host services from containers. `host.docker.internal` works for Noetrix (with `host.docker.internal` in its `security.allowed_hosts`), ARGUS and FreeLLMAPI. `volume-subpath` works.
- ADR-0005 (proposed): SSE through the tunnel. Android run passed rules 1-3 on 2026-11-03. Open: the iOS and Desktop runs.
- ADR-0006 (proposed): WSL2 memory budget. Idle, postgres and noetrix are measured once each, across two sessions (963c423, 7f60852). Open: same-session repeats, the kernel-load reading, and the Noetrix reserve `R` (the owner picks it).
- ADR-0007 (proposed): language policy. Python/R/Rmd/Jupyter for the DS crew; Rust only where it has no negative trade-off (candidates: a Tauri desktop shell, `sandboxd`, profiled hot paths). From M1, every frozen contract also ships a JSON Schema and golden JSON fixtures, so a component can be reimplemented without changing its callers.
- ADR-0012 (accepted 2026-11-10): the MacBook as a dev and test host (arm64), never production; 30 GiB DSA allocation. Open: the owner's decisions 4–11 and phase 0 (runbook, bare repo, first hermetic run).
- M8: Monte Carlo vs plain critical path for ETA. Both are stored from each run's first estimate; the ADR follows from `v_eta_runs` once enough runs have settled, numbered the next free number then.
- M8: the suite-success margin of CONSENSUS D18 (paired lower bound above −0.02) is below run-to-run noise at the suites' sizes. It stays as written; a noise-sized margin changes D18 and needs an ADR before the second release (M8 §13 Q7).
- Deviations from CONSENSUS for an ADR, not decided here: D12's priors from Noetrix `/stats` and ARGUS stage timings are named adapters that return nothing, and D12's tokens/s floor applies on a prior basis only (M8-D7, M8-D9); D9's "computation wins on data after a pipeline-suspect check" leaves every `data` conflict open, since no join or unit check exists (M6-D48); the librarian's `memory.episode` summary is never called, so every episode is structured-only (M6-D43). A T2 plan whose planner wrote a `json` param (its claims) always opens a manual plan gate: ruled as outside D8's "auto-approved within policy", so no ADR, but a reviewer should confirm.
- M0 facts this TRD depends on: Docker Engine ≥ 26 for `volume-subpath`: verified (29.9.2); DBOS signatures (`SetWorkflowID`, queue registration, `recv`, `send`, `cancel_workflow`): exercised by the M0 prototype within the pinned range (Pinned versions), and relevant only if plan B is invoked (ADR-0001).
