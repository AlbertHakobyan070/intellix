# Round 1 — Fable's proposal (Debater B: principal data scientist & agentic-AI researcher)

Sources read: the context pack, ARGUS (`engines/roles.py`, `engines/schema.py`, `graph/{graph,state,run_config,panel}.py`, `bot/progress.py`, v4 design §2.5–2.8), Noetrix (`docs/agents.md`, `AGENTIC_RAG_GUIDE.md`, `docs/api.md`, `docs/evaluation.md`, `config.example.yaml`), the degraded ARGUS report (leads only) and the Gemini "Argon" log. Web lookups (8) verified: the DS-agent benchmark landscape (DSBench, DA-Code, DataSciBench at ACL 2026, DAComp at ICLR 2026, DSAEval, TML-Bench), the forecasting stack (StatsForecast/MLForecast baselines; Darts now wraps Chronos-2 and TimesFM 2.5), Phoenix as the lightest OTEL-native self-hosted tracer, and pandera/soda for contracts. LangGraph node-cache and deferred-node API names must be re-verified at build time (one guide admitted fabricating them).

---

## 1. Executive verdict

- The product is a **plan compiler + durable executor + methodological critic**, not a chat swarm. Every request becomes a typed Plan IR compiled mostly deterministically from cookbooks and a data profile; LLMs fill only declared choice points.
- Harness: a **fixed LangGraph 1.x kernel graph** (port ARGUS's run driver, gates, drain-cancel, engines snapshot) whose nodes *interpret* the Plan IR. The topology never changes; the plan is data. The Claude Agent SDK becomes an optional *executor kind* for coding-heavy steps later, never the kernel (C4 forbids a Claude-only core).
- **Nine agent kinds, ~65 cookbooks.** Domain expertise is procedural knowledge (cookbooks + skills) loaded into one `analyst` executor with specialist profiles. Separate agents exist only where stance, tool surface or model family differ: intake, profiler, planner, researcher, analyst, data_engineer, critic, reporter, librarian.
- **Pre-registration at the plan gate**: hypotheses, primary metric, alpha, multiplicity correction, CV scheme and baselines are locked into the plan hash before analysis touches data beyond profiling; deviations are logged events. This is the anti-p-hacking mechanism, not a prompt line.
- **Numbers only from artifacts**: the reporter cannot state a figure that is not in an artifact; a grounding critic verifies numbers verbatim (ARGUS quote verification applied to numerics) and cuts what it cannot locate.
- Knowledge routing per sub-question: empirical → compute; method/procedure → Noetrix first (the owner's own curriculum), then labelled model knowledge; current facts → ARGUS; preferences/missing context → ask owner. Every evidence item carries route, provenance and credibility.
- Sandbox: one long-lived Docker container per project with a stateful Jupyter kernel; no network by default; the notebook *is* the execution trace (one cell per step), re-executable with papermill-style parameters.
- Persistence: Postgres (runs, plan versions, append-only events, ledger, artifact registry, LangGraph checkpoints, step-duration stats) + DuckDB/Parquet project warehouse + an `ArtifactStore` abstraction (`A:/DS_Agents` now, S3 later).
- Topology: `gateway` (PTB bot + Mini App server), `orchestrator` (FastAPI control API + LangGraph drives), Docker services (Postgres, Phoenix, sandboxes). Concurrency = several asyncio drives + per-run DAG fan-out; Postgres job table; no Redis, no Temporal.
- Observability: OpenTelemetry → Arize Phoenix; MLflow for experiment tracking and the model registry; ETA from measured past step durations (Noetrix's rule: never guessed), cookbook priors labelled as priors.
- Mini App: reuse the ARGUS stack (vanilla ES modules, arsenal kit, Noetrix themes) over SSE; screens built around the plan DAG, data profile, notebook and artifacts, evidence and the critic panel.
- Evaluation: golden tasks mined from the owner's own coursework + public DS-agent benchmark subsets + planted-trap datasets; deterministic checks first, cross-family LLM judges, paired bootstrap, sealed test split; regression gates per cookbook.
- Build order: engines port + kernel + sandbox (T1 end-to-end in ~3 sessions) → cookbooks + critic → Mini App → knowledge routing → DE/DB design → TS/causal/NLP → eval bench → VPS.

## 2. Decision table D1–D20

| D | Choice | Strongest reasons | Rejected, and why | Main risk → mitigation |
|---|---|---|---|---|
| **D1 Harness** | Hybrid: **LangGraph 1.x kernel graph** (fixed nodes: intake → profile → plan → critic.plan → gate → scheduler/`Send` fan-out → critic.results → report → critic.grounding → gate → deliver) interpreting a **typed Plan IR**; agents are role configs invoked by the step node, not graph nodes. | (1) ARGUS already runs LangGraph 1.2.x with durable interrupts, drain-cancel and resumable checkpoints — port, don't rebuild. (2) A plan compiled from cookbooks cannot be a static topology; interpreting it keeps the graph small and testable. (3) Provider-agnostic (C4). | Claude Agent SDK / Managed Agents as core: Claude-only, hosted sandbox fights `A:/DS_Agents` locality. CrewAI/AutoGen: persona chatter and free-form delegation fight determinism. Pydantic AI / OpenAI Agents SDK / ADK: no durable interrupt/resume story equal to what ARGUS has. Deep Agents: free-form todo planning, but its subagent spec shape is borrowed. | Interpreter complexity creeps into "a workflow engine". → Plan IR v1 is a DAG with ≤ 10 step kinds; no loops except the bounded critic fix loop. |
| **D2 Telegram** | **python-telegram-bot** (ARGUS reuse), long polling on the PC, webhook mode on the VPS. The bot is a thin gateway that only calls the control API. | Zero rewrite; PTB's `post_init` hooks, run driver and gate buttons exist. Polling needs no inbound port on the PC. | aiogram 3: fine framework, no DS benefit, rewrites every handler. | Polling latency/limits are fine for one owner; webhook switch is a config flag. |
| **D3 Topology** | Three host processes + Docker: `gateway` (PTB + Mini App server), `orchestrator` (FastAPI control API, LangGraph drives, scheduler), and Docker (`postgres`, `phoenix`, optional `mlflow`, sandbox containers). Runs are rows in a Postgres `jobs` table claimed with `SKIP LOCKED`; the orchestrator holds K concurrent asyncio drives (default 3); within a run the DAG fans out via `Send`; heavy compute happens in sandboxes, so the orchestrator stays I/O-bound. | Fixes ARGUS's "one process hosts everything, one run at a time". Durable in-flight registry (ARGUS's was in memory). | Redis queue: a second durable store with no gain. Temporal: excellent, but a cluster for one owner is weight. Single process: cannot survive the Mini App server or bot dying mid-run. | Orchestrator restart mid-step. → Steps are idempotent (idempotency key = hash of step spec + input digests); LangGraph re-runs the interrupted node; artifacts already registered are reused. |
| **D4 Persistence** | **Postgres 16** (Docker) for runs, plan versions, append-only `events`, ledger, artifact registry, gates, `step_stats`, episodic memory (pgvector optional, enabled later), and LangGraph checkpoints (`langgraph-checkpoint-postgres`). **DuckDB + Parquet** per project as the analytical warehouse. `ArtifactStore` interface with `local://` and `s3://` backends; DB rows store `art://project/run/path` URIs, never absolute Windows paths. JSONL mirror of events in the run folder. | SQLite was named as a weak point; events + checkpoints + ledger are concurrent writers. One migration now beats one later on the VPS. DuckDB is the right engine for EDA-scale SQL and reads Parquet in place. | SQLite day-1: the owner will outgrow it in M2. pgvector as the vault's vector store: Noetrix owns that. | Postgres container down → runs cannot start. → Health probe at startup; `/status` names the cause; events mirror to JSONL so nothing is lost for the Mini App history. |
| **D5 Sandbox** | **Docker Desktop (WSL2) containers, one per project, long-lived, stateful Jupyter kernel** reached through `jupyter_kernel_gateway` inside the container. Images: `ds-py` (Python 3.12 scientific stack, DuckDB, statsmodels, pingouin, lifelines, statsforecast/mlforecast, sktime, darts, dowhy/econml/causalml, pymc/arviz, shap, lightgbm/xgboost/catboost, optuna, torch-cpu, transformers, plotly/altair/matplotlib, pandera), `ds-r` (R + tidyverse + IRkernel + fable/forecast + lme4), `ds-dl` (CUDA, optional). Hardening: `--network none` by default, read-only root, non-root uid, cpus/memory/pids limits, tmpfs `/tmp`, project dir bind-mounted at `/work`, run dir at `/run`, step timeout. A step that declares `net: egress` gets a per-step allow-listed egress proxy and needs L2 approval. Each step runs as one cell tagged with the step id; the notebook is assembled with `nbformat` and parameterised so it re-executes. | Stateful kernels avoid reloading 2 GB frames per step; project scope keeps data locality; Jupyter gives rich outputs (tables, figures) for free; R and SQL (DuckDB in-kernel, Postgres service) fit. | Pyodide/WASM: no R, no DuckDB native, fragile for the scientific stack. E2B/Daytona: data must stay on the PC (and billing). Claude code-execution tool: Claude-only, remote. gVisor on Docker Desktop Windows: not shipped; use it on the VPS. | Windows bind-mount throughput on `A:/` for many small files. → Hot data staged into a named volume (`SANDBOX_HOT_CACHE`), results committed back to `A:/DS_Agents` at step end; measure in M1 with a 1 GB Parquet smoke test. GPU via WSL2 CUDA passthrough, optional. |
| **D6 Roster** | **Nine agent kinds** (§4): intake, profiler, planner, researcher, analyst (profiles: stats, ml, ts, causal, nlp, viz, maths), data_engineer, critic, reporter, librarian. Every DS domain is a **cookbook/skill bundle**, not a persona. | An agent is justified only by a different stance (plan vs execute vs critique), tool surface (sandbox vs web vs vault) or model family (judge diversity). Personas add context dilution and a hand-off tax without adding capability; checks and procedures add capability. | 13 persona agents (Gemini): see §14. One generalist ReAct agent: no isolation, no gates, stochastic. | Analyst profiles drift into "one giant prompt". → Profiles are skill bundles + library allow-lists + role bindings loaded per step; prompt budget per profile ≤ 6k tokens, cached. |
| **D7 Plan IR** | JSON/YAML schema (§5): steps with owners, artifact contracts, allowed tools with side-effect levels, acceptance checks (schema, DQ, statistical), budgets, gates, dependencies, retry/degradation policy, idempotency keys, a locked **pre-registration** block. Cookbooks compile into steps through `when:` predicates over the data profile; method selection is **decision tables**, LLM choice only at declared `choice` points among enumerated options, recorded with rationale. Plan hash = sha256(canonical steps + cookbook versions + input digests + engines profile). | Determinism is what makes replay, caching, ETA and evaluation possible. Pre-registration is the only mechanism that actually prevents forking paths. | Free-form LLM planning validated after the fact: non-reproducible, un-testable. | Tables cannot cover every case. → `choice` with `rationale`; unknown situations escalate to the owner with the options the table could not decide. |
| **D8 Tiers** | T0 answer, T1 single step, T2 workflow, T3 project (§6); signals from intake + profile; escalation on repeated check failure or budget breach; de-escalation on cached profile + prior success. | Mirrors ARGUS quick/deep but with four rungs because DS requests vary more. | Pure LLM "complexity score": opaque. | Mis-tiering. → Every tier decision is an event with its signals; the owner can override with `/quick`, `/project`. |
| **D9 Knowledge routing** | Deterministic route procedure per sub-question (§7) with an Evidence contract and conflict rules; Noetrix via `/search` and `/evidence_pack`, never `/query` for internal reasoning. | Follows Noetrix's own agent guide; keeps the owner's curriculum as the authority on *how the owner learned it*; keeps numbers empirical. | "Always RAG" or "always web": wasteful and wrong on data-specific questions. | Noetrix down. → Degrade to labelled model knowledge, announce it (ARGUS banner discipline). |
| **D10 Cookbooks** | Markdown with YAML front matter, SKILL.md-compatible body, machine sections for compile (§8); ≥ 60 ids catalogued. | Human-editable in Obsidian, loadable by Claude Code sessions, compilable. | Pure code plugins: not editable by the owner; pure prose: not compilable. | Catalogue rot. → Each cookbook ships golden tests; CI runs them. |
| **D11 Engines** | Port `argus.engines` as `dsagents.engines` with new roles (§4), tiers `cheap/strong/judge`, a native **Anthropic driver** (`kind: anthropic_native`: Messages API, structured outputs via `output_config`, strict tools, prompt caching, no sampling params post-2026-10-21, per-role `effort`, refusal fallbacks), and a **`noetrix` provider kind** usable only by grounded roles (`research.synthesize`). Profiles: `max-quality` (Haiku cheap / Sonnet strong / Opus judge; Fable optional on `plan.draft` for T3), `free-proxy`, `hybrid-local`. | The registry's failure classes (`skip_item` / `degrade` / `raise`) are exactly what DS steps need; the snapshot makes resumes reproducible. | Rewriting around LangChain chat models: loses the ledger, snapshot and policy classes. | Judge-family diversity on an all-Claude profile. → Critic roles prefer a non-Claude family when a key exists; otherwise the registry's diversity warning is surfaced in the report header. |
| **D12 Observability** | Append-only event schema (§10) in Postgres + JSONL; OpenTelemetry spans → **Arize Phoenix** (one container, OTEL-native); **MLflow** for runs/params/metrics/model registry; ETA from `step_stats`. | Phoenix is the lightest self-hosted trace store; MLflow is the DS-native experiment store and gives the MLOps hand-off. One tool per job. | Langfuse: ClickHouse + Redis + S3 on one PC. Custom-only: no trace UI. | Two UIs. → The Mini App links deep into Phoenix/MLflow for a run; day-to-day stays in the Mini App. |
| **D13 Mini App** | Reuse the ARGUS stack (aiohttp static + vanilla ES modules + arsenal kit + Noetrix themes), **SSE** for events with polling fallback; screens in §9. | Known CSP-safe stack; SSE works through the tunnel and Telegram WebView; actions stay POSTs. | React/Vite SPA: build chain, CSP friction, no gain for one user. WebSocket: two-way not needed. | Big viewers (notebooks, Plotly). → Server renders notebooks to sanitised HTML; Plotly vendored under `script-src 'self'`. |
| **D14 Link** | **cloudflared named tunnel** on the owner's domain (stable URL, free), quick tunnel fallback (ARGUS behaviour), Tailscale Funnel as the alternative; bot by polling. Security: initData HMAC, single user id, max age, CSP, optional Cloudflare Access. | Stable menu button URL removes ARGUS's "URL changes every restart". | ngrok: paid for a stable domain. Port forwarding: exposes the PC. | Tunnel dies. → Supervisor restart with backoff + DM (ARGUS already has it). |
| **D15 ARGUS** | **HTTP API**, ARGUS run as its own service; add a service-token auth mode next to initData (one small PR); the DS team posts `/api/runs`, follows `/events`, reads `evidence.json` + `report.md`. | Two LangGraph apps in one process collide (loops, registries, "one run at a time"). | In-process import, shared queue, MCP wrapper (no server exists; later if useful). | ARGUS busy. → Research steps queue with ETA from ARGUS's own event stream; degrade to Noetrix + model knowledge, labelled. |
| **D16 Noetrix** | **Async HTTP client** (httpx) as primary: schema discovery at run start (`/schema`, `/health`, `/stats`, `/outline`), `/search` + `/evidence_pack` + `/chunks/{id}`, per-run cache, semaphore 4, circuit breaker; **MCP** secondary (Claude Code sessions, future SDK executor). Scale-out: read-only replica over a snapshot copy or server-mode vector DB, when it exists. | `/search` is the primary call per Noetrix's guide; typed client gives retries, caching and concurrency control that MCP hops do not. | MCP-only: an extra hop per call, weaker batching. | Single replica contention under fan-out. → Client-side caps + caching; `/stats` latency p95 feeds ETA. |
| **D17 Security** | Allow-listed user; sandbox hardening (D5); secrets only in `.env`, injected per step by declared name, never into LLM context; fetched text and data cells are *data* (delimited, instruction-stripped); per-step tool allow-lists so injected text cannot reach a side effect; side-effect levels L0 read / L1 workspace write / L2 egress / L3 external write or delete, gates by level and tier; PII + licence scan on ingest. | Prompt injection via CSV cells and web pages is the realistic attack here. | Trusting the sandbox alone. | Over-gating annoys the owner. → Tier defaults: T1 auto-approves L0–L1; L2/L3 always ask. |
| **D18 Evaluation** | Local bench (§12): golden tasks from the owner's coursework, public benchmark subsets, trap datasets; deterministic checks + cross-family judges; paired bootstrap; sealed test split; cookbook golden tests as CI gates. | Noetrix's bench discipline already exists in the owner's world; reuse its statistics. | Vibes-based acceptance. | Judge bias toward verbose outputs. → Rubrics score artifacts and checks, not prose length. |
| **D19 Deployment** | PC: Docker Compose services + host processes; VPS: same Compose behind Caddy, sandboxes under gVisor; AWS: EKS/ECS, RDS, S3 via `ArtifactStore`, Noetrix read replicas. | Same images and config at every stage. | k3s on the PC: unnecessary. | Path and mount differences. → `DS_AGENTS_HOME` + `art://` URIs everywhere; no code knows `A:/`. |
| **D20 Build plan** | Milestones M0–M8 (§ executive bullet), one work package per Claude Code session, Opus 5.5 orchestrator + Sonnet 5.5 subagents owning disjoint files (ARGUS's ownership rule), each WP with hermetic tests + a live check + its golden tasks. | ARGUS's WP method worked; the ownership boundaries prevent subagent collisions. | Big-bang sessions. | Scope creep. → Frozen contracts (Plan IR, Evidence, Artifact, events) after M1, like ARGUS §2. |

## 3. System diagram

```mermaid
flowchart TB
  subgraph FD["Front door"]
    TG[Telegram chat] --> GW[gateway: PTB bot + Mini App server + SSE]
    MA[Mini App console] --> GW
  end
  GW -->|control API, initData or service token| ORC
  subgraph ORC["orchestrator: FastAPI + LangGraph kernel graph"]
    IN[intake: tier, goal, data refs, side effects] --> PF[profiler: DataProfile]
    PF --> PL[planner: cookbooks to Plan IR]
    PL --> CP[critic.plan: methodology + pre-registration]
    CP --> G1{{PLAN GATE}}
    G1 --> SC[scheduler: ready steps]
    SC -->|Send fan-out| RS[run_step: agent + tools + checks]
    RS --> SC
    SC --> CR[critic.results: checks + flags]
    CR -->|bounded fix loop| SC
    CR --> RP[reporter: notebook narrative, report, memo]
    RP --> CG[critic.grounding: numbers and claims vs artifacts]
    CG --> G2{{REPORT GATE}}
    G2 --> DL[deliver + librarian: memory, MLflow, optional vault ingest]
    ENG[engine registry: providers, profiles, role bindings, ledger] -.-> RS
    ENG -.-> PL
  end
  RS --> KR
  subgraph KR["knowledge router"]
    NX[(Noetrix :8051 search, evidence_pack, chunks)]
    AR[(ARGUS HTTP API: cited web research)]
    MK[model knowledge, labelled]
    AO[ask owner: interrupt]
  end
  RS --> SB
  subgraph SB["sandboxes: Docker, no network by default"]
    K1[project kernel: Python, R, DuckDB]
    NB[notebook trace: one cell per step]
  end
  subgraph ST["stores"]
    PG[(Postgres: runs, plans, events, ledger, artifacts, checkpoints, step_stats)]
    AS[(ArtifactStore: A:/DS_Agents now, S3 later)]
    DW[(DuckDB + Parquet project warehouse)]
    PH[(Phoenix traces)]
    ML[(MLflow experiments + registry)]
  end
  ORC --- PG
  SB --- AS
  SB --- DW
  ORC --- PH
  RS --- ML
```

Directory layout (`DS_AGENTS_HOME`, default `A:/DS_Agents`):

```
A:/DS_Agents/
├── .env                        secrets only (C8); never read by sandboxes directly
├── config/
│   ├── engines.json            providers / profiles / role bindings (env-var NAMES only)
│   ├── engines.local.json      gitignored overrides
│   ├── settings.yaml           tiers, gates by side-effect level, budgets, tunnel, paths
│   └── sandbox/                image manifests (ds-py, ds-r, ds-dl), egress allow-lists
├── cookbooks/<domain>/<id>.md  YAML front matter + body, versioned, golden tests beside them
├── skills/<name>/SKILL.md      Claude-Code-compatible skills loaded into agents
├── agents/<agent>.yaml         prompt, skill bundle, tool allow-list, role bindings
├── projects/<slug>/
│   ├── project.yaml            goal, data dictionary, decisions log, ERD, owner notes
│   ├── data/{raw,interim,processed}/   raw is immutable; downstream is Parquet
│   ├── warehouse.duckdb        project warehouse (bronze/silver/gold views)
│   ├── notebooks/  features/  models/  reports/  figures/
│   └── memory/                 project memory (decisions, feature registry)
├── runs/<run_id>/
│   ├── plan.v<N>.json  plan.lock.json (hash + pre-registration)
│   ├── events.jsonl  ledger.json  evidence.json  checks.json  eta.json
│   └── artifacts/              step outputs; registry rows in Postgres point here
├── memory/owner.yaml           preferences (R vs Python, libraries, style, risk appetite)
├── memory/episodes/            past plans + outcomes, indexed by data-profile signature
├── var/                        postgres, phoenix, mlflow volumes; logs; cloudflared
├── tools/bin/                  cloudflared etc. (gitignored)
└── src/dsagents/               the package (engines, kernel, plan, cookbooks, sandbox, webapp)
```

## 4. Agent roster

Side-effect levels: **L0** read/compute, **L1** writes the project workspace, **L2** network egress or paid calls, **L3** external writes, deletes, vault ingest. Tiers refer to the active engines profile (`max-quality`: Haiku 5.5 / Sonnet 5.5 / Opus 5.5).

| Agent | Mission | Owned cookbooks / skills | Tools (level) | Default tier (role ids) | Invoked |
|---|---|---|---|---|---|
| `intake` | Classify tier, extract goal, data refs, deadline, side effects; shortlist cookbooks by triggers | skill `intake-signals` | `memory.read` (L0), `cookbook.index` (L0) | cheap (`intake.classify`) | Every message; T0 answers directly via `quick.answer` |
| `profiler` | Build the `DataProfile`: schema, dtypes, missingness, cardinality, time index, candidate target, duplicates, leakage candidates, PII flags | `pp.data_profile`, `dc.pii_license_check` | `sandbox.exec_cell` (L1), `duckdb.query` (L0) | mostly code; cheap for semantic labels (`profile.label`) | Whenever a data ref is present; cached by file digest |
| `planner` | Compile cookbooks + profile + goal + owner prefs into the Plan IR; fill `choice` points; write pre-registration | all cookbooks (read), skill `plan-linter` | `cookbook.compile` (L0), `memory.episodes.search` (L0), `noetrix.search` (L0) | strong (`plan.draft`, `plan.choose`); T3 may bind `plan.draft` to Opus/Fable | T1–T3 |
| `researcher` | Execute knowledge-router legs: Noetrix evidence packs, ARGUS runs, labelled model knowledge; produce `EvidencePack` | `rs.*`, skill `noetrix-navigator`, skill `argus-client` | `noetrix.search/evidence_pack/get_chunk/compare` (L0), `argus.research` (L2), `web.fetch` (L2) | cheap for digest (`research.digest`), strong for synthesis (`research.synthesize`, may bind to `noetrix` provider) | Research steps; any step's `ground:` request |
| `analyst` (profiles `stats`, `ml`, `ts`, `causal`, `nlp`, `viz`, `maths`) | Execute compute steps: EDA, cleaning, FE, tests, models, forecasts, causal estimates, charts, sympy-checked derivations | the `pp.*, fe.*, st.*, ma.*, ml.*, dl.*, nlp.*, genai.*, ts.*, ca.*, vz.*` cookbooks matching its profile; skill bundles per profile (library idioms, pitfalls) | `sandbox.exec_cell` (L1), `duckdb.query/write` (L0/L1), `artifact.read/write` (L0/L1), `noetrix.search` (L0), `mlflow.log` (L1), `calc` (L0) | strong (`analyst.code`, `analyst.explain`); `eda`/`viz` profiles may run cheap | Each analyze/model/visualize step; the profile comes from the step |
| `data_engineer` | Data collection, ETL/ELT, contracts, DQ gates, DB selection, ERD/DDL, warehouse models, SQL optimisation | `dc.*`, `de.*`, `bi.dashboard_spec` (measures/DDL part) | `sandbox.exec_cell` (L1/L2 with egress), `duckdb.*`, `db.external.read` (L2), `db.external.write` (L3), `fs.delete` (L3) | strong for schema design (`de.design`), cheap for ETL code (`de.code`) | Collection/engineering steps; DB-design requests |
| `critic` | Three passes: `critic.plan` (methodology, pre-registration, CV leak-proofness, power), `critic.results` (reads `checks.json` + artifact summaries: assumptions, effect sizes, multiplicity, CV variance, calibration, leakage), `critic.grounding` (every number/claim in the report traces to an artifact or evidence item) | skills `methodology-review`, `leakage-audit`, `report-grounding`; the deterministic `checks` library runs first | `checks.run` (L0), `artifact.read` (L0), `noetrix.search` (L0) | judge (`critic.plan`, `critic.results`, `critic.grounding`); prefers a family different from `analyst`'s; `skip_item` never counts as pass | T2/T3 always; T1 when a check warns |
| `reporter` | Notebook narrative, `report.md`/PDF, decision memo, slide summary, chart captions; cites artifacts and evidence; computes nothing | `rp.*`, `vz.chart_selection` (captions) | `artifact.read` (L0), `render.*` (L1) | strong (`report.compose`), cheap (`report.summarize`) | After `critic.results` passes |
| `librarian` | Write episodic memory, project decisions log, MLflow registration, optional Noetrix ingest of the final report | skill `memory-writer` | `memory.write` (L1), `mlflow.register` (L1), `noetrix.ingest` (L3, gated) | cheap (`memory.write`) | At deliver |

What is an agent vs a skill/cookbook, and why: **agents** differ in stance (planner proposes, analyst executes, critic doubts), tool surface (only `data_engineer` can touch external DBs or delete; only `researcher` has egress by default) and model family (critic ≠ analyst). **Everything domain-shaped** — statistics, probability, maths, ML/DL/RL, NLP/GenAI, time series, causal/A-B, BI/marketing, databases and warehousing, visualisation, MLOps — is cookbook procedure + skill idioms loaded into `analyst` or `data_engineer` per step. A "Statistician agent" would carry the same scipy calls with a thinner context; what makes the statistics right is the test-selector table, the assumption checks and the critic, and those are cookbook and check code. Mathematics is a skill (`ma.*`, sympy in the sandbox) attached to `analyst.maths` and the critic. MLOps is `mo.*` cookbooks executed by `data_engineer`/`analyst.ml` plus the `librarian`'s registry calls. The `ops` concerns (ETA, ledger, events, sandbox lifecycle) are services, not agents.

## 5. Plan IR

```yaml
plan:
  id: run_20261101_ab7f          # also the LangGraph thread id
  schema: 1
  tier: T2
  project: checkout_ab
  goal: "Did the new checkout page lift conversion in exp_42?"
  success_criteria: ["effect estimate with 95% CI", "guardrails checked", "decision memo"]
  owner_prefs: {language: python, style: concise, risk: conservative}
  preregistration:                 # locked at PLAN GATE -> plan.lock.json; deviations are events
    primary_metric: conversion_rate
    hypotheses: [{id: H1, claim: "B > A on conversion", family: two_proportion, alpha: 0.05, sided: two}]
    guardrails: [aov, bounce_rate]
    multiplicity: holm
    stop_rule: fixed_horizon        # peeking makes this 'sequential' with an mSPRT cookbook
    baselines: [naive_difference]
  inputs:
    - {ref: "art://checkout_ab/data/raw/exp_42.parquet", digest: "sha256:…", profile: "art://…/profile.json"}
  budgets: {usd: 2.0, tokens: 400000, wall_s: 1200, sandbox_cpu_s: 600, parallelism: 3}
  engines_snapshot: {profile: max-quality, resolved_at: "2026-11-01T10:00:00Z"}
  gates: {plan: required, report: required, approve_side_effects_from: L2}
  steps:
    - id: s1.profile
      kind: profile
      owner: profiler
      cookbook: pp.data_profile@1.3
      inputs: [exp_42.parquet]
      outputs: [{name: profile, kind: DataProfile, schema: contracts/data_profile.v1.json}]
      tools: ["sandbox.exec_cell:L1", "duckdb.query:L0"]
      checks: [{id: dq.rows_min, args: {min: 100}}, {id: dq.unique_key, args: {key: user_id}}]
      budget: {wall_s: 120}
      retry: {max: 1, on_fail: abort}
    - id: s2.srm
      kind: analyze
      owner: analyst.stats
      cookbook: ca.ab_test_analysis@2.0#srm
      depends_on: [s1.profile]
      outputs: [{name: srm, kind: TestResult}]
      checks: [{id: stat.srm_pass, args: {alpha: 0.001}, on_fail: gate}]   # SRM failure asks the owner; never proceeds silently
    - id: s3.select
      kind: decision                 # deterministic table, no LLM call
      owner: planner
      cookbook: st.test_selector@1.2
      inputs: [profile, preregistration]
      outputs: [{name: method, kind: MethodChoice}]   # {test: two_proportion_z, ci: newcombe, effect: risk_difference}
    - id: s4.test
      kind: analyze
      owner: analyst.stats
      cookbook: st.hypothesis_testing@1.4
      depends_on: [s2.srm, s3.select]
      inputs: [exp_42.parquet, method]
      outputs: [{name: result, kind: TestResult,
                 checks: [stat.effect_ci_present, stat.assumptions_logged, stat.power_reported, stat.multiplicity_applied]}]
      tools: ["sandbox.exec_cell:L1", "noetrix.search:L0"]
      retry: {max: 2, on_fail: degrade, degradation: nonparametric_fallback}
      idempotency_key: "sha256(step spec + input digests)"
    - id: s5.critique
      kind: critique
      owner: critic
      depends_on: [s4.test]
      inputs: [result, srm, checks.json]
      outputs: [{name: verdict, kind: CriticVerdict}]
    - id: s6.report
      kind: report
      owner: reporter
      cookbook: rp.decision_memo@1.0
      depends_on: [s5.critique]
      inputs: [result, verdict, evidence]
      outputs: [{name: memo, kind: ReportMD}, {name: fig_effect, kind: Chart}]
      checks: [report.numbers_traceable, report.claims_cited]
```

Artifact contract (every input/output): `{name, kind, uri, digest, schema?, producer_step, checks_passed[], created_at, size, preview_uri?}`. Kinds are a closed enum (`DataProfile, Table, Model, TestResult, Forecast, CausalEstimate, Chart, Notebook, ReportMD, EvidencePack, ERD, DDL, MethodChoice, CriticVerdict, DQReport`), each with a JSON schema in `contracts/`.

Checks library (deterministic, run by the step runner before any LLM reads results): `schema.*` (pandera), `dq.*` (nulls, duplicates, ranges, referential integrity, freshness, SRM), `stat.*` (normality, variance homogeneity, independence/Durbin-Watson, VIF, power ≥ 0.8 or flagged, effect size + CI present, multiplicity applied), `leak.*` (target in features, future timestamps, split overlap, duplicate rows across splits, performance implausibly above baseline), `model.*` (baseline beaten with CI, CV fold std, train/test gap, calibration error), `fc.*` (rolling-origin backtest present, horizon coverage, Ljung-Box on residuals), `causal.*` (overlap/positivity, balance SMD < 0.1, refutation tests, sensitivity E-value), `report.*` (numbers traceable, claims cited), `repro.*` (seed, environment hash, notebook re-executes). A check has `on_fail: retry | degrade | gate | abort | warn`.

**How a cookbook compiles.** `compile(cookbook, profile, goal, prefs) → steps`: each cookbook `steps:` entry has `when:` predicates over the profile (`profile.target.type == binary`, `profile.n_rows < 5000`), stable ids (`<cookbook>.<step>`), inputs/outputs bound by artifact kind, default tools, checks and budgets. `choice:` blocks enumerate options with a `table:` rule; `llm:` selection is allowed only when the table returns `tie` or `unknown`, and the recorded `MethodChoice` carries `{selected, alternatives, rule_or_rationale}`. The planner LLM at T2/T3 proposes *which cookbooks and in what order* (constrained to catalogue ids, linted into a DAG); it never invents steps. At T1 the intake trigger match picks the cookbook and no planner call happens.

**Deterministic method selection** (examples of tables that live in cookbooks):

- `st.test_selector`: inputs = outcome type, k groups, paired?, n per group, normality (Shapiro p / skewness, with the n > 30 caveat), variance ratio (Levene), outlier share. Rows: continuous, 2 independent → Welch's t by default (never Student's) + Hedges' g with CI; small n and non-normal → Mann-Whitney + Cliff's δ; paired → paired t / Wilcoxon; k > 2 → Welch ANOVA + Games-Howell, or Kruskal + Dunn (Holm); binary, 2 groups → two-proportion z or Fisher when an expected count < 5, Newcombe CI; counts → Poisson/NB GLM with dispersion test; proportions with peeking → mSPRT or Bayesian with expected-loss rule.
- `ml.problem_to_model_family`: target type × n_rows × n_features × categorical cardinality × time index × group structure → baselines (dummy, regularised linear) + GBDT (LightGBM; CatBoost when high-cardinality categoricals); imbalance → PR-AUC, class weights, threshold tuning, calibration; time index → `TimeSeriesSplit`; grouped entities → `GroupKFold`; text → TF-IDF + linear first, transformer fine-tune only above a labelled-size threshold.
- `ts.*`: seasonal naive + ETS/ARIMA baselines (StatsForecast) always; lag-feature GBDT (MLForecast) when exogenous or many series; foundation zero-shot (Chronos-2 / TimesFM 2.5 via Darts) when history is short; hierarchical reconciliation when a hierarchy exists; all compared by rolling-origin backtest.
- `de.db_selection`: workload (OLTP/OLAP/mixed) × shape (relational/document/graph/TS/vector) × volume × concurrency × consistency → Postgres default; DuckDB for local analytics; ClickHouse for high-volume OLAP; MongoDB only for genuinely flexible documents; Neo4j for traversal-heavy graphs; TimescaleDB for TS at scale; pgvector/Qdrant for vectors; every row carries the "why not" column.

## 6. Complexity tiers and routing

| Tier | What runs | Gates | Typical ETA/cost |
|---|---|---|---|
| **T0 answer** | intake → `quick.answer` with a Noetrix `/search` leg when the question is methodological; no plan, no sandbox | none | seconds, cents |
| **T1 single step** | one cookbook, one sandbox cell (plus profile if data is new), deterministic checks, critic only if a check warns | L2/L3 only | 1–5 min |
| **T2 workflow** | planner → `critic.plan` → plan gate → 3–12 steps with fan-out → `critic.results` → report → `critic.grounding` → report gate | plan (auto-approved when under budget and no L2+), report | 10–60 min |
| **T3 project** | phases (research, collection/DE, analysis, modelling, reporting), each a T2 plan; project memory; multiple gates; ARGUS research allowed | per phase | hours–days, resumable |

Classifier signals (intake, cheap model, structured output, every signal logged): data present and size; number of distinct lifecycle phases named; side-effect needs (writes, egress, external DB); novelty (no cookbook trigger match); ambiguity (missing target, metric or scope); explicit owner hints (`/quick`, `/project`, "just", "full"); expected budget from cookbook priors; deadline words. Rules: ≥ 2 phases or any L3 → T3; any sandbox work with a decision at stake → ≥ T2; one cookbook, no decision at stake → T1; no data and a methodological or factual question → T0. **Escalation**: a step fails acceptance twice → add critic and a gate (T1 → T2); projected budget > 150 % of estimate → gate; SRM or leakage flag → gate regardless of tier. **De-escalation**: cached profile + a matching cookbook with ≥ 3 past successes on this data signature → T2 plan auto-approves.

## 7. Knowledge routing policy

Per sub-question, the router (code first, cheap LLM only to label question kind) decides:

1. **Kind**: `empirical` (about this data), `method` (which test/model/design), `procedure` (how to do X in library Y), `definition`, `current_fact` (versions, benchmarks, prices, news), `owner_context` (business meaning, preference, missing files), `derivation` (maths).
2. **Route order**: `empirical` → **compute** (always; never answered from memory). `method`/`procedure`/`definition` → **Noetrix** first (`/search`, preset by question shape: `concept` for definitions and theorem conditions, `code` for the owner's own implementations, `synthesis` via `/evidence_pack` for cross-course questions), then **model knowledge** labelled "unsourced" if the vault is silent after one ladder climb (scope words → preset → wider `top_k` → `parent_context`; stop as the guide says). `current_fact` → **ARGUS** (cited web) when the answer changes with time; otherwise model knowledge labelled with a date caveat. `owner_context` → **ask owner** (one question, options offered). `derivation` → **compute** (sympy) with the vault consulted for the owner's notation.
3. **Budget**: Noetrix ≤ 6 calls per sub-question, ARGUS ≤ 1 run per phase, ask-owner ≤ 1 open question at a time.

Evidence contract: `{id, route: compute|noetrix|argus|model|owner, provenance: authored|source|generated|web|computed|model|owner, citation: {file,pages}|{url}|{artifact,cell}|null, credibility: 0–1, quote, quote_verified, retrieved_at, used_by_steps[]}`. Rules: numbers in reports cite `computed` evidence only; method claims cite Noetrix (`authored` or `source`; `generated` is never evidence, as Noetrix's own docs insist) or ARGUS; model-knowledge claims carry the label in the text, not a footnote; every Noetrix id is dereferenced through `GET /chunks/{id}` before citation; web quotes pass ARGUS's verbatim check. Credibility: Noetrix `source` 0.9, `authored` 0.8 (the owner's own notes can be wrong), ARGUS by its credibility score, computed 1.0 when checks pass, model 0.4.

When sources disagree: **data vs expectation** — the data wins on empirical questions, but a disagreement with the course material is treated first as a pipeline suspect (join, leakage, unit error) and only then as a finding; the report says both. **Course material vs web** on method — present both, prefer the primary source over the blog, mark the evidence `conflict`, and ask the owner only if the choice changes a decision. **Owner preference vs methodology** — the critic states the objection once (e.g. "test until significant" is p-hacking), offers the sound alternative, and records the override as a `protocol.deviation` event if the owner insists.

## 8. Cookbook format

```yaml
---
id: st.hypothesis_testing
version: 1.4
title: Hypothesis test with assumptions, effect size and power
domain: stats            # noetrix domain signal vocabulary: stats, ml, nlp, viz, biz, ts, db, math, swe, prog
triggers: [t-test, compare groups, significant, A/B, difference between]
applies_when: "profile.target.type in [continuous, binary] and goal.kind == compare"
requires: [DataProfile, MethodChoice]
produces: [TestResult, Chart]
steps:
  - id: assumptions
    owner: analyst.stats
    when: "method.family in [t, anova, ols]"
    tools: [sandbox.exec_cell]
    checks: [stat.assumptions_logged]
  - id: run_test
    owner: analyst.stats
    checks: [stat.effect_ci_present, stat.power_reported, stat.multiplicity_applied]
    retry: {max: 2, on_fail: degrade, degradation: nonparametric_fallback}
choices:
  - id: ci_method
    options: [welch, bootstrap_bca, newcombe]
    table: tables/ci_method.csv       # keyed on outcome type and n; 'tie' lets the LLM choose
pitfalls: [student_t_default, peeking, reporting_p_without_effect]
report_template: templates/test_result.md
ground_with: ["hypothesis test selection {method.family} assumptions", "effect size confidence interval"]  # Noetrix queries
tests: [golden/welch_two_sample.yaml, golden/mannwhitney_small_n.yaml]
---
# Body: procedure, decision notes, worked example, interpretation language (SKILL.md-compatible)
```

Initial catalogue (65 ids):

- **Research & scoping**: `rs.problem_framing` (goal → task type, metric, hypotheses, pre-registration draft) · `rs.literature_scan` (Noetrix evidence pack + ARGUS run for a method) · `rs.dataset_discovery` (public datasets/APIs, licence triage)
- **Data collection**: `dc.api_ingest` (pagination, rate limits, schema capture, raw landing) · `dc.web_scrape` (robots/ToS check, polite crawl, table extraction) · `dc.sql_extract` (source DB pull, incremental watermarks) · `dc.file_ingest` (CSV/Excel/Parquet/JSON, encoding and dtype inference) · `dc.pii_license_check` (PII detection, licence class, redaction plan)
- **Data engineering**: `de.data_contract` (pandera/soda contract from profile) · `de.etl_elt_pipeline` (bronze/silver/gold in DuckDB/Parquet, idempotent loads) · `de.data_quality_gate` (DQ score, anomaly thresholds, quarantine) · `de.db_selection` (workload → engine table) · `de.erd_schema_design` (3NF, keys, constraints, indexes, mermaid ERD, DDL) · `de.dwh_kimball` (star schema, grain, SCD types) · `de.dwh_data_vault` (hubs/links/satellites, hash keys) · `de.dwh_requirements` (DWH/ETL requirements and capacity from task + data) · `de.sql_optimization` (EXPLAIN, indexing, partitioning, rewrites)
- **Preprocessing / EDA / features**: `pp.data_profile` · `pp.cleaning` (dedupe, types, outliers IQR/MAD/IsolationForest, units) · `pp.missing_data` (MCAR/MAR/MNAR diagnostics, imputation choice, indicators) · `pp.eda_univariate_bivariate` (distributions, Pearson/Spearman/Cramér's V, target relations) · `fe.feature_engineering` (encoders and scalers inside CV pipelines, dates, text, aggregations, nested target encoding) · `fe.feature_selection` (filter/wrapper/embedded, permutation importance) · `fe.leakage_audit` (target, temporal and split leakage tests)
- **Statistics & probability**: `st.descriptive_summary` (robust summaries, bootstrap CIs) · `st.test_selector` (the decision tree) · `st.hypothesis_testing` · `st.multiple_testing` (Holm/BH tied to pre-registration) · `st.power_sample_size` (means, proportions, survival; MDE curves) · `st.regression_inference` (OLS/GLM diagnostics, robust SE) · `st.bayesian_workflow` (prior predictive, PyMC fit, R-hat/ESS/divergences, posterior predictive, sensitivity) · `st.bayesian_ab` (conjugate models, expected-loss decision) · `st.experimental_design` (randomisation, blocking, factorial, CUPED) · `st.survival_analysis` (KM, log-rank, Cox PH assumptions)
- **Mathematics**: `ma.derivation_check` (sympy-verified derivations, numerical cross-check) · `ma.linear_algebra_numerics` (conditioning, SVD/PCA numerics)
- **ML / DL / RL**: `ml.problem_to_model_family` · `ml.baseline_first` (dummy, linear, GBDT with CV and CIs) · `ml.cv_strategy` (split selector, nested CV for tuning) · `ml.tuning_optuna` · `ml.imbalanced_classification` · `ml.model_evaluation_report` (metrics with CIs, calibration, slices, error analysis) · `ml.explainability` (SHAP/permutation, PDP/ICE, fairness slices, caveats) · `ml.unsupervised_clustering` (k selection, stability) · `ml.dimensionality_reduction` · `dl.tabular_vs_gbdt_gate` · `dl.training_recipe` (PyTorch loop, schedulers, checkpoints, early stopping) · `rl.bandit_policy` (Thompson/UCB, offline evaluation)
- **NLP / GenAI**: `nlp.text_classification` (TF-IDF + linear → transformer decision) · `nlp.topic_modeling` (BERTopic/LDA, coherence) · `nlp.embeddings_similarity` (retrieval eval recall@k) · `genai.rag_pipeline_eval` (chunking/retrieval/generation eval, grounding checks) · `genai.llm_judge_design` (rubrics, bias controls, κ agreement) · `genai.prompt_vs_finetune_decision`
- **Time series**: `ts.diagnostics` (ADF/KPSS, STL, ACF, gaps) · `ts.forecasting_baselines` (seasonal naive/ETS/ARIMA, rolling-origin backtest) · `ts.ml_forecasting` (lags + GBDT, global models, exogenous) · `ts.foundation_zero_shot` (Chronos-2/TimesFM via Darts vs baselines) · `ts.hierarchical_reconciliation` · `ts.anomaly_detection` (residual and changepoint methods)
- **Causal & experiments**: `ca.ab_test_analysis` (SRM, metrics, test, CUPED, peeking policy, guardrails) · `ca.causal_dag_identification` (DoWhy DAG, backdoor/frontdoor) · `ca.observational_effects` (PSM/IPW/DR/DML, balance, refutations, sensitivity) · `ca.uplift_modeling` (meta-learners, Qini/AUUC) · `ca.did_synthetic_control` (parallel trends, event study)
- **BI & marketing**: `bi.kpi_tree_metric_design` · `bi.funnel_cohort_retention` · `bi.clv_modeling` (BG/NBD + Gamma-Gamma, ML CLV) · `bi.attribution` (rules vs Shapley/Markov, caveats) · `bi.mmm` (Bayesian adstock/saturation, holdout validation) · `bi.rfm_segmentation` · `bi.dashboard_spec` (KPI tree → Power BI/Tableau/Streamlit spec, DAX/SQL measures)
- **Visualisation & reporting**: `vz.chart_selection` (question → chart table, accessibility, small multiples) · `vz.statistical_graphics` (CIs, diagnostics, calibration plots) · `rp.notebook_narrative` · `rp.analysis_report` (claims → artifact links, confidence labels, degradation banners) · `rp.slide_summary` · `rp.decision_memo`
- **MLOps**: `mo.packaging_tracking` (MLflow, environment lock, model card) · `mo.monitoring_drift` (PSI/KS, performance plan) · `mo.reproducibility_pack` (seeds, env hash, data snapshots, re-run script)

## 9. Mini App

Screens (hash routes, ARGUS shell): **Runs** (status, tier, ETA band, cost, gate badges) · **Run** (plan DAG as SVG with per-step status/ETA/owner, timeline of events via SSE, degradation banners, cost ledger) · **Plan gate** (editable plan: each `MethodChoice` shows the selected option, the alternatives and the table rule; budgets; pre-registration block rendered prominently; Approve / Edit / Cancel) · **Data profile** (schema table, missingness heat strip, cardinalities, distributions, time-index check, leakage and PII warnings) · **Notebook** (server-rendered, sanitised; every cell tagged with step id, agent, engine, duration; "re-run from here") · **Artifacts** (Parquet preview through DuckDB: first rows + summary; charts as vendored Plotly or PNG; models with metrics, calibration and SHAP plots; ERD as rendered mermaid; reports) · **Evidence** (per sub-question: route taken, items with provenance badges, tap-to-verify showing the Noetrix chunk or ARGUS quote) · **Critic** (checks table pass/warn/fail with explanations, flagged claims, protocol deviations) · **Projects** (data dictionary, decisions log, ERD, memory) · **Cookbooks** (browse, versions, golden-test status) · **Engines** (ARGUS screen reused) · **Settings** (gates by level, budgets, theme).

Key interactions: approve or edit a plan and pick an alternative method from the table; answer an `ask_owner` interrupt with buttons; re-run a step or fork the run from a step (checkpoint fork + sandbox snapshot) to try a competing hypothesis; send artifacts to chat; pin a finding to project memory; request vault ingest of a report (L3 gate); open the Phoenix trace or MLflow run for a step. The Telegram chat gets the ARGUS-style single edited progress card with ETA, the gate buttons, and the final memo with "what I would check next".

## 10. Event log, ETA and observability

Event row: `{run_id, seq, ts, kind, step_id?, agent?, span_id, parent_span_id, data jsonb}`; kinds: `run.{created,tiered,started,gated,resumed,drained,cancelled,finished,error}`, `plan.{drafted,critiqued,locked,deviation}`, `step.{scheduled,started,retry,degraded,finished,failed}`, `tool.{call,result}` (name, level, ms, ok), `llm.call` (role, requested vs served model, tokens incl. reasoning, usd, finish reason), `sandbox.{exec,resource}`, `check.{pass,warn,fail}`, `evidence.{added,verified,conflict}`, `artifact.registered`, `gate.{opened,acted}` (actor telegram/webapp), `eta.update`, `cost.update`. Append-only in Postgres with a JSONL mirror; the Mini App reads `since(seq)` over SSE.

ETA: `step_stats` keyed by (step kind, cookbook id, data-size bucket, engines profile) keeps a rolling window of durations; the estimate is the median with a p20–p80 band; fewer than 3 observations → the cookbook's `expected_duration` prior scaled by size, labelled "prior"; LLM steps add observed tokens/s per engine × the step's token budget; research steps add Noetrix `/stats` latency p95 and ARGUS's own stage timings. Plan ETA = longest path through the DAG; while running, remaining = Σ remaining steps + max(0, current estimate − elapsed), re-published on every `step.finished`. The card reads "ETA 14 min (p80 22 min), from 7 similar steps".

Metrics: per-agent latency percentiles, tokens and USD by role and model, check pass/warn/fail rates by check id, gate rate and time-at-gate, retry and degradation counts by role, sandbox CPU/memory per step, Noetrix/ARGUS call counts and cache hit rate, HITL questions per run. **DS quality signals**: leakage flags raised and resolved, assumption-check outcomes, CV fold variance and train/test gap, calibration error, effect-size CIs reported, multiplicity corrections applied, power at the chosen n, forecast backtest coverage, SRM incidence, DQ score deltas across pipeline stages, PII flags, notebook re-execution match rate.

## 11. Top 10 risks

| # | Risk | Mitigation |
|---|---|---|
| 1 | **Leakage** (target, temporal, split contamination) producing miracle metrics | profiler leakage candidates; `leak.*` checks before any model step; time-based and group splits chosen by table; critic rejects results above the implausibility threshold vs baseline |
| 2 | **p-hacking / forking paths** | pre-registration locked at the plan gate; every test run is logged; multiplicity correction is a check, not advice; deviations are visible events |
| 3 | **Hallucinated statistics** in prose | numbers only from artifacts; `critic.grounding` verbatim number matching; unlocated numbers are cut and listed |
| 4 | **Wrong test or model choice** | deterministic selectors with assumption checks; degradation to non-parametric when assumptions fail; critic of a different family reviews the choice |
| 5 | **Overfitting and optimistic CV** | nested CV for tuning; held-out set untouched until the report; fold variance and train/test gap as signals; baselines with CIs |
| 6 | **Prompt injection** via dataset cells, docs, web pages | data-as-data delimiting; per-step tool allow-lists; L2/L3 gates; critic flags instruction-like content |
| 7 | **Sandbox escape or data loss** | hardened containers, no network by default, immutable `data/raw`, nightly snapshot of `A:/DS_Agents` recommended in settings |
| 8 | **Cost blow-ups and rate-limit collapse** (the degraded ARGUS run) | ledger caps per tier and step; fallbacks; judge roles never on the free proxy by default; Batches API for offline judging; caching of cookbook prefixes |
| 9 | **Irreproducibility** | seeds, environment hash, plan hash, artifact digests, notebook re-execution check; `repro.*` checks gate the report |
| 10 | **Windows/Docker friction** (mounts, performance, GPU) | hot cache volume, M1 smoke benchmarks, documented WSL2 settings; the VPS path removes it |

Also tracked: owner over-trust in polished output (confidence labels, "not checked" banners); Noetrix single-replica contention (client caps, caching, replica path).

## 12. Evaluation plan

**Suites** (local bench, `bench/`): `quick-qa` (30 T0 questions from the owner's courses, graded against Noetrix-cited answers); `single-step` (40 T1 tasks: run this test, profile this file, plot this); `workflow` (25 T2 tasks: EDA + baseline, A/B analysis, forecasting backtest, causal estimate, ERD from requirements); `project` (5 T3 tasks with DE and reporting); `traps` (20 datasets with planted leakage, Simpson's paradox, non-stationarity, SRM, peeking bait, duplicated rows across splits); `external` (subsets of DSBench, DA-Code, InfiAgent-DABench, DataSciBench and DAComp, re-run quarterly as a sanity check against the field). Golden tasks are mined from the owner's homework and capstone material already in Noetrix, so the references are the owner's own graded work.

**Rubrics**: task success (exact or within tolerance against the reference), methodology (0–5 per dimension: test/model choice, assumptions, CV, effect sizes and CIs, multiplicity, interpretation), grounding (verified citations ÷ citations; numbers traceable), reproducibility (notebook re-executes to the same digests), operability (cost, wall time, HITL questions, degradations). **Judges**: deterministic checks first; LLM judges from a family different from the analyst's (ARGUS rule), with judge agreement reported (κ); plan determinism asserted by hash equality across repeated compiles. **Statistics**: paired comparisons with fixed-seed bootstrap intervals and McNemar for binary outcomes (Noetrix bench discipline); a dev split for tuning and a sealed test split opened only at releases, with an opening ledger. **Regression gates in CI**: cookbook golden tests 100 %; plan determinism 100 %; `traps` recall of planted problems ≥ 90 %; suite success not below baseline by more than 2 points on the paired interval; cost per suite within budget.

## 13. Three questions for Opus

1. **Roster**: if you propose persona agents per DS domain (statistician, ML scientist, DBA…), name one capability a `time_series` persona adds that an `analyst.ts` profile with a TS skill bundle and a deterministic forecasting selector cannot — and account for the context dilution, the extra hand-offs and the judge-diversity cost each persona introduces.
2. **Determinism**: if your planner lets an LLM choose methods free-form, how do you guarantee that the same data profile and goal yield the same test or model family, and what in your design prevents the garden of forking paths without a pre-registration block locked at the plan gate?
3. **Harness**: if you choose the Claude Agent SDK or Managed Agents for execution, how do you honour C4 (free proxy, Ollama, any backend) and the critic-family rule, and where does the run resume when an SDK session dies mid-plan? If instead you map one LangGraph node per agent, how does a plan compiled from cookbooks fit a static topology?

## 14. Gemini Argon reconciliation

| Proposal in the Argon log | Verdict | Why |
|---|---|---|
| LangGraph hierarchical supervisor + sub-graphs | **Adapt** | LangGraph yes, but as a fixed kernel interpreting a Plan IR; a supervisor that routes by keyword (the Turn 1 router) or by LLM choice is exactly the non-determinism we are removing. |
| aiogram 3 + local Bot API server (2 GB uploads) | **Reject / later** | PTB reuse (D2). Datasets do not travel through Telegram; they live under `A:/DS_Agents` or are fetched. A local Bot API server can come later for large report files. |
| 13-persona roster (Data Quality Auditor, Model Governance & Explainability, LLMOps/RAG specialist, Tech Writer, …) | **Adapt** | The *responsibilities* survive as cookbooks and checks: Auditor → `profiler` + `dq.*`/`leak.*` checks; Governance → `ml.explainability` with fairness slices + critic; LLMOps/RAG → `genai.*` cookbooks; Tech Writer → `reporter`. The personas as separate agents are rejected (D6). |
| Forum topics per department + `#live-trace-logs` | **Adapt** | One owner, one private chat, one Mini App: the trace stream is the event log in the Run screen, not chat spam. Forum topics can map to *projects* (one topic per project) in a later milestone, never to departments. |
| Out-of-band artifact bus (DuckDB + Arrow/Parquet, `artifact://` URIs) | **Adopt** | It is the `ArtifactStore` + project warehouse + `art://` URIs of D4; rows never enter prompts. |
| Hard guardrails: no raw rows in prompts; never compute maths in text (sympy/scipy calls); least-privilege tools; never evaluate on training data; leakage checks; assumption checks before parametric vs non-parametric | **Adopt** (one adaptation) | All six are plan-level invariants and checks here. The "`r > 0.98` means leakage" rule is adapted: a correlation threshold is one signal in `fe.leakage_audit`, since it misses temporal leakage and flags legitimate features. |
| Noetrix per-department presets, cheapest-first ladder, DECOMPOSE→SEARCH→SYNTHESIZE→VERIFY | **Adapt** | Presets follow *question shape*, not department (Noetrix's own table). The ladder is adopted with corrections: `/search` returns `sources`, not `results`/`chunks`; `min_score` exists only on `/evidence_pack` and is in reranker units (no cross-preset 0.35 threshold is meaningful); no preset turns HyDE on (`synthesis` does not either), HyDE is flipped once for prose questions only; climb once, then say "not in the vault". The loop itself is the Noetrix leg of §7. |
| `GET /stats` for live corpus shape; `/compare`; stable chunk ids + `GET /chunks/{id}` pointers | **Adopt** | `/stats` (corpus by domain/file type + endpoint latency p50/p95) feeds both scope discovery and ETA; `/outline` and `/schema` are read too. Evidence items carry ids and are dereferenced late (§7). `/compare` is used by the researcher when a preset choice is unclear; it compares membership and rank, not scores. |
| MCP permission tiers mapped to Telegram approval buttons | **Adopt** | Mapped onto side-effect levels: `read` → L0 auto, `mutating` (ingest, settings) → L3 gate, `destructive` → L3 gate with the exact list echoed, through the same gate UI as every other L3 action. |
| `.canvas` ERD / causal-graph editing in the vault | **Adapt** | ERDs and DAGs are first-class artifacts (mermaid/DDL/DoWhy graph) rendered in the Mini App; exporting them to `.canvas` is an optional L3 vault write via the console API, not the primary representation. |
| Model tiering (Haiku/mini for router, SQL, writer; reasoning models for stats/ML) | **Adapt** | Same idea via the engines profiles, with current model ids (Haiku 5.5 / Sonnet 5.5 / Opus 5.5); the writer is *strong*, not cheap, because the report is the product. |
| Reply-to-message forks the checkpoint ("time travel") | **Adapt** | Fork-from-step lives in the Mini App with a sandbox snapshot; Telegram replies are too ambiguous as a control surface. |
| Token-efficiency figures (33,700 vs 4,800 tokens) | **Reject as numbers, keep the principle** | Unverified; context isolation per step is adopted anyway. |
| Hermes Agent, DeepSeek `dsh`/Cordis, CrewAI, TaskWeaver, `telegram-ai-agent` | **Reject** | Hermes/`dsh` claims are unverified; CrewAI/TaskWeaver add role chatter or a second planner; none meets C4 + durable gates better than the LangGraph kernel. Skills-on-disk, the one good idea in Hermes, already exists as `skills/`. |
| PaddleOCR wake-on-photo, Laya reranker switching during GPU training | **Later** | Real Noetrix features, but ops conveniences; photo-to-vault ingest is an L3 action for a later milestone, and reranker switching is a Noetrix setting the owner controls. |
