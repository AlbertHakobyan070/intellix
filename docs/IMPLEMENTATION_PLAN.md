# Implementation plan: M0–M10

> **Scope (2026-11-28, [ADR-0019](adr/0019-checkpoint-c1-portfolio-pause.md)):** the build stops at checkpoint C1, then pauses. M9 breadth and most of M10 are deferred; the ADR lists each deferred item and what reopens it. The sections below stay as the record of the full plan.
> **Sources:** decisions in [`debate/CONSENSUS.md`](debate/CONSENSUS.md) (wins on conflict), design in [`TRD.md`](TRD.md), requirements in [`PRD.md`](PRD.md). How to run each session (kickoff prompts, definition of done) is in [`blueprints/SESSION_RUNBOOK.md`](blueprints/SESSION_RUNBOOK.md).
> **Topic docs, linked rather than repeated:** [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md), [`CONSOLE_UX_BRIEF.md`](CONSOLE_UX_BRIEF.md), [`TELEGRAM_PC_LINK.md`](TELEGRAM_PC_LINK.md), [`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md), [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md), `COOKBOOKS.md`, `EVALUATION.md`.
> **Starting point (before M0):** the engines layer exists (`src/ds_agents/`, ported from ARGUS) with the final role catalogue of CONSENSUS §3 and **65 hermetic tests green**. Nothing else is built.

## How this plan is used

- **One milestone per fresh Claude Code session** (Opus 5.5, ultracode), on branch `milestone/M<n>`. Each session runs, in order:
  1. `build-milestone {milestone: "M<n>", max_fix_rounds: 2}`
  2. `review-milestone {milestone: "M<n>", base: "main"}` (`max_rounds: 6` in M10)
  3. the owner runs the live acceptance table
  4. one local commit, then `docs/notes/M<n>.md`

  `cookbook-factory {ids: [...]}` or `{area: "..."}` builds content in M4, M5 and M9. `adr-panel {question, evidence: [...], number: "NNNN"}` settles any question a spike leaves open.
- **Contracts first.** The Scope phase writes `docs/contracts/M<n>.md` before any code: pydantic models, SQL, HTTP routes, event kinds and CLI commands that the milestone freezes. Later milestones may add to a frozen contract but never change it without an ADR.
- **Work packages.**
  - The `kind` is one of `backend | infra | frontend | content | tests`. It selects the implementer and reviewer in `build-milestone`:

    | Kind | Implementer | Reviewer |
    |---|---|---|
    | infra | dsa-implementer | dsa-security-auditor |
    | content | dsa-implementer | dsa-ds-methodologist |
    | frontend | dsa-ui-builder | dsa-reviewer |
    | tests | dsa-test-engineer | dsa-reviewer |
    | backend | dsa-implementer | dsa-reviewer |

  - Owned paths are **disjoint within a milestone**. Across milestones a later WP may own a file an earlier one created.
  - New migration files are numbered per track as [`blueprints/SCHEDULE.md`](blueprints/SCHEDULE.md) A3 allots them, so WPs never collide.
- **Live checks** run on the owner's PC (and in Telegram) and need the owner's hands where marked 🖐.
- **Subagents** (`.claude/agents/`): `dsa-architect` (contracts, ADRs, scoping), `dsa-implementer`, `dsa-test-engineer`, `dsa-reviewer`, `dsa-ds-methodologist`, `dsa-security-auditor`, `dsa-ui-builder`, `dsa-docs-keeper` (milestone notes, TRD sync).
- **Delivery schedule (2026-11-03 to 11-13):** [`blueprints/SCHEDULE.md`](blueprints/SCHEDULE.md) runs M1-M7 as parallel tracks, each gated by a contract freeze. Its amendments (the split pieces M2a/b, M3a/b and M4a/b, the early M6a and M7a fronts, the migration ranges) apply on top of the milestone sections below.
- **Status column** (set at checkpoint C1, [ADR-0019](adr/0019-checkpoint-c1-portfolio-pause.md) item 4). Each work-package row ends with one value: `done` (built and merged, acceptance met), `done at C1` (built during the C1 push and merged), `deferred (ADR-0019)` (in the ADR's Deferred table; the row stays as the record), `open (C1)` (part of C1 and not finished) or `unverified` (no evidence either way, or not built and not named by the ADR, so the status waits for a decision). `done` does not mean that every live check was run on the PC; the live results are in `docs/notes/DECISIONS.md`.

## Source tree and ownership map

This is the target layout; each path is owned by the WP that creates it.

```text
src/ds_agents/
  config.py llm.py engines/                 existing (engines port); M1-6 owns config.py, M3-8 the Anthropic driver
  cli.py                                    M0-1 → extended by the WP that adds a command (one command module each: cli_*.py)
  db/        pool.py migrate.py migrations/*.sql            M1-1 (+ numbered files per later WP)
  plan/      ir.py canonical.py conditions.py               M1-2
             cookbooks.py tables.py skills.py               M3-1 (tables extended in M5-3)
             compiler.py validator.py                       M3-2
  artifacts/ store.py cas.py registry.py                    M1-3;  publisher.py preview.py → M4-5 / M7-6
  budget/    pg_ledger.py reservation.py                    M1-4
  events/    append.py kinds.py listen.py mirror.py         M1-5
  engine/    substrate.py                                   M1-7;  substrate_reconciler.py → M2-4 / M3-7 (ADR-0001)
             commands.py lifecycle.py                       M2-3
             schedule.py state.py actions.py                M3-3
             runtime.py protocol.py                         M3-4
             journal.py replay.py fork.py                   M3-5
             gates.py questions.py                          M3-6
  tools/     registry.py                                    M3-4;  sandbox_tools.py → M4-5; data_tools.py → M5-7/M6-4
  agents/    intake.py                                      M2-5;  planner.py critic.py reporter.py analyst.py data_engineer.py → M5; researcher.py → M6-1
             charters/*.md                                  M5-1 (intake charter M2-5)
  checks/    runner.py registry.py                          M5-2
  knowledge/ router.py evidence.py credibility.py           M6-1 / M6-2;  noetrix.py → M6-3; light_web.py → M6-4; argus_client.py → M6-5
  policy/    data_policy.py levels.py                       M4-6
  sandboxd/  app.py docker_ops.py admission.py egress.py images.py   M4-1 / M4-4
  kernel_agent/ app.py notebook.py                          M4-2
  services/  profiler.py                                    M4-7;  librarian.py → M6-7;  mlflow_mirror.py → M8-4
  gateway/   app.py handlers.py inbox.py                    M2-1;  cards.py outbox_consumer.py → M2-2;  gate_cards.py → M3-6
  api/       server.py auth.py render.py                    M7-1;  routes/*.py → M7-2;  sse.py → M7-3;  static/ → M7-4/M7-5
             uploads.py → M7-6;  studio.py → M7-9;  static/studio/scene,vendor → M7-10;  static/studio/ui, views/studio.js → M7-11
  studio/    models.py projector.py service.py              M7-8 (Agent Studio presence)
  health/    heartbeats.py doctor.py                        M2-6
  eta/       model.py montecarlo.py calibration.py          M8-1
  obs/       otel.py                                        M8-3
  bench/     …                                              M8-5 (per EVALUATION.md)
config/agents/*.yaml                                        M5-1
images/core images/ds-py images/egress …                   M1-8 / M4-3 / M4-4 / M9
compose.yaml compose.obs.yaml                               M1-8 (extended by M2-7, M4-1, M7-7, M8-3)
cookbooks/ skills/                                          content WPs (cookbook-factory; format by COOKBOOKS.md)
prototypes/                                                 M0 only (never imported by src/)
tests/<area>/…                                              owned by the WP of the area
```

---

## M0 — Foundations, spikes and the D1 bake-off

**Goal:** measure, don't build. Produce the platform facts and the run-substrate decision (ADR-0001…0006) on the owner's PC.

**Frozen contracts (`docs/contracts/M0.md`):**

- **The bake-off plan** `prototypes/bakeoff/plan.yaml`, seven steps:
  - `s1` profile (1 min, fake)
  - `s2` research (15 min, fake external call)
  - `s3` clean (after s1)
  - `s4` a branch-A `approve_l3` gate
  - `s5` model (after s3)
  - `s6` report (after s4 and s5)
  - `s7` publish (L3, outbox)
- **The fake harness API:** a fake LLM and tool driver with scripted latencies and call counters; a kill -9 injector at named journal points; a ledger double-charge detector; an artifact digest comparator.
- **Result schema** `prototypes/bakeoff/results/<proto>.json`: criteria 1–11 → pass, fail or n/a with evidence, plus LOC (counted by `scripts/loc.py`).
- **Spike report template** for ADR-0002…0006: question, method, measurements, decision.

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M0-1 | Repo skeleton: `dsa` CLI stub (`dsa doctor`), compose with Postgres only, CI (pytest + ruff), `.env.example` names | infra | `src/ds_agents/cli.py`, `compose.yaml`, `.github/workflows/ci.yml`, `.env.example` | — | `tests/test_cli_doctor.py`; the 65 existing tests green | `docker compose up postgres` healthy on the PC | done |
| M0-2 | Bake-off harness and plan | tests | `prototypes/bakeoff/harness/**`, `prototypes/bakeoff/plan.yaml`, `scripts/loc.py` | M0-1 | self-tests of the harness (fake latencies, kill points, digest comparator) | — | done |
| M0-3 | Prototype C (DBOS 3.4.x) | backend | `prototypes/bakeoff/proto_dbos/**` | M0-2 | criteria 1–11 scripted; results JSON | run on the PC, including kill -9 and a 24 h durable timeout (criterion 7, timer shortened by a documented clock fake plus one real overnight run) | done |
| M0-4 | Prototype A (LangGraph 1.2.19 kernel; gates as data; `durability="sync"`) | backend | `prototypes/bakeoff/proto_langgraph/**` | M0-2 | criteria 1–6 scripted; results JSON | run on the PC | done |
| M0-5 | Platform spikes: Docker disk image under `A:\DS_Agents\runtime` vs a WSL2 Docker Engine distro and unattended reboot (ADR-0002); commit throughput ext4 CAS vs NTFS, 1 GB Parquet plus 10k small files (ADR-0003); reaching Noetrix, ARGUS and FreeLLMAPI from containers and Noetrix `allowed_hosts` (ADR-0004); WSL2 memory with Noetrix running (ADR-0006); Docker Engine ≥ 26 `volume-subpath` | infra | `scripts/spikes/**`, `docs/notes/M0-spikes/**` | M0-1 | scripts are idempotent and print a results table | 🖐 reboot, Docker settings; measured tables recorded | done |
| M0-6 | Tunnel + SSE spike: a minimal aiohttp SSE endpoint and a `fetch`-stream page behind a named Cloudflare tunnel (ADR-0005) | infra | `prototypes/sse_tunnel/**` | M0-1 | local SSE test (reconnect with `Last-Event-ID`) | 🖐 iOS, Android and Desktop Telegram WebViews: stream ≥ 10 min, background and foreground, reconnect | done |
| M0-7 | ADRs 0001–0006 (docs; kind `backend` so `dsa-reviewer` checks bake-off honesty) | backend | `docs/adr/0001-*.md` … `0006-*.md` | M0-3…M0-6 | each ADR has context, decision, consequences and alternatives, and cites a results file | owner reads and accepts | done |

- **Parallel tracks:** M0-3 ∥ M0-4 (after M0-2); M0-5 ∥ M0-6 ∥ the bake-off.
- **Exit criteria:**
  - ADR-0001…0006 accepted.
  - The bake-off rule applied verbatim (CONSENSUS D1): DBOS wins if it passes; LangGraph only with all six and ≤ 25% more code; the in-house reconciler if neither passes 3 and 6.
  - Prototypes stay under `prototypes/`, never imported by `src/`.
- **Status:** `docs/notes/M0.md` records which criteria are met and the status of each ADR. The bake-off returned `undecided`, so ADR-0001 amends the bake-off rule above.
- **Gate before M2:** the reconciler re-run (ADR-0001 Follow-ups 1–2). Build `prototypes/bakeoff/proto_reconciler/`, run it on the PC at `time_scale` 1.0 (test 7 with a real 24 h gate timeout), and commit a passing `prototypes/bakeoff/results/reconciler.json`: tests 1–9 and 11, plus the lease-kill scenario.
- **Risks:**
  - The owner's hands are needed (phones, reboot): batch those asks in one sitting.
  - DBOS criteria 9 (fork) and 11 (cross-process recovery) may fail. Our fork does not depend on DBOS fork, and Stage 1 has one executor, so failing them does not disqualify DBOS; ADR-0001 records the gap.
- **Subagents:** architect (contracts, ADRs; `adr-panel {question: "Run substrate for DS Agents", evidence: ["prototypes/bakeoff/results/dbos.json", "prototypes/bakeoff/results/langgraph.json", "docs/notes/M0.md"], number: "0001"}` if not clear-cut), implementers (prototypes), test engineer (harness), reviewer (bake-off honesty: same plan, same fakes, no special-casing), docs keeper.

## M1 — Roles, schema and contracts

**Goal:** build the persistent spine and freeze the core contracts. The role catalogue is already final; this milestone keeps its tests green and adds the database, IR, artifacts, ledger, events and substrate interface.

**Frozen contracts (`docs/contracts/M1.md`)**, each with a JSON Schema generated from its pydantic model and golden JSON fixtures for canonical digests and the condition grammar (ADR-0007: contracts stay language-neutral):

- the SQL DDL of [TRD §Database schema](TRD.md#database-schema);
- the Plan IR models, canonicalisation and digest rules ([TRD §Plan IR](TRD.md#plan-ir)), including the condition-grammar EBNF;
- the `ArtifactStore` protocol and alias/identity rules;
- the `RunSubstrate` protocol as chosen by ADR-0001;
- the ledger kinds ([TRD §Budgets](TRD.md#budgets));
- event kinds v1 ([TRD §Events](TRD.md#events));
- the `Paths` properties ([TRD §Storage layout](TRD.md#storage-layout)).

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M1-1 | DB package, migrations 0001–0009 (core tables, roles and grants, `append_event`, NOTIFY triggers), `dsa db migrate` | backend | `src/ds_agents/db/**`, `src/ds_agents/cli_db.py`, `tests/db/**` | — | migrate an empty DB; checksum mismatch fails; 50 concurrent `append_event` → gapless seq; `confirm_l4` CHECKs reject auto approval; `step_one_live` rejects a second live attempt | `docker compose run migrate` on the PC | done |
| M1-2 | Plan IR models, RFC 8785 canonical JSON, digest, condition grammar → AST | backend | `src/ds_agents/plan/ir.py`, `canonical.py`, `conditions.py`, `tests/plan/test_ir.py`, `test_canonical.py`, `test_conditions.py` | — | RFC 8785 test vectors; digest excludes run id, revision and reason; grammar rejects anything outside `path op literal`; property `parse(render(ast)) == ast` | — | done |
| M1-3 | ArtifactStore (LocalStore), CAS layout, registry (alias ↔ sha256), lake registration; S3Store interface only | backend | `src/ds_agents/artifacts/store.py`, `cas.py`, `registry.py`, `tests/artifacts/**` | M1-1 | write-once; the same bytes under two aliases share one blob; `art://<p>/sha256/<hex>` resolves; atomic temp + rename; refuses synced-folder paths | — | done |
| M1-4 | `PgLedger` (the `RunLedger` interface, persisted) and the reservation algorithm | backend | `src/ds_agents/budget/**`, `tests/budget/**` | M1-1 | property test: concurrent reservations never exceed step, run or day caps; reserve → commit → release arithmetic; 80% warning event; `BudgetExceeded` | — | done |
| M1-5 | Events library (append, kind registry, listener with a safety poll, JSONL mirror) and the `CallRecord` observer → `llm.call` event plus ledger commit | backend | `src/ds_agents/events/**`, `tests/events/**` | M1-1, M1-4 | unknown kind rejected; observer failure never breaks a call; NOTIFY loss covered by the poll | — | done |
| M1-6 | `config.Paths` aligned with TRD §Storage layout | backend | `src/ds_agents/config.py`, `tests/test_config_paths.py` | — | host and container views; no `A:` literal outside the default (lint test across `src/`) | — | done |
| M1-7 | `RunSubstrate` protocol, contract test suite (parametrised by implementation), skeleton of the reconciler adapter chosen by ADR-0001 (launch, `durable_call` with the provider or tool call outside any transaction, item 4) | backend | `src/ds_agents/engine/substrate.py`, `src/ds_agents/engine/substrate_reconciler.py`, `tests/engine/test_substrate_contract.py` | M1-1 | contract suite: idempotent `start_step` by id; `durable_call` returns the recorded result on a second invocation | — | done |
| M1-8 | `dsa/core` image, compose `postgres` + `migrate` | infra | `images/core/**`, `compose.yaml` | M1-1 | image builds; non-root; `dsa --version` | `docker compose up migrate` → exit 0 on the PC | done |

- **Parallel tracks:** M1-2 ∥ M1-6 ∥ M1-1, then M1-3 ∥ M1-4 ∥ M1-7, then M1-5 and M1-8.
- **Exit criteria:** contracts frozen; the existing suite + new tests green; migrations apply on the PC; digest vectors pass.
- **Risks:**
  - DDL churn → migrations are append-only, and a change after freeze needs an ADR.
  - JCS float edge cases → IR floats must be finite and are rounded to 6 decimals before canonicalisation (documented in the contract).
- **Subagents:** architect, implementers, test engineer (property and concurrency tests), reviewer, docs keeper.

## M2 — Run lifecycle core

**Goal:** chat in and out, end to end; runs, commands, outbox and events on the chosen substrate; the T0 path; crash and sleep safety.

**Entry condition:** a passing `prototypes/bakeoff/results/reconciler.json`, the confirming re-run of ADR-0001 (see the M0 gate; ADR-0001 Consequences: M2 waits on it). If it fails, ADR-0001 re-opens with `adr-panel` and plan B.

**Frozen contracts (`docs/contracts/M2.md`):** command kinds and payloads; outbox kinds; `tg_messages`; card formats (progress, problem, result-T0); gateway commands `/start /help /ask /status /whoami /cancel /continue /runs`; heartbeat protocol; resource classes and their slot counts; the run-substrate items of ADR-0001 Follow-up 5 (`core.runs.driver_epoch`, `Fenced`, journal `issued`/`ok` states, events `run.fenced`, `call.reissued_uncommitted`, `step.queued`).

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M2-1 | Gateway: PTB 22.8 long polling, allow-list, leave groups, commands → `commands` rows, attachments ≤ 20 MB → inbox (port ARGUS `bot/common.py` patterns) | backend | `src/ds_agents/gateway/app.py`, `handlers.py`, `inbox.py`, `tests/gateway/test_handlers.py` | — | fake updates: other users dropped; group join → leave; callback `dedupe_key`; 25 MB file refused with guidance | 🖐 `/whoami`, `/start` in Telegram | done |
| M2-2 | Cards and outbox consumer: progress card throttled ≥ 3 s, edited only when its render sha changes; ≤ 4,096 chars; `RetryAfter` deferral (port ARGUS `bot/progress.py`) | backend | `src/ds_agents/gateway/cards.py`, `outbox_consumer.py`, `tests/gateway/test_cards.py` | M2-1 | edit coalescing; render-sha skip; flood-limit deferral never blocks other chats | progress card updates live | done |
| M2-3 | Command pump and run lifecycle (create run, status transitions, drain, continue) | backend | `src/ds_agents/engine/commands.py`, `lifecycle.py`, `tests/engine/test_commands.py` | — | dedupe; idempotent pump; drain finishes the current call and keeps state; continue resumes | — | done |
| M2-4 | Substrate integration for runs on the reconciler (ADR-0001 items 1–4, 7, 9, 10): advisory-lock run lease plus `driver_epoch` fence (`Fenced`, `run.fenced`); three-phase `durable_call` with journal states `issued` and `ok`; global resource-class slots for all four classes (`interactive`, `batch`, `gpu`, `argus`) in one code path, with ADR-0001 item 9's global capacities rather than M1's per-run `DEFAULT_CAPACITY`, recorded per lease session, a slot held only while its attempt is `running` (`step.queued` while waiting; DECISIONS L-31); recovery by re-drive from rows; drive identity `worker@host:pid:epoch`; a step attempt as an asyncio task executing a one-step plan | backend | `src/ds_agents/engine/substrate_reconciler.py`, `tests/engine/test_substrate_runs.py`; from M1-7 under SCHEDULE rule 6, `tests/engine/test_substrate_contract.py` and `tests/engine/support.py`, to remove the strict xfails of contract cases 9 and 11 | M2-3 | kill -9 mid-step → `ok` calls come back from the journal and only `issued` calls are re-issued, with `call.reissued_uncommitted`; two orchestrator processes never drive one run (bake-off tests 3, 6 and 11, plus ADR-0001's lease-kill scenario, as regression) | kill the orchestrator container mid-T0 → answer still arrives | done |
| M2-5 | T0 path: `intake.classify` → `chat.answer` (grounded in `hybrid+noetrix`), route label, intake charter | backend | `src/ds_agents/agents/intake.py`, `src/ds_agents/agents/charters/intake.md`, `tests/agents/test_intake.py` | M2-3, M2-4 | fake drivers: tiers from signals; owner flags override; degraded classify → rules; route label always present | 🖐 10 T0 questions: p90 ≤ 30 s | done |
| M2-6 | Heartbeats, `/status`, `dsa doctor` (Docker, WSL memory, volumes, Noetrix, ARGUS, providers, clock) | backend | `src/ds_agents/health/**`, `src/ds_agents/cli_doctor.py`, `tests/health/**` | — | stale heartbeat → component down; doctor exits non-zero with named causes | `/status` in Telegram | done |
| M2-7 | Compose services `gateway` + `orchestrator`, per-service env (`dsa secrets split`), healthchecks | infra | `compose.yaml`, `src/ds_agents/cli_secrets.py`, `tests/test_secrets_split.py` | M2-1, M2-4 | each service receives only its variables; no secret in `docker inspect` of another service | `docker compose up -d` green | done |

- **Parallel tracks:** M2-1 ∥ M2-3 ∥ M2-6, then M2-2 ∥ M2-4, then M2-5, then M2-7.
- **Exit criteria** (live, in Telegram):
  - T0 answers with route labels;
  - `/status`;
  - cancel and continue on a fake long step;
  - kill -9 of the orchestrator mid-step resumes;
  - 🖐 the PC sleeps 10 min and the run resumes;
  - `review-milestone` verdict **ship**.
- **Risks:**
  - PTB lags the Bot API: use core methods only.
  - Telegram flood limits: edit coalescing.
  - DBOS executor id after a container rename (plan B only, ADR-0001): pin it via env.
  - A lost lease connection: libpq keepalives, a `statement_timeout` and a 5 s probe; on failure the driver cancels its in-flight tasks, retries the probe twice, then exits (`os._exit`) and the container restarts (ADR-0001 item 1).
  - Session advisory locks do not work through a transaction-pooling pgbouncer: direct or session-pooled connections only (ADR-0001 item 1; a D19 Stage 3 constraint).
  - A crash or lease loss between a call and its commit: the next driver re-issues the `issued` call with `call.reissued_uncommitted`, so a possible provider-side double charge shows in the budget; the ledger is charged once (ADR-0001 item 4).
- **Subagents:** implementers, test engineer (crash and sleep), reviewer, security auditor (allow-list, secrets split), docs keeper.

## M3 — Plan IR, compiler, scheduler, step runtime, journal, gates

**Goal:** the deterministic core. Cookbooks compile into digested plans; `schedule()` runs them with branch-local gates; agent steps run the JSON-action tool loop with an append-only history; replay and fork work.

**Frozen contracts (`docs/contracts/M3.md`):**

- cookbook front-matter schema `contracts/cookbook.v1.json` (aligned with `COOKBOOKS.md`) and CSV table semantics;
- `PlannerSelection`, `Classification`, `MethodChoice`;
- validator codes V001–V016;
- `RunState` and `Action`;
- the JSON action protocol (`Act`, `Submit`) and tool-grant checks;
- journal and replay semantics;
- gate and question payloads;
- the gate and question card formats;
- `dsa plan compile` and `dsa replay`.

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M3-1 | Cookbook, skill and table loader (Markdown front matter, CSV first-match with a wildcard default row, digests) | backend | `src/ds_agents/plan/cookbooks.py`, `tables.py`, `skills.py`, `tests/plan/test_loader.py`, `tests/fixtures/cookbooks/**` | — | malformed front matter rejected with line numbers; a table without a default row rejected; digest changes on any byte | — | done |
| M3-2 | Compiler (stages 0–9) and validator (V001–V016); `dsa plan compile` | backend | `src/ds_agents/plan/compiler.py`, `validator.py`, `src/ds_agents/cli_plan.py`, `tests/plan/test_compiler.py`, `test_validator.py`, `test_determinism.py` | M3-1 | one test per V-code; the plan-determinism gate (100%); T1 compiles with no LLM call (fake driver counts 0) | — | done |
| M3-3 | `schedule()` (pure), `RunState`, actions | backend | `src/ds_agents/engine/schedule.py`, `state.py`, `actions.py`, `tests/engine/test_schedule_props.py` | — | Hypothesis: determinism; dependencies respected; at most one live attempt per step; capacity; a gate on A never delays B; termination; fixpoint | — | done |
| M3-4 | Step runtime: JSON-action loop over `ds_agents.llm`, tool registry and grant checks, `util.digest_output` > 2k tokens, continuation at the context budget, budgets per call | backend | `src/ds_agents/engine/runtime.py`, `protocol.py`, `src/ds_agents/tools/registry.py`, `tests/engine/test_runtime.py`; the facade's input side and its `local_only` guards (M3a-D32; DECISIONS L-34): `src/ds_agents/llm.py`, `src/ds_agents/engines/noetrix_client.py`, `engines/grounding.py`, `engines/drivers/noetrix.py`, `tests/test_noetrix_and_ledger.py`, `tests/test_llm_facade.py`, `tests/test_llm_local_only.py` | M3-3 | history prefix never mutated (byte-compare across turns); an ungranted tool is never executed; a digested result keeps the full output in the CAS; budget exhaustion → `on_exhausted` | — | done |
| M3-5 | Journal, `replay --audit`, fork | backend | `src/ds_agents/engine/journal.py`, `replay.py`, `fork.py`, `src/ds_agents/cli_replay.py`, `tests/engine/test_replay.py` | M3-4 | replay of a recorded fixture run → identical artifact digests; a changed prompt → divergence naming step and call; fork reuses upstream sha256s without copying | — | done |
| M3-6 | Gates and questions (lifecycle, payload-sha binding, defaults, L4 owner-only), gate and question cards | backend | `src/ds_agents/engine/gates.py`, `questions.py`, `src/ds_agents/gateway/gate_cards.py`, `tests/engine/test_gates.py` | M3-3 | a stale `payload_sha256` → conflict; L4 never auto-approved (DB CHECK and code); timeout → default + event; branch-local blocking with the substrate | 🖐 approve, edit and reject a plan gate in Telegram | done |
| M3-7 | Substrate completion on the reconciler (ADR-0001 items 3, 5, 6, 8, plus item 9's gate wait and per-run slot counts as amended 2026-11-03, DECISIONS L-31): one driver loop per leased run, re-running `schedule()` on every completion, gate decision, replan or cancel; gates as rows with a database-clock `deadline_at`, awaited under `NOTIFY gates` or the earliest deadline; the L3+ outbox claim and its dedupe key in one fenced transaction (at most once); cancel at call boundaries and before every fenced write; carry-over across revisions | backend | `src/ds_agents/engine/substrate_reconciler.py`, `tests/engine/test_substrate_dag.py`; from M2-4 under SCHEDULE rule 6, `tests/engine/test_substrate_contract.py` and `tests/engine/support.py`, for contract case 10 and the gate helpers | M3-3, M3-6 | bake-off tests 1–6, plus 7 and 11 in ADR-0001's substrate-neutral form and its lease-kill scenario, as the permanent regression suite | 7-step fake plan on the PC with kill -9 at random points; test 7 with a real 24 h gate timeout (ADR-0001) | done |
| M3-8 | Anthropic driver: raw content-block pass-through (append-only history with thinking blocks) | backend | `src/ds_agents/engines/drivers/anthropic_native.py`, `tests/test_anthropic_driver.py` | — | blocks round-trip unchanged; the existing driver tests stay green | — | done |

- **Parallel tracks:** M3-1 ∥ M3-3 ∥ M3-8, then M3-2 ∥ M3-4, then M3-5 ∥ M3-6, then M3-7.
- **Exit criteria:**
  - a fixture 7-step plan compiled from fixture cookbooks runs to completion with gates, replay and fork;
  - plan determinism 100%;
  - the property suite is green;
  - the live gate flow works in Telegram.
- **Risks:**
  - Ownership clash between the compiler and the loader → the M3-1/M3-2 split is fixed in the contracts.
  - DBOS deterministic-start rule violated by parallel tool calls (plan B only, ADR-0001) → sort call ids; a test asserts the order.
  - We own durable timers, recovery and the driver loop (ADR-0001 Consequences) → tests 7 and 11 and the lease-kill scenario run on every change to `substrate_reconciler.py`: fake-clock versions in CI, the real 24 h leg before each milestone sign-off.
  - JSON-action protocol quality on weak free-proxy models → the facade's nudge-retry, plus the `claude-max` profile for agent steps.
- **Subagents:** architect, implementers, test engineer (properties, crash points), reviewer (engine dimension), docs keeper.

## M4 — Sandbox and T1

**Goal:** hardened per-project kernels behind `sandboxd`, the data-policy filter, and T1 tasks usable from Telegram.

**Frozen contracts (`docs/contracts/M4.md`):** the `sandboxd` REST API; the kernel-agent API; profiles; hardening flags; the egress grant API; the `pii.scan`/`pii.mask` kernel helpers; the data-policy filter rules ([TRD §Data policy](TRD.md#data-policy)); artifact commit and publish rules.

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M4-1 | `sandboxd`: REST API, docker ops with fixed profiles, per-project internal networks, admission control, idle reaper, OOM retry hint | infra | `src/ds_agents/sandboxd/app.py`, `docker_ops.py`, `admission.py`, `tests/sandboxd/**`, `compose.yaml` (the `sandboxd` and `egress` services; M4-4 supplies the egress image) | — | unknown option rejected; idempotent create; admission evicts idle before queueing; the reaper stops at 20 min (fake clock) | kernels start on the PC; `docker inspect` matches the hardening list | done |
| M4-2 | Kernel agent (`jupyter_client`), notebook journaling with step metadata | backend | `src/ds_agents/kernel_agent/**`, `tests/kernel_agent/**` | — | execute → nbformat outputs; truncation; the notebook re-executes to the same outputs for a seeded cell | — | done |
| M4-3 | `ds-py` image + lockfile, `dsa images build`, digest recording | infra | `images/ds-py/**`, `src/ds_agents/cli_images.py` | M4-2 | non-root; no compilers or network tools needed at runtime; digest in the build output | build on the PC (time recorded) | done |
| M4-4 | Egress proxy (Squid) and grants | infra | `images/egress/**`, `src/ds_agents/sandboxd/egress.py`, `tests/sandboxd/test_egress.py` | M4-1 | no grant → blocked; granted host → OK; other host → blocked; TTL revokes; every request logged as an event | 🖐 a granted download from a kernel on the PC | done |
| M4-5 | Sandbox tools, artifact commit (hash → CAS or lake), notebook and figure publishing to the workspace | backend | `src/ds_agents/tools/sandbox_tools.py`, `src/ds_agents/artifacts/publisher.py`, `tests/tools/test_sandbox_tools.py` | M4-1 | outputs registered with lineage (cells, image digest, seed); publish is atomic and write-once | published files appear under `workspace\projects\…` | done |
| M4-6 | Data-policy filter and in-kernel PII helpers | backend | `src/ds_agents/policy/**`, `images/ds-py/pii/**`, `tests/policy/**` | M4-2 | planted PII masked; `redacted` gives no sample rows; `local_only` makes no cloud driver call (fake drivers count calls); no masked value in any journaled request body | — | done |
| M4-7 | Profiler service (`DataProfile`, outcome-blind before the lock) and T1 wiring; cookbooks `viz.chart`, `stats.hypothesis_test`, `math.derive_verify` | content | `src/ds_agents/services/profiler.py`, `tests/services/test_profiler.py`, plus the cookbook-factory outputs for those three ids | M4-5, M4-6 | profile cached by input sha; no outcome-by-arm statistics for confirmatory tasks; goldens pass | 🖐 three T1 tasks in Telegram, p90 ≤ 5 min | done |
| M4-8 | Security red-team suite v1 | tests | `tests/security/**` | M4-1, M4-4 | escape attempts fail: network, Docker socket, host mounts, capabilities, `/proc` tricks, fork bomb (pids), memory bomb (OOM → event) | run on the PC | done |

- **Workflows:** `build-milestone {milestone: "M4"}`. Content: `cookbook-factory {ids: ["viz.chart", "stats.hypothesis_test", "math.derive_verify"]}` after the format fix noted above. `review-milestone {milestone: "M4"}`.
- **Parallel tracks:** M4-1 ∥ M4-2 ∥ M4-6, then M4-3 ∥ M4-4 ∥ M4-5, then M4-7 ∥ M4-8.
- **Added 2026-11-10 (the lead, M4a Revision 12):** egress stays cut for M4. Squid 6.14 looks a granted name up separately
  for the `dst` check and for the connect, so a DNS answer that changes between them reaches an unchecked address
  (`docs/notes/M4a.md`). Before kernels get egress, the first milestone that needs it adds a filtering resolver (Unbound
  `private-address:`) or a firewall in the egress container that drops the `to_blocked` ranges, as a contract change, and
  A7's rebinding row must pass live.
- **Exit criteria:** T1 usable; the red-team suite green; the security auditor signs off every infra WP; live checks recorded.
- **Risks:**
  - `volume-subpath` works on the Engine measured in M0 (ADR-0004) → per-project volumes only on an Engine without it.
  - Image size and build time → layered `ds-py` / `ds-py-ml` split; build once, pin the digest.
  - WSL memory → admission control limits from ADR-0006.

## M5 — Agents, checks, critic, decision tables, first 8 cookbooks (T2)

**Goal:** T2 workflows with methodological guarantees: the charters of the seven agents, the checks library, the three-pass critic, decision tables with `MethodChoice`, the pre-registration lock, and eight cookbooks.

**Frozen contracts (`docs/contracts/M5.md`):** agent tool profiles (`config/agents/*.yaml`); the check registry ids and `on_fail` semantics; critic verdict schema; the `numbers_traced` and `citations_resolve` checks; report artifact kinds; pre-registration lock and `plan.deviation` flow.

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M5-1 | Charters, desks and tool profiles for seven agents | content | `src/ds_agents/agents/charters/*.md` (except intake), `config/agents/*.yaml`, `tests/agents/test_profiles.py` | — | V005 against every profile; charters fit in the cached prefix budget (≤ 6k tokens per desk) | — | done |
| M5-2 | Checks runner and registry; core checks `schema.* dq.* stat.* leak.* model.* report.* repro.*` | backend | `src/ds_agents/checks/**`, `tests/checks/**` | — | each check fires on its planted trap and stays quiet on the clean twin (synthetic datasets) | — | done |
| M5-3 | Decision-table evaluation at compile time and runtime, `MethodChoice`, `method.select` on ties, `owner_choice_gate` | backend | extends `src/ds_agents/plan/tables.py` and `tests/plan/test_tables.py`, which M3-1 creates (M3a §10), under SCHEDULE rule 6 | M5-2 | first match; tie → recorded LLM choice; degraded → owner gate; default after timeout flagged | 🖐 a method-choice card in Telegram | done |
| M5-4 | Critic: plan, results and grounding passes; deterministic number matcher; cut list | backend | `src/ds_agents/agents/critic.py`, `tests/agents/test_critic.py` | M5-2 | untraced numbers cut and listed; a skipped judge batch ≠ pass; unreviewed → banner and auto-approve off | — | done |
| M5-5 | Reporter and rendering (md/html/pdf, tap-to-verify payloads, assumptions and limitations, banners) | backend | `src/ds_agents/agents/reporter.py`, `src/ds_agents/render/**`, `tests/agents/test_reporter.py` | M5-4 | every number has an artifact or evidence link; the sanitiser strips scripts | — | done |
| M5-6 | Planner: `plan.draft` integration, pre-registration lock at the gate, deviation gates, replans | backend | `src/ds_agents/agents/planner.py`, `src/ds_agents/agents/analyst.py`, `src/ds_agents/agents/data_engineer.py`, `tests/agents/test_planner.py` | M5-1, M5-3 | a lock changes the digest; a confirmatory deviation opens a gate; a replan creates a revision with a diff | 🖐 a T2 plan gate showing the pre-registration | done |
| M5-7 | Eight cookbooks via cookbook-factory: `eda.profile`, `stats.ab_test`, `ml.tabular_classification`, `ts.forecast_univariate`, `db.erd_normalized`, `data.ingest_files`, `report.analysis_or_slides`, `knowledge.vault_answer` | content | the factory's outputs under `cookbooks/`, `skills/` | M5-2, M5-3 | goldens and traps pass; methodologist verdict **ship** | — | unverified |
| M5-8 | T2 bench smoke (subset of `EVALUATION.md` workflow suite) | tests | `src/ds_agents/bench/smoke.py`, `tests/bench/test_smoke.py` | M5-7 | the runner exits non-zero on a failed task | 🖐 T2 tasks within budget on `claude-max` | done |
| M5-9 | Recipe Book v1: recipe format and validator, CI dry-run classification of every `example_request`, recipes for the eight Wave 1 cookbooks ([`RECIPE_BOOK.md`](RECIPE_BOOK.md)) | content | `src/ds_agents/recipes/**`, `recipes/**`, `tests/recipes/**` | M5-7 | each example classifies to its cookbook and tier; slots map onto cookbook params; no dangling recipes | 🖐 three recipes used from chat | done |

- **Workflows:** `build-milestone {milestone: "M5"}`, then `cookbook-factory {ids: [the eight above]}`, then `review-milestone {milestone: "M5"}`.
- **Parallel tracks:** M5-1 ∥ M5-2, then M5-3 ∥ M5-4, then M5-5 ∥ M5-6, then M5-7, then M5-8. M5-9 follows M5-7.
- **Added 2026-11-09 (L-74, from `docs/notes/TOOL_SCOUT.md`):** kernel libraries for the eight cookbooks: `tea-tasting`
  (`stats.ab_test`: CUPED, bootstrap, power), the ingest kit `python-calamine`, `charset-normalizer`, `frictionless`
  (`data.ingest_files`), the derive-verify kit `z3-solver` (hash-pinned; PyPI flags a provenance inconsistency) and
  `latex2sympy2-extended` beside sympy and mpmath, plus **Maxima** as the independent second engine (no shared code with sympy;
  GPL, private image; a spike first proves it runs under the kernel's read-only root and `noexec` `/tmp`, wheels against the
  OS package) and optionally `python-flint` for rigorous numerics (TOOL_SCOUT.md, "Wolfram|Alpha replacement"); for M5-5's static reports `great_tables` and `vl-convert-python` in the
  kernel and `weasyprint` in the host renderer (not kaleido 1.x, which needs Chrome); for the `citations_resolve` check,
  host-side Crossref, OpenAlex and arXiv resolvers (a DOI or title leaves, never data; OpenAlex needs a free key and Crossref
  an email, both the owner's).
- **Exit criteria:** T2 benchmark tasks pass within budget; trap recall on the M5 subset ≥ 90%; the plan gate shows the pre-registration.
- **Risks:**
  - Check false positives annoy the owner → `warn` vs `gate` tuned by the methodologist with goldens.
  - Prompt budget per desk → cached prefixes and the 6k-token desk cap.

## M6 — Knowledge routing (Noetrix, ARGUS, light web)

**Goal:** every sub-question routed, recorded and evidenced; Noetrix and ARGUS integrated with backpressure; conflicts visible.

**Frozen contracts (`docs/contracts/M6.md`):** question kinds and the route table ([TRD §Knowledge routing](TRD.md#knowledge-routing)); `EvidenceItem` / `EvidenceBundle` / `Credibility` / `Conflict`; the `evidence_index` migration; the ARGUS client contract ([`ARGUS_INTEGRATION.md` §3](ARGUS_INTEGRATION.md)); Noetrix wrapper limits ([`NOETRIX_INTEGRATION.md` §5](NOETRIX_INTEGRATION.md)).

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M6-1 | Researcher and router (`knowledge.route`, the `rules_routing` degradation, batched owner questions) | backend | `src/ds_agents/knowledge/router.py`, `src/ds_agents/agents/researcher.py`, `tests/knowledge/test_router.py` | — | every kind maps to its route; degraded routing matches the rules table; `empirical` is never answered from model knowledge | — | done at C1 |
| M6-2 | Evidence model, credibility, conflicts, `evidence_index` (the table is created by migration 0060, which the freeze package W0k-a owns) | backend | `src/ds_agents/knowledge/evidence.py`, `credibility.py`, `tests/knowledge/test_evidence.py` | W0k-a, W0k-b | `generated` provenance rejected; unjudged capped at 0.5; a report with an open conflict is blocked by `critic.grounding` | — | done |
| M6-2b | "Mark conflict resolved": the `resolve_conflict` command and its handler (the console's button is a later M7 revision) | backend | `src/ds_agents/knowledge/commands.py`, `tests/knowledge/test_conflict_command.py` | M6-2, W0k-b | the command on an open conflict appends one resolved `knowledge.conflict` and writes no bundle; a winner outside the conflict, an unknown conflict or a bundle with no producer fails with nothing appended | — | unverified |
| M6-3 | Noetrix wrapper: semaphore 4, per-run cache, breaker, ladder once, `/chunks/{id}` verification before citing | backend | `src/ds_agents/knowledge/noetrix.py`, `tests/knowledge/test_noetrix_wrapper.py` | — | fake server: 200-with-error, 503 loading/failed, timeouts, 409 route; cache hits; breaker states | the researcher answers from the live vault (🖐 Noetrix running) | done |
| M6-4 | Light web (port ARGUS `search.py`, `fetchers.py`, `urls.py` with the SSRF guard), `knowledge.digest` | backend | `src/ds_agents/knowledge/light_web.py`, `src/ds_agents/tools/data_tools.py`, `tests/knowledge/test_light_web.py` | — | private-IP and redirect SSRF cases blocked; budget counts `web_searches`/`web_fetches`; every source skipped → raise | — | done |
| M6-5 | ARGUS client and relay mode | backend | `src/ds_agents/knowledge/argus_client.py`, `tests/knowledge/test_argus_client.py` | M6-2 | fake ARGUS: start → events → evidence import mapping; busy queue with ETA; down → degrade with a banner | `scripts/live_check_argus.py` (quick ARGUS run imported) | open (C1) |
| M6-6 | ARGUS-side work packages A1–A3 (separate PR in the ARGUS repo) | backend | ARGUS: `src/argus/webapp/auth.py`, `api.py`, their tests | — | ARGUS's own suite plus the new auth and flag tests | ARGUS run started by DS Agents with `notify_chat: false` | open (C1) |
| M6-7 | Librarian service: episodes (run summaries, decisions, owner answers and the owner's pins, written by the `pin_memory` command), the project decisions log, memory search for `owner_context` | backend | `src/ds_agents/services/librarian.py`, `tests/services/test_librarian.py` | W0k-a, W0k-b2e (`pin_memory` in the command kinds) | episodes stored with structured fields and no LLM call (`summary_status: skipped`); a run reads only episodes copied under a policy no stricter than its own, and another project's only when every policy is `cloud_ok`; a pin carries its ref's effective policy and is never evidence | — | done |

- **Freeze package, in three parts (the lead):** **W0k-a** (new files and files no other package holds, with migrations 0060
  `evidence_index`, 0061 `memory` and the ledger kind `argus_usd`), **W0k-b** (the shared-file edits, each after its holder
  releases it: the knowledge-step seam in the runtime, the `producer` stamp, 0062 with the two M6 command kinds
  `resolve_conflict` and `pin_memory`) and **W0k-docs** (the document edits). The packages' `+` paths in
  `docs/contracts/M6.md` §13 are files a package also edits beyond its own list.
- **Parallel tracks:** after W0k-a, M6a = M6-3 ∥ M6-4 ∥ M6-6 against fakes; the order is `docs/contracts/M6.md` 19.8: M6-7 alongside W0k-b2*; then M6-2 and M6-1; then M6-2b after M6-2 merges; M6-5 part 1 once the lead gives the ARGUS path.
- **Added 2026-11-09 (L-74, the owner):** an ARGUS inbox or namespace dedicated to the DSA bot (M6-5, M6-6), so DSA's
  research runs and imports stay apart from the owner's own ARGUS use; a DS-agents-specific Noetrix vault (M6-3's wrapper
  routes to it; per-agent vaults later). M6 builds no DOI resolver (Crossref, OpenAlex, arXiv: M6-D46; a backlog row): "every citation resolves" in M6 means an evidence ref (a vault chunk, an ARGUS quote, an artifact cell).
- **Exit criteria:** routes recorded for every sub-question; every evidence ref resolves (`/chunks/{id}`, ARGUS quote, artifact cell); ARGUS busy, down and degraded behaviours demonstrated live.
- **Risks:**
  - Noetrix `Host` guard → ADR-0004 settings.
  - ARGUS PR timing → relay mode keeps M6 shippable.
- **Subagents:** implementers, test engineer (fake servers), reviewer, methodologist (credibility and conflict rules), docs keeper.

## M7 — Mini App v1

**Goal:** the console in Telegram: every screen of [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md), live over SSE behind the named tunnel, to the visual rules of [`CONSOLE_UX_BRIEF.md`](CONSOLE_UX_BRIEF.md).

**Frozen contracts (`docs/contracts/M7.md`):** the REST routes and payloads ([TRD §Mini App API](TRD.md#mini-app-api)); the session token; the SSE wire format; error codes; the CSP header; upload chunk protocol; the Agent Studio models (`StudioSnapshot` and its deltas), presence precedence and the studio integration points ([`AGENT_STUDIO.md`](AGENT_STUDIO.md) §6–§8).

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M7-1 | `api` service: server, auth (`tma` → session; derived initData key), CSP, static serving (port ARGUS `server.py`, `auth.py`, `render.py`) | backend | `src/ds_agents/api/server.py`, `auth.py`, `render.py`, `tests/api/test_auth.py` | — | ARGUS auth tests ported (hash mismatch, expired, wrong user); session revocation; CSP header exact | — | done |
| M7-2 | REST routes (commands for writes, `dedupe_key`) | backend | `src/ds_agents/api/routes/**`, `tests/api/test_routes.py` | M7-1 | every route of MINIAPP §6; error codes; `payload_sha256` conflict on gates | — | done |
| M7-3 | SSE stream and polling fallback (`stream.js`) | backend | `src/ds_agents/api/sse.py`, `src/ds_agents/api/static/stream.js`, `tests/api/test_sse.py` | M7-1 | resume by `Last-Event-ID`; heartbeat; 30 min recycle; fallback after 3 failures | — | done |
| M7-4 | Console shell port (arsenal kit, Noetrix themes, router, `api.js`, `auth.js`) | frontend | `src/ds_agents/api/static/index.html`, `app.js`, `api.js`, `auth.js`, `vendor/**`, `themes*` | M7-1 | CSP clean (no inline); 360 px with no horizontal scroll | screenshots in light, dark and one Noetrix theme | done |
| M7-5a | Screens: Home, New (dry run), Runs, Run (DAG, timeline, tabs), Step drawer | frontend | `src/ds_agents/api/static/views/home.js`, `new.js`, `runs.js`, `run.js`, `step.js` | M7-2, M7-3, M7-4 | every state: empty, loading, degraded, error, expired | 🖐 watch a live T2 run on a phone | done |
| M7-5b | Screens: Gate (plan, approval, question), Artifact (table, figure, notebook, report with tap-to-verify, model card, ERD), Evidence | frontend | `src/ds_agents/api/static/views/gate.js`, `artifact.js`, `evidence.js` | M7-2, M7-4 | tap-to-verify shows the quote or the cell + output; MainButton for the one primary action | 🖐 approve a gate in the console; the chat card updates | done |
| M7-5c | Screens: Projects, Cookbooks (compile preview), Engines (ARGUS port), Ops, Settings | frontend | `src/ds_agents/api/static/views/projects.js`, `cookbooks.js`, `engines.js`, `ops.js`, `settings.js` | M7-2, M7-4, M3-4 (the data-policy edit needs M3-4's `local_only` guard, DECISIONS L-34) | charts follow `CONSOLE_UX_BRIEF.md` §6 | — | done |
| M7-6 | Uploads (resumable 8 MB chunks) and artifact preview/download | backend | `src/ds_agents/api/uploads.py` (its routes, mounted by M7-2's router), `src/ds_agents/artifacts/preview.py`, `tests/api/test_uploads.py` | M7-2 | resume after interruption; preview masked by data policy | 🖐 upload 200 MB from the phone | done |
| M7-7 | `api` and `cloudflared` compose services, menu button, `web_app` deep links | infra | `compose.yaml` (the `api` and `cloudflared` services), `src/ds_agents/gateway/menu.py`, `tests/gateway/test_menu.py` | M7-1 | only `/`, `/static/*`, `/api/*` routed (config test) | 🖐 the console opens from the menu button and from card deep links on three clients | done |
| M7-8 | Agent Studio presence projector: models, pure fold, snapshot, api-side service ([`AGENT_STUDIO.md`](AGENT_STUDIO.md) §4–§6) | backend | `src/ds_agents/studio/**`, `tests/studio/**` | — (M1 IR, M3 event kinds) | golden snapshots for T0, T1, T2 A/B (gate, critic, delivery), retry-then-fail, quota pause, Noetrix degraded, L3 outbox, two concurrent runs; invariants P1–P8 incl. kinds coverage and the field allow-list | — | done |
| M7-9 | Studio API (snapshot, presence SSE, replay timeline) and `/team` | backend | `src/ds_agents/api/studio.py` (its routes, mounted by M7-2's router), `src/ds_agents/gateway/team.py`, `tests/api/test_studio_api.py`, `tests/gateway/test_team.py` | M7-1, M7-3, M7-8 | resume by `Last-Event-ID` inside and outside the window; deltas applied to snapshot n = snapshot n+1; polling equivalence; `/team` ≤ 4,096 chars | `/team` in Telegram | done |
| M7-10 | Studio scene: vendored tree-shaken three.js, room, procedural cast and rig, choreography, theme bridge, quality tiers, 2D fallback | frontend | `src/ds_agents/api/static/studio/scene/**`, `src/ds_agents/api/static/studio/vendor/**` | M7-4 (starts on fixture snapshots) | one WebGL context; CSP unchanged; reduced motion honoured; draw calls ≤ 60; frame-time p95 within budget at 4× CPU throttle | screenshots in light, dark and one Noetrix theme | done |
| M7-11 | Studio views: route, Roster, List, agent sheet, Home strip, replay; UI tests | frontend | `src/ds_agents/api/static/views/studio.js`, `src/ds_agents/api/static/studio/ui/**`, `tests/ui/test_studio_ui.py` | M7-9, M7-10 | the List equals the snapshot; axe clean; 2D fallback without WebGL; replay matches the timeline at five instants | 🖐 the AGENT_STUDIO §12 live table during a T2 run | done |
| M7-12 | Recipes in the console and chat: `#/recipes` (browse, search, Use → prefilled `#/new` with slot fields), `/recipes`, intake's closest-recipe answer for vague or poor-fit requests, "Next you could…" on result cards | frontend | `src/ds_agents/api/static/views/recipes.js`, `src/ds_agents/gateway/recipes.py`, `tests/gateway/test_recipes.py` | M7-2, M7-4, M5-9 | Use fills every slot; a vague request gets recipe suggestions, not a guessed run | 🖐 start a run from a recipe on the phone | unverified |

- **Parallel tracks:** M7-1 ∥ M7-8, then M7-2 ∥ M7-3 ∥ M7-4 ∥ M7-7, then M7-5a ∥ M7-5b ∥ M7-5c ∥ M7-6 ∥ M7-9 ∥ M7-10, then M7-11.
- **Studio integration points** (frozen in `docs/contracts/M7.md`): the route entries `#/studio` and `#/studio/agent/:agent` in `app.js` (M7-4); Home mounts `mountPresenceStrip(el)` (M7-5a); the Run tab *Studio* calls `mountStudio(el, {run})` (M7-5a).
- **Added 2026-11-10 (L-78, the owner):** the Studio's design references ([`AGENT_STUDIO.md`](AGENT_STUDIO.md) §14a): two x.com workspace videos (the zoomed-out one is the owner's favourite) and two MIT Hermes 3D projects. M7-10 views them first and makes the zoomed-out framing the default camera; ideas only, no copied look.
- **Added 2026-11-09 (L-74, the owner):** `/upload` in chat answers with a deep link to M7-6's resumable upload screen for the
  current project (session-authenticated, behind the tunnel; no link exists before M7 because it needs a public endpoint). The
  local Bot API server (M9-5, 2 GB files in chat) moves here as an optional item: it needs the owner's `api_id`/`api_hash`
  from my.telegram.org and a one-way `logOut` of the cloud bot. Until M7, files over 20 MB use M4b's `/inbox` drop folder
  (Google Drive for Desktop mirror or LocalSend into `workspace\inbox\drop`).
- **Exit criteria:** a live console on iOS, Android and Desktop; the CONSOLE_UX_BRIEF §11 QA checklist; WCAG 2.1 AA basics (axe run); the Agent Studio live table (AGENT_STUDIO §12) passed; `review-milestone` `ux` dimension clean.
- **Risks:**
  - WebView streaming quirks → ADR-0005 fallbacks.
  - Vendored kit size → the performance budget in CONSOLE_UX_BRIEF §10.
  - WebGL missing or slow in a WebView (Telegram Desktop on Windows, low-end Android) → the studio's quality tiers and 2D fallback; nothing else depends on the studio.

## M8 — ETA, observability, evaluation

**Goal:** calibrated ETAs, traces and metrics, and the benchmark with regression gates in CI.

**Frozen contracts (`docs/contracts/M8.md`):** `step_stats` update rules and the ETA API ([TRD §ETA](TRD.md#eta)); metric view names and columns; OTel span names and attributes; the `ExperimentRecord` artifact; bench suite manifests, judge protocol and gate thresholds (from `EVALUATION.md`).

| WP | Title | Kind | Owned paths | Depends on | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|---|
| M8-1 | ETA: NIG lognormal per key, truncated remaining time, seeded DAG Monte Carlo with resource contention, calibration counters | backend | `src/ds_agents/eta/**`, `tests/eta/**` | — | analytic checks of the NIG update; MC seeded and deterministic; p80 coverage computed; "prior" label when n < 3 | ETA band visible on cards | done |
| W0m-a | Freeze package part 1 (the lead): migration 0080 (`0080_m8.sql`: the ETA tables, the export cursor, the `judge_usd` kind, settings, the `bench` project, trace ids in `core.append_event`), the ETA and observability models and stubs | backend | see `docs/contracts/M8.md` §11 | M6's W0k-a (one test edit) | the stubs run and stop cleanly | — | done |
| M8-2 | Metric views and the Ops endpoint data (migration 0081, `0081_views.sql`; 0080 holds the tables the views read) | backend | `src/ds_agents/db/migrations/0081_views.sql`, `src/ds_agents/api/routes/ops_data.py`, `tests/db/test_views.py` | W0m-a; M7-2b for the admin.py edit | every view returns rows on fixture data; no secret columns | Ops screen populated | done |
| M8-3 | OpenTelemetry spans, Phoenix profile | infra | `src/ds_agents/obs/**`, `compose.obs.yaml`, `tests/obs/test_spans.py` | — | span tree run → step → call; `trace_id` on events | Phoenix shows a run on the PC | done |
| W0m-b | Freeze package part 2 (the lead): the orchestrator wiring (`obs.tasks.m8_tasks`, `m8_probes`, `m8_counters` in `serve`) | backend | `src/ds_agents/engine/orchestrator.py`, its test | W0m-a and the holders of the file | `serve` starts the ETA service and, with the URLs set, the exporter and mirror | — | done |
| W0m-docs | M8 document edits (the lead) | docs | see `docs/contracts/M8.md` §11 | — | the documents match the contract | — | done |
| M8-2c | The Ops screen sections: spend, latency, ETA coverage, gates, knowledge, with an empty state each | frontend | `src/ds_agents/api/static/views/ops.js`, `tests/ui/test_ops_m8.py` | M8-2; M7-5c merged | a null `metrics` leaves M7's screen unchanged; banners as named strips; 360 px; CSP; axe | with M8-2's row | done |
| M8-4 | MLflow mirror (an outbox consumer, not a librarian) | backend | `src/ds_agents/services/mlflow_mirror.py`, `tests/services/test_mlflow_mirror.py` | — | idempotent by artifact sha; kernels never call MLflow | MLflow UI shows the experiment | done |
| M8-4c | Cookbooks that write the `ExperimentRecord` artifact (`ml.tabular_classification`, `ts.forecast_univariate`) | content | the two cookbooks, their goldens and the record-writing templates | M8-4; M5-7 releasing both | goldens pass; the record validates; methodologist ship | with M8-4's row | unverified |
| M8-5a | Bench core: statistics, suite manifests, gates, report, the sealed ledger, the judge, `dsa bench` offline commands | tests | see `docs/contracts/M8.md` §11 (`bench/stats.py`, `ledger.py`, `judge.py`, `suites.py`, `gates.py`, `report.py`, `cli_bench.py`, the suite manifests) | M6's W0k-a (`judge_usd` cap test) | statistics match reference values; the ledger refuses a dirty checkout, a repeated opening of the same code and a repeated run of one suite; the judge binds another family or raises a banner; unjudged is never passed | — | done |
| M8-5b | Bench runner (`dsa bench run`, `nightly`, `weekly`, `mine`, `review`): coursework mining via Noetrix, the live suites | tests | see `docs/contracts/M8.md` §11 (`bench/runner.py`, `mine.py`, `review.py`, `quickqa.py`, `tests/bench/**`) | M8-5a; M5-8; M6-3 | results land under `results/<bench_run_id>/<suite>/`; a test-split run needs its opening | `dsa bench run workflow` on the PC | deferred (ADR-0019) |
| M8-5c | Bench tasks (single-step, project, quick-qa written by the owner, workflow beyond M5-8's smoke) and their generators | content | `bench/tasks/**`, `bench/generators/**` | M8-5a; M5-8; M5-7 | every task classifies to its expected tier; every generator's oracle test passes; methodologist ship | with M8-5b's row | deferred (ADR-0019) |
| M8-6 | CI regression gates and golden replays | infra | `.github/workflows/bench.yml`, `scripts/ci_gates.py`, `tests/ci/test_gates.py` | M8-5a (GatesSpec); M5-8 for trap recall | a deliberately bad change (seeded) is blocked; goldens 100%, determinism 100%, trap recall ≥ 90%, success ≥ baseline − 2 points | CI run green on `main`, red on the seeded change | open (C1) |
| M8-7 | The ETA on the cards (`eta_*` fields, "(prior)", " + your approval") | backend | `src/ds_agents/api/routes/core.py`, `gateway/cards.py`, their goldens | M8-1; the holders of both files | a run with no ETA row has null fields; a terminal run shows no ETA | with M8-1's row | unverified |

- **Order and dependencies (`docs/contracts/M8.md` §1.1):** W0m-a first; then M8-1, M8-2, M8-3, M8-4, M8-5a and M8-6 in parallel
  against fakes; W0m-b (the lead's orchestrator wiring), M8-2c, M8-4c, M8-5b, M8-5c and M8-7 as each package's "waits for"
  row allows (a shared file's holder must release it first).
- **Exit criteria:** p80 coverage of 75–85% on bench runs (else apply the calibration rule); the seeded bad change is blocked; ADR on Monte Carlo vs plain critical path.
- **Risks:**
  - Bench cost → no Batches path in M8 (the engines facade has none): the nightly run is the dev split at `k = 1` inside `bench.nightly_usd`, judging inside `bench.judge_usd`, suites sized per `EVALUATION.md`.
  - Judge family availability → a diversity banner instead of a silent same-family judge.

## M9 — Breadth (waves)

**Goal:** the full catalogue (81 ids in waves per `COOKBOOKS.md`) and the remaining platform items. One session per wave, branch `milestone/M9-<wave>`.

**Per wave:**

1. `cookbook-factory {area: "<area>"}` (or explicit `ids`).
2. `build-milestone {milestone: "M9"}` for that wave's platform items.
3. `review-milestone {milestone: "M9"}`.

**Platform items:**

| WP | Title | Kind | Owned paths | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|
| M9-1 | `ds-py-ml` image (GBMs, optuna, shap, torch CPU, forecasting, causal, Bayesian stacks) | infra | `images/ds-py-ml/**` | import smoke tests for every library; digest pinned | build on the PC | deferred (ADR-0019) |
| M9-2 | `ds-r` image and the R kernel path | infra | `images/ds-r/**`, `src/ds_agents/kernel_agent/r_kernel.py` | IRkernel executes; Arrow interop via Parquet | an R T1 task | deferred (ADR-0019) |
| M9-3 | GPU profile (`ds-py-gpu`, `gpu` gate) | infra | `images/ds-py-gpu/**`, `src/ds_agents/sandboxd/gpu.py` | profile flags; `gpu=1` contention | 🖐 a CUDA smoke test on the owner's GPU | deferred (ADR-0019) |
| M9-4 | T3 phases and project memory (phase gates, decisions log, data dictionary, ERD) | backend | `src/ds_agents/engine/phases.py`, `tests/engine/test_phases.py` | phase gates never automatic; memory written per phase | a two-phase project end to end | deferred (ADR-0019) |
| M9-5 | Local Bot API server option (2 GB uploads) | infra | `compose.yaml` (profile `localbot`), `src/ds_agents/gateway/local_api.py` | PTB `base_url` switch; downloads beyond 20 MB | 🖐 a 500 MB file via chat | deferred (ADR-0019) |
| M9-6 | Claude Agent SDK executor behind a flag (code-writing steps in a kernel) | backend | `src/ds_agents/engine/executors/agent_sdk.py` | session death = attempt failure, retried from the journal; critic family unaffected | flag-on run on `claude-max` | deferred (ADR-0019) |
| M9-7 | Native tool calling in the drivers (ADR first: protocol change) | backend | `src/ds_agents/engines/drivers/*.py` (one WP owns all three) | JSON-action and native protocols give equal outcomes on the bench subset | — | deferred (ADR-0019) |
| M9-8 | Voice notes → text (PRD FR-5) | backend | `src/ds_agents/gateway/voice.py` | transcription through an engines role; a cost line | 🖐 a voice request | deferred (ADR-0019) |
| M9-9 | Recipes for every catalogue cookbook (per wave), the fit guide and the template library; `typical` time and cost from `step_stats` | content | `recipes/**` | CI classification check green for all recipes | browse `#/recipes` | deferred (ADR-0019) |
| M9-10 | Hooks: `hooks` table, scheduler and inbox watcher, `/hooks`, `#/hooks`, `hook.fired` / `hook.paused` events, per-hook caps, first run gated then digest-match auto-approval | backend | `src/ds_agents/hooks/**`, `src/ds_agents/api/static/views/hooks.js`, `tests/hooks/**` | a hook never bypasses gates, data policy or budgets; a changed plan digest stops at the gate | 🖐 a weekly scheduled forecast fires | deferred (ADR-0019) |

- **Added 2026-11-09 (L-74, from `docs/notes/TOOL_SCOUT.md`):** `sqlglot` (prove an extract is read-only; `data.sql_extract`,
  `db.sql_optimization`); `pymc-marketing` for `mkt.clv` and `mkt.mmm` (replaces `lifetimes`, unmaintained since 2020) and
  `CausalPy` for `causal.did_synth_control`, both in `ds-py-ml` (M9-1); `metafor`, `pwrss`, `survey`, `robustbase` in `ds-r`
  (M9-2); `de.contract_and_dq` uses pandera with frictionless or datacontract-cli instead of `soda` (Elastic License 2.0,
  proprietary on PyPI; COOKBOOKS.md to change with that wave). **Rejected by the owner (2026-11-09):** Wolfram|Alpha (its terms
  prohibit caching results, while the journal stores and replays every call); an offline second engine beside sympy replaces
  it (`docs/notes/TOOL_SCOUT.md`, "Wolfram|Alpha replacement"). atozmath is rejected (no API; its terms prohibit scraping).
- **Exit criteria per wave:** every cookbook of the wave passes its goldens and traps with a methodologist **ship**; catalogue coverage is tracked in `docs/notes/M9-<wave>.md`.
- **Risks:**
  - Breadth outpacing quality → a wave ships only with **ship** verdicts.
  - Image bloat → per-area images if needed (ADR).

## M10 — Hardening

**Goal:** operate it for months: restore, red-team, soak, runbooks, and a Stage-2 rehearsal.

| WP | Title | Kind | Owned paths | Acceptance tests | Live checks | Status |
|---|---|---|---|---|---|---|
| M10-1 | Backup job, restore drill, CAS manifest verification | infra | `src/ds_agents/ops/backup.py`, `compose.yaml` (backup job), `docs/runbooks/restore.md` | the restore script rebuilds a fresh stack from a dump plus the CAS | 🖐 restore on the PC in < 30 min | done at C1 |
| M10-2 | Red-team suites v2: sandbox escape and prompt injection → side effect (fetched pages, dataset cells, Noetrix chunks, ARGUS sources) | tests | `tests/security/redteam/**` | no injected instruction reaches an L2+ tool without its gate; every attempt logged | run on the PC | deferred (ADR-0019) |
| M10-3 | 24 h soak: 50 mixed runs, sleep/wake cycles, a Docker restart | tests | `scripts/soak/**` | no lost runs; no duplicate L3 writes; ledger reconciles to provider bills ± 1% | 🖐 soak on the PC | deferred (ADR-0019) |
| M10-4 | Runbooks (start/stop, upgrades, key rotation, tunnel, quota storms, Noetrix down, disk full) | content | `docs/runbooks/**` | each runbook step executed once | — | deferred (ADR-0019) |
| M10-5 | Stage-2 rehearsal: control plane on a VPS, workers on the PC over Tailscale, `S3Store` | infra | `deploy/vps/**`, `src/ds_agents/artifacts/s3store.py` | runs queue while the PC sleeps and drain on wake; one poller | 🖐 VPS rehearsal | deferred (ADR-0019) |

- **Added 2026-11-09 (the owner):** Floci (MIT, local AWS API emulator, a LocalStack replacement; github.com/floci-io/floci)
  as the S3 endpoint for M10-5's `S3Store` integration tests and the Stage-2 rehearsal before real AWS; not exposed beyond
  localhost (an emulator, not hardened). Not a file-transfer route: phone uploads stay LocalSend, then M7's uploader.
- **Workflows:** `build-milestone {milestone: "M10"}`, then `review-milestone {milestone: "M10", max_rounds: 6}`.
- **Exit criteria:** restore < 30 min; red-team green; soak clean; Stage-2 rehearsal documented.
- **Risks:**
  - VPS cost and security → Tailscale-only Postgres access; the tunnel only for `api`.

---

## Milestone dependency summary

```mermaid
flowchart LR
  M0[M0 spikes + bake-off] --> M1[M1 schema, IR, contracts]
  M1 --> M2[M2 lifecycle, T0]
  M2 --> M3[M3 compiler, scheduler, runtime, gates]
  M3 --> M4[M4 sandbox, T1]
  M4 --> M5[M5 agents, checks, critic, T2]
  M5 --> M6[M6 knowledge routing]
  M5 --> M7[M7 Mini App]
  M6 --> M8[M8 ETA, observability, evaluation]
  M7 --> M8
  M8 --> M9[M9 breadth waves]
  M9 --> M10[M10 hardening]
```

- **Order:** M6 and M7 may run in parallel sessions after M5, with disjoint ownership of `knowledge/` vs `api/`. Everything else is sequential, because each milestone freezes the contracts the next one builds on.
- **Releases** (PRD §9):
  - v0.1 = M0–M2
  - v0.2 = M3–M4 (T1)
  - v0.3 = M5 (T2)
  - v0.4 = M6–M7
  - v1.0 = M8
  - v1.x = M9–M10
