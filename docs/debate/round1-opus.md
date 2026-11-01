# Round 1: Opus proposal (platform and reliability lens)

> Debater A (Opus 5.5), 2026-11-01. Sources: `docs/research/context-pack.md`, the ARGUS and Noetrix repositories (read-only), the Gemini "Argon" log, and `report_2.md` (leads only).
> **Checked 2026-11-01:**
> - PyPI: `langgraph` 1.2.19; `langgraph-checkpoint-postgres` 3.2.0 (2026-10-14, psycopg ≥ 3.2); `python-telegram-bot` 22.8, which supports Bot API 10.0. Telegram itself is at Bot API 10.3 (2026-08-24).
> - Docker's WSL guidance: bind mounts are much faster from the Linux filesystem, and inotify events arrive only from it.
> - Cloudflare quick tunnels: 200 requests in flight, no SSE, no uptime promise, "testing and development" only.
> - A local Bot API server downloads without a size limit and uploads up to 2000 MB.
> - Tailscale Funnel: beta, ports 443/8443/10000 only, bandwidth-limited.
> - Noetrix `VERSION` is 0.32.0.

---

## 1. Executive verdict

1. **Linux is the runtime, Windows the host.** All backend processes are Linux containers in one Compose project on Docker Desktop/WSL2. Docker's disk image moves to `A:\DS_Agents\runtime\docker-data`, so hot state sits on ext4 under the root (C1). Owner-facing outputs are published to `A:\DS_Agents\workspace` as copies written once.
2. **Five services plus kernels:** `gateway` (PTB long polling, the only poller), `api` (Mini App and SSE), `orchestrator`, `sandboxd` (the only Docker client) and `postgres`. `cloudflared` serves the Mini App only; chat never needs the tunnel.
3. **PostgreSQL 17 is the only system of record:** runs, plans, journal, events, ledger, gates, queue and outbox. No Redis, Temporal or SQLite.
4. **Plans are data:** a typed Plan IR compiled deterministically from versioned cookbooks. The LLM selects and sets parameters; the compiler validates.
5. **The run engine is a level-triggered reconciler**, not an LLM supervisor and not a compiled graph. It schedules steps as others complete, blocks only a gated branch, fences leases, recovers from crashes and sleep, replays from the journal and forks from any step.
6. **Steps run in a thin tool loop** over the ported ARGUS engine registry, plus a native Anthropic driver (structured outputs, strict tools, caching, effort, fallbacks, append-only history).
7. **Eight agents and about 25 skill packs.** Domains are skills; a separate agent exists only where permissions, authority or independence differ.
8. **Sandboxes are hardened per-project Jupyter kernels** (Python and R) with no egress. A kernel is a cache: state passes through artifacts, and every cell is recorded in a notebook.
9. **Knowledge routing is rule-based first.** A route table picks Noetrix, compute, ARGUS, light web, model knowledge or the owner; results become Evidence Bundles. Every number in a deliverable must trace to a computation or a citation.
10. **Noetrix and ARGUS are reached over typed HTTP** with probes, semaphores and circuit breakers. MCP is an adapter, not the hot path.
11. **Every interaction is a run:** a gapless event log, a ledger that reserves budget before each call (caps per call, step, run and day), and ETAs computed from history.
12. **The Mini App is ARGUS's console stack** plus DAG, plan-diff, artifact, evidence and ops screens. It uses SSE over a named Cloudflare Tunnel; polling and Tailscale Funnel are the fallbacks.
13. **Security comes from the structure:** one allow-listed owner, per-container secrets, side-effect levels L0–L4 with gates, fetched content treated as data, and a data policy per project enforced where data enters a prompt.
14. **Eleven milestones with frozen contracts.** T0/T1 are usable at M4 and T2 at M5.

---

## 2. Decision table D1–D20

| # | Choice | Strongest reasons | Rejected (why) | Main risk → mitigation |
|---|---|---|---|---|
| **D1 Harness** | **An in-house reconciler on Postgres:** a pure `schedule(plan, state) → actions`, step leases, a call journal. **A thin step runtime:** a manual tool loop over `dsa.engines.complete()`. LangGraph stays off the critical path (optional `executor: langgraph`). `executor: claude_agent_sdk` is reserved for code-writing steps in a kernel (M9, behind a flag). | (1) A step DAG needs steps scheduled as others complete, and gates that block one branch. LangGraph supersteps are barriers, and `interrupt()` pauses the whole graph. (2) One queryable source of truth instead of opaque checkpoints plus a second log; replans change data, not topology. (3) Level-triggered reconciliation survives crashes and sleep by construction and is provider-neutral (C4). | **LLM supervisor or a graph compiled from the plan:** barriers, broken checkpoints on replan, two sources of truth. **Agent SDK / Managed Agents as the core:** Claude-only; the hosted sandbox can't see `A:`. **CrewAI/AutoGen:** control flow driven by conversation. **OpenAI Agents SDK/ADK:** tied to one provider. **Pydantic AI:** a second model layer. **Temporal:** a server to operate. **DBOS:** plan B. | **Engine bugs** → about 1.2k LOC; property-based tests over random completion orders; kill -9 at every journal boundary; Temporal-shaped semantics keep a port possible. |
| **D2 Telegram** | **python-telegram-bot 22.8**, long polling (`timeout=50`, limited `allowed_updates`), one `gateway`, a new bot token. | Reuses ARGUS's tested bot code. Polling needs no inbound path, so chat survives tunnel loss and sleep. One poller is easy to enforce. | **aiogram 3:** nothing to reuse. **Webhook on the PC:** puts the tunnel on the critical path. **MTProto user-bots:** risk to the account. | **PTB lags the Bot API** (10.0 vs 10.3) → core methods only; `do_api_request` for gaps. |
| **D3 Topology** | `postgres`, `gateway`, `api`, `orchestrator`, `sandboxd`, `kernel-*`, `cloudflared`; `phoenix`/`mlflow` optional. **Queue:** a Postgres `run_queue` (`SKIP LOCKED`, 60 s lease, `lease_epoch` fencing, `NOTIFY`) plus `commands` and `outbox`. Concurrency: 2 runs plus an interactive lane; 3 steps per run; resource gates (`llm:<provider>`, `noetrix`=4, `argus`=1, `sandbox_mem_gb`, `gpu`=1). | Failures stay separate (bot, tunnel, runs). Enqueue, status and event commit **in one transaction**. A run waiting at a gate holds no worker. | **One process:** an ARGUS weak point. **Redis/Celery:** a second store. **Temporal:** too heavy. **Procrastinate:** we want leases and gates in our own transaction. | **Leases confused after sleep** → the database clock only; fenced writes; sleep and kill tests in M2. |
| **D4 Persistence** | **PostgreSQL 17** (`pgvector/pgvector:pg17`). A **CAS** for blobs; **lake** Parquet files written once; a **DuckDB** per project over medallion zones. An `ArtifactStore` protocol (`LocalStore`, later `S3Store`) with URIs `art://<project>/<sha256>`. | One transactional store. Content addressing gives deduplication, lineage and an S3 migration that is just a copy. DuckDB and Parquet are the artifact bus: pointers, not rows. | **SQLite:** contention between processes. **Postgres on a Windows bind mount:** fsync and ownership failures. **MinIO on the PC:** premature. | **One store for everything** → nightly `pg_dump` plus a CAS manifest; restore drill in M10. |
| **D5 Sandbox** | `sandboxd` creates per-project kernels from digest-pinned images (`ds-py`, `ds-py-ml`, `ds-py-gpu`, `ds-r`). A **kernel agent** (HTTP over `jupyter_client`) records every cell to `.ipynb`. Hardening is fixed per profile: internal network, non-root, read-only root, no capabilities, resource limits. New packages only via a gated build of a derived image. | Real isolation. The LLM names a profile, never flags or mounts. Kernels are caches, so OOM and sleep are survivable, and notebooks are the reproducibility record. | **Kernel/Enterprise Gateway:** Jupyter's WebSocket protocol inside the orchestrator. **venvs:** no isolation. **Pyodide:** no native wheels. **E2B/Daytona/Claude code execution:** data leaves the PC. | **WSL2 memory** (Noetrix holds ~4.2 GB) → `.wslconfig` cap, memory admission control, idle reaper, one retry on a larger profile after OOM. |
| **D6 Roster** | **8 agents** with about 25 skill packs (§4); the critic on a different model family. | Agents differ by permissions, authority or independence, not subject. Skills load on demand and bring checks. Fewer hand-offs. | **13+ personas:** differ only in prompts. **One generalist:** no independent review. | **A god-agent `analyst`** → skills and tools allow-listed per step. |
| **D7 Plan IR** | A pydantic v2 IR (§5): immutable revisions with RFC 8785 digests, a deterministic compiler, a validator, idempotency keys, replay, fork and resume. | Plans can be inspected and resumed (C7); "deterministic" is defined precisely. | **Chat plans.** **LLM code as the plan.** **Airflow/BPMN.** | **Rigid for novel tasks** → typed `free` steps, always gated. |
| **D8 Tiers** | T0–T3 (§6); a Haiku 5.5 concierge plus deterministic features; owner flags override. | Cost scales with value; T0/T1 skip the planner. | **One depth for everything.** **Keyword router.** | **Misclassification** → move up a tier when confidence < 0.6, offering the cheap option. |
| **D9 Knowledge** | A route table per sub-question type, Evidence Bundles, conflict records, questions to the owner with defaults (§7). | Deterministic and auditable; matches the Noetrix and ARGUS trust contracts. | **Always RAG, always web, or model only.** | **A confidently wrong route** → route and reason recorded; critical claims need non-model evidence. |
| **D10 Cookbooks** | YAML with structured `when:` conditions, JSON-Schema contracts, Python checks, semver plus digests, golden tests; a catalogue of 44 (§8). | Diffable, testable, compilable; the owner adds cookbooks without code. | **Python DSL, Jinja, prompt-only playbooks.** | **Catalogue rot** → goldens in CI; success and cost shown in Ops. |
| **D11 Engines** | Copy ARGUS `engines/` into `dsa/engines/` with DS roles. Add `kind: anthropic_native` (`anthropic` SDK 1.x) and `kind: noetrix` (`/query`, restricted roles). Profiles: `free-proxy`, `balanced`, `max-quality`, `local`, `private-local`. | Proven failure policies and CallRecords; pinned snapshots make resumes reproducible. The native driver adds what the OpenAI-compatible layer drops (`response_format` ignored; no caching, effort or fallbacks). | **litellm:** a security advisory; ARGUS excluded it. **LangChain wrappers:** ARGUS left them. | **Claude 5.5 rejects edited history on newer accounts** → the runtime only appends and summarises tool output *before* appending. **Code drift** → package extraction at M10. |
| **D12 Observability** | The Postgres event log is the source of truth. OpenTelemetry → optional **Phoenix**. **MLflow 3** mirrors experiment records. SQL-view metrics plus a Prometheus endpoint. | One log drives both UX and audit; heavy stacks stay optional. | **Langfuse v3:** ClickHouse, Redis and S3 on a PC. **LangSmith:** cloud. | **Event bloat** → payloads in the CAS; partitions. |
| **D13 Mini App** | ARGUS console port with SSE read through `fetch` and a polling fallback (§9). | No Node toolchain; proven auth and CSP; resumes by `seq`. | **SPA frameworks:** a build chain. **WebSockets:** not needed. **`EventSource`:** cannot send `Authorization`. | **WebView quirks** → automatic polling; spike on 3 clients. |
| **D14 Tunnel** | **Cloudflare named tunnel** → `api:8790`; deep-link `web_app` buttons; **Tailscale Funnel** fallback; admin UIs on 127.0.0.1 only. | Stable host, SSE, no 200-request cap; chat doesn't depend on it. | **Quick tunnel:** rotating host, no SSE. **ngrok:** paid domains. **Port forwarding.** | **Endpoint abuse** → only 3 paths routed, a session required, WAF rate limit. |
| **D15 ARGUS** | HTTP client of its console API plus 3 small ARGUS work packages (service token, `origin=dsa`/`notify_chat=false`, auto-approve flags); gate `argus`=1. | Process isolation; the API exists; its trust model stays intact. | **Import:** dependency clash. **MCP:** no server. **Shared queue:** couples databases. | **Busy or out of quota** → a queue with an ETA; unjudged findings at low credibility. |
| **D16 Noetrix** | A typed async HTTP client (`/search`, `/evidence_pack`, `/chunks/{id}`, probes), semaphore 4, a per-run cache, a circuit breaker; the token only in the orchestrator; scale-out by an endpoint list. | Typed parameters; the caller owns backpressure; Noetrix names `/search` the agent call. | **MCP on the hot path:** an extra process hop and session state. **Anthropic MCP connector:** can't reach 127.0.0.1. | **One ~3.3 GB single-writer replica saturates** → coalescing, caching, batching; read-only replicas later. |
| **D17 Security** | One allow-listed owner; `initData` → 12 h session; per-container secrets; `sandboxd` the only Docker client; levels L0–L4 with gates; a data-policy egress filter; pinned images. | Layered defence against injection-driven tool misuse, exfiltration and leaked secrets. | **Model judgement for side effects.** **Secrets in config.** **Docker socket in the orchestrator.** | **Injection** → no ungated high-impact tools; contracts constrain outputs; the critic flags deviations. |
| **D18 Evaluation** | 40+ hermetic tasks on synthetic ground truth; deterministic checks first, then a judge from another family; journal replays as CI goldens; regression gates. | "Green tests ≠ a working bot"; synthetic truth makes correctness checkable. | **Vibe checks; judge-only scoring.** | **Judge bias** → diversity warning, owner-labelled calibration. |
| **D19 Deploy** | **Stage 1:** the PC. **Stage 2:** control plane on a VPS, workers on the PC over Tailscale. **Stage 3:** AWS (EKS with a gVisor pool, RDS, S3). | Leases make workers independent of location; the bot is always reachable. | **k3s on the PC.** **Fargate for kernels.** | **Partitions** → workers stop when they lose a lease; the outbox retries. |
| **D20 Build** | 11 milestones with frozen contracts and one owner per work package (§12). | Repeats what worked for ARGUS v4. | **Big-bang build.** | **Drift** → frozen contracts, Opus reviews, golden replays. |

---

## 3. System diagram and directory layout

```mermaid
flowchart LR
  subgraph TGC["Telegram cloud"]
    BOTAPI["Bot API"]
    WEBVIEW["Mini App WebView"]
  end
  CFE["Cloudflare edge - named tunnel ds.owner-domain"]
  subgraph HOST["Owner Windows PC"]
    subgraph VM["Docker Desktop WSL2 VM - compose project dsagents"]
      subgraph CORE["network dsa_core"]
        GW["gateway<br/>PTB long polling, sole poller"]
        API["api :8790<br/>aiohttp, Mini App, SSE"]
        ORC["orchestrator<br/>reconciler, step runtime, engines,<br/>knowledge clients, publisher, outbox"]
        SBXD["sandboxd :8791<br/>sole docker.sock holder"]
        PG[("postgres :5432<br/>runs, plans, journal, events,<br/>ledger, run_queue, outbox, gates")]
        CFD["cloudflared"]
        OBS["phoenix :6006, mlflow :5000<br/>profile obs"]
      end
      subgraph SBXNET["network dsa_sbx_project - internal, no egress"]
        KPY["kernel ds-py, agent :8800"]
        KR["kernel ds-r, agent :8800"]
      end
      VOLS[("ext4 named volumes<br/>dsa_pg, dsa_cas, dsa_projects")]
    end
    subgraph NATIVE["Windows native - existing services"]
      ARGUS["ARGUS :8787"]
      NOETRIX["Noetrix :8051 :8052 :8053"]
      FREELLM["FreeLLMAPI :3001"]
    end
    NTFS[("A:/DS_Agents/workspace<br/>published views and inbox")]
  end
  PROVIDERS["LLM providers: Anthropic, OpenAI, Gemini, Groq, OpenRouter, Ollama"]
  WEB["Web, public datasets, owner databases"]

  GW <-->|getUpdates and send| BOTAPI
  WEBVIEW -->|HTTPS| CFE
  CFE --> CFD
  CFD --> API
  GW --> PG
  API --> PG
  ORC --> PG
  PG -. NOTIFY .-> GW
  PG -. NOTIFY .-> API
  ORC -->|profile name only| SBXD
  SBXD -->|create, exec, reap| KPY
  SBXD --> KR
  KPY --- VOLS
  KR --- VOLS
  PG --- VOLS
  ORC -->|typed HTTP, semaphore 4| NOETRIX
  ORC -->|service token, gate 1| ARGUS
  ORC --> FREELLM
  ORC --> PROVIDERS
  ORC -->|SSRF-guarded fetch| WEB
  ORC -->|publish, write once| NTFS
  ORC -. OTLP .-> OBS
```

**Reaching Noetrix and ARGUS.**

- **Noetrix in its own Compose project:** a shared external network `dsa_knowledge`, calls to `http://rag:8051`, and `rag` added to Noetrix's `security.allowed_hosts`.
- **Native services:** calls to `host.docker.internal`, added to the same allow-list.
- **M0 spike:** checks that this reaches services bound to Windows loopback.

```text
A:\DS_Agents\                      DS_AGENTS_HOME (configurable)
├─ app\                            git checkout: compose.yaml, src\dsa\, images\, cookbooks\, skills\, bench\
│  ├─ .env                         secrets only (gitignored, C8)
│  └─ config\                      dsa.yaml · engines.json · engines.local.json (gitignored) · policies.yaml
├─ runtime\
│  ├─ docker-data\                 Docker Desktop disk image (VHDX) holding the ext4 volumes:
│  │                               dsa_pg · dsa_cas · dsa_projects\<slug>\{raw,bronze,silver,gold,work,notebooks,warehouse.duckdb}
│  └─ logs\                        rotated JSON logs per service · cloudflared.log
├─ workspace\                      NTFS, owner-facing (published copies, written once)
│  ├─ inbox\                       drop files → /ingest copies them into the CAS, then moves them to inbox\done\
│  └─ projects\<slug>\             PROJECT.md · runs\<run_id>\{plan.yaml, report.*, evidence.json, notebooks\, figures\, manifest.json} · data\ · models\
└─ backups\                        pg_dump (14 nightly) · CAS manifests
```

**Storage rules.**

- **The source of truth is the CAS plus Postgres;** `workspace\` is a view. Edits there return only through `/import`.
- **Moving Docker's disk image** is a global Docker Desktop setting, so Noetrix's volumes move too. ADR-0002 records the owner's call.
- **The M0 benchmark** may allow `workspace_mode=bind`: project files kept directly on NTFS. Postgres always stays in a volume.
- **Nothing lives in a synced folder** (an ARGUS lesson).

---

## 4. Agent roster

**What counts as what.**

- **Agents** (8): roles with their own decision authority, tool profile and model binding.
- **Skills:** versioned competence packs (a `SKILL.md` body plus deterministic `checks/`, `templates/` and `rubrics/`), loaded into whichever agent runs a step.
- **Cookbooks:** workflow templates that compile into plan steps.
- **Code, not agents:** the reconciler, compiler, validator, checks, ETA estimator, ledger, PII and licence scanners, egress filter, publisher and `sandboxd`.

Statistics, probability, maths, ML, deep learning, NLP, time series, causal inference, BI and visualisation are **skills**. They share one permission profile (sandbox compute plus artifacts), so separate agents would differ only by prompt while adding hand-offs and routing errors.

Side-effect levels: **L0** internal · **L1** read external · **L2** write within the project · **L3** write external (gated) · **L4** destructive (confirmed per action).

| Agent | Mission | Owned skills / cookbooks | Tools (level) | Default model (`balanced`) | Invoked when |
|---|---|---|---|---|---|
| `concierge` | Triage, tier, parameter extraction, T0 answers, batching questions to the owner | `intake.triage`; `knowledge.vault_answer` | catalog.search (L0), memory.search (L0), noetrix.search (L1, T0 only) | Haiku 5.5, `low` | Every inbound message |
| `planner` | Choose cookbooks and parameters; compile and validate; budget and ETA; replan | `planning.*`; the catalogue | plan.compile, plan.validate, eta.estimate, catalog.search (L0) | Opus 5.5, `medium` (`high` for T3) | T2/T3 start; replans; T1 only when no single-step cookbook fits |
| `researcher` | Knowledge routing, Evidence Bundles, literature | `knowledge.routing`, `noetrix.navigator`, `lit.review`; `research.*` | noetrix.* (L1), web.search/fetch (L1), argus.research (L1, budgeted), evidence.write (L2) | Haiku 5.5 for routing; Sonnet 5.5 for synthesis | Knowledge steps; `knowledge.ask` from any agent |
| `data_engineer` | Acquisition, licence/PII, contracts, ELT, data quality, DB selection, ERD/DWH | `de.*`, `dq.*`, `db.*`, `dwh.*`; `data.*`, `de.*`, `db.*`, `dwh.*` | data.fetch_url (L1), data.sql_read (L1), sandbox.exec (L2), lake.write_table (L2), data.sql_write (L3) | Sonnet 5.5, `medium` | Data and DB steps |
| `analyst` | EDA, features, statistics, maths, ML/DL/NLP/time series/causal/BI execution | `eda.*`, `stats.*`, `prob.*`, `math.*`, `ml.*`, `dl.*`, `nlp.*`, `ts.*`, `causal.*`, `bi.*`, `mkt.*`, `viz.*` | sandbox.exec py/r (L2), artifact.write (L2), math.verify (L0), knowledge.ask (L1), gpu.request (L2) | Sonnet 5.5, `medium`; Opus 5.5 `high` for T3 modelling | Most compute steps |
| `mlops` | Reproducibility bundles, packaging, experiment mirror, monitoring plans | `mlops.*`; `mlops.handoff` | sandbox.exec (L2), mlflow.mirror (L2), image.build (L3), git.export (L3) | Sonnet 5.5 | Hand-off steps |
| `writer` | Reports, slides, Telegram summaries; enforces the claim → evidence contract | `report.*`, `viz.storytelling` | artifact.read, evidence.lookup (L0), report.render (L2) | Sonnet 5.5; Opus for T3 summaries | Deliverable steps |
| `critic` | Independent review of plans, methodology (validity, leakage, assumptions) and grounding | `review.stats`, `review.ml`, `review.de`, `review.grounding` | artifact.read, evidence.lookup, math.verify (L0); sandbox.exec on a read-only mount (L2) | A strong model from another family if configured, else Opus 5.5 `high` with a warning; Fable 5.1 on `max-quality` for T3 | Plan gate (T2+), steps marked `critic`, report gate |

Fable 5.1 requires 30-day data retention, so it is excluded for `local_only` and no-retention projects.

---

## 5. Plan IR

```yaml
plan:                               # one immutable revision; digest = sha256(RFC 8785 canonical JSON)
  id: pln_01JCA3…                   # ULID
  run_id: run_01JCA3…
  project: churn-q4
  revision: 2
  parent_revision: 1
  reason: "critic: switch to time-aware split"
  tier: T2
  goal: "Predict 90-day churn, explain drivers, propose 3 retention actions"
  data_policy: redacted             # cloud_ok | redacted | local_only
  pins:
    engines_snapshot: eng_7f3a…     # resolved profile → role → model (ARGUS EnginesSnapshot)
    cookbooks: [{id: ml.tabular_classification, version: 1.3.0, digest: "sha256:c0ff…"}]
    skills: {ml.validation_design: 1.1.0}
    images: {ds-py: "sha256:9e1d…"}
    seed_root: 7341                 # step seed = H(seed_root, step_id) → numpy/torch/sklearn
  params: {target: churned_90d, time_column: snapshot_date, metric: pr_auc}
  inputs:
    - {name: customers, kind: dataset.tabular, ref: "art://churn-q4/9b1e…", contract: tabular.v1}
  budgets: {usd: 3.00, tokens: 2500000, wall_s: 5400, sandbox_cpu_s: 7200, noetrix_calls: 60, argus_runs: 0}
  policy: {auto_approve: {max_usd: 1.00, max_side_effect: L2}, degrade_banner_after: 2}
  steps:
    - id: ml.split                  # <cookbook>.<step>, or free.<n>
      title: Validation design
      kind: agent_task              # agent_task | tool | knowledge | gate | map | reduce | free
      agent: analyst
      skills: [ml.validation_design]
      origin: {cookbook: ml.tabular_classification, step: split}
      depends_on: [eda.profile]
      inputs:  [{name: dataset, from: eda.profile.clean}]
      outputs:
        - {name: split_spec, kind: spec.json, schema: split_spec.v1}
        - {name: holdout_fingerprint, kind: hash}
      tools: [sandbox.exec.py, artifact.read, knowledge.ask]     # must be a subset of the analyst profile
      side_effect_max: L2
      acceptance:
        - {check: json_schema, output: split_spec}
        - {check: py, ref: ml/checks/no_temporal_leakage.py, args: {time_col: $params.time_column}}
        - {check: critic, rubric: ml/rubrics/validation.v1, min_score: 0.7, blocking: false}
      budget: {usd: 0.25, tokens: 120000, wall_s: 600, tool_calls: 20}
      retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
      on_exhausted: replan          # replan | degrade:<name> | skip | ask_owner | abort
      eta_prior: {p50_s: 90, p90_s: 240}
    - id: ops.write_scores
      kind: tool
      tool: data.sql_write          # L3 ⇒ the compiler inserts this gate
      depends_on: [ml.score]
      inputs: [{name: scores, from: ml.score.scores}]
      gate: {when: before, kind: approve, default: reject, timeout_s: 86400,
             prompt: "Write 12,840 rows to warehouse.churn_scores?"}
```

**How a cookbook compiles into steps.** Only the first stage uses an LLM.

1. **Select** (planner, structured output): `{cookbooks: [{id, params, include_optional}], free_steps, rationale}`.
2. **Expand:** instantiate the cookbook steps; substitute typed `$params`; evaluate structured `when:` conditions; namespace the ids; attach skills, checks, budgets and ETA priors.
3. **Link:** chain cookbooks through their `produces`/`requires` contracts.
4. **Apply policy:** gate every side effect at L3+; bind roles under the data policy; add critic steps by tier.
5. **Validate:** acyclic; every input bound; contract kinds match; tools ⊆ agent profile; budgets fit with a 15% reserve; every output consumed or declared a deliverable; every L4 action gated individually.
6. **Freeze:** canonical JSON → digest → an immutable revision.

**Determinism.**

- **Deterministic:** the compiler, validator, `schedule()`, checks, ETAs and budgets, and sandbox code given its image, seed and inputs.
- **Not deterministic:** LLM samples, since API version 2026-10-21 rejects temperature on Claude. Every response is therefore journaled.
- **Replay:** `replay --audit` drives the reconciler with a driver that serves recorded responses, keyed by `(step, attempt, call_seq, request_digest)`. A digest mismatch is reported as divergence. Sandbox cells are re-run, and artifact hashes must match.
- **Rerun:** the same revision with fresh samples.
- **Fork:** `fork_of: {run, revision, at_step}`. Upstream artifacts are reused by hash, and downstream steps are reset with editable parameters.

**Idempotency.**

- `step_key = H(plan_digest, step_id, input hashes, skill digests, engines digest, image digest, seed)` and `call_key = H(step_key, attempt, call_seq)`.
- Tools at L3+ run through the outbox with `dedupe_key = call_key`, so they execute at most once. A call with an unknown outcome is reconciled by its key before any retry.

**Resume.**

- A worker that loses its lease stops writing, because every write is fenced by `lease_epoch`.
- The next worker reloads step states and restarts an orphaned attempt, replaying the journal up to the last committed call.
- A missing kernel is rebuilt from artifacts.
- Gates hold no worker. A decision is a `commands` row that re-enqueues the run.

---

## 6. Complexity tiers and routing

| Tier | Typical ask | What runs | Gates | Default cap (`balanced`) |
|---|---|---|---|---|
| **T0 Answer** | "L1 vs L2?"; "what do my notes say about ARIMA order selection?" | concierge → at most one knowledge route → answer labelled with its route | none | $0.03 · ≤ 30 s |
| **T1 Task** | "power for a 5% baseline, +0.5 pp"; "plot this CSV"; "cohort-retention SQL" | a single-step cookbook compiled **without the planner LLM**; one executor; deterministic checks | L3+ side effects only | $0.25 · ≤ 5 min |
| **T2 Workflow** | "EDA + baseline churn model + report"; "star schema + ELT for these sources" | the planner (Opus 5.5) compiles 1–2 cookbooks plus knowledge steps; the critic reviews plan and result | plan gate (automatic within policy) | $3 · ≤ 60 min |
| **T3 Project** | "forecasting system: research → data → models → dashboard → MLOps" | a phased plan, a project workspace, budgets per phase, replans between phases | phase gates (never automatic) | $10 per phase |

**Classifier signals.** Deterministic features come first, then one structured Haiku call. The signals:

- explicit flags (`/ask`, `/plan`, `/project`, "just", "quick")
- attachments and URLs (count, size, type)
- deliverable count and kinds
- action verbs (explain vs compute/build/train/deploy)
- side-effect intent
- cookbook match score and missing required parameters
- number of domains and data volume
- the tiers of similar past runs

Output: `{tier, confidence, cookbook_candidates, missing_params, risk_flags, route_hints}`.

**Escalate** when:

- acceptance fails twice for a scope reason;
- a step finds a missing prerequisite (dirty data, a missing source);
- a required parameter has no default;
- the estimate exceeds the tier's cap.

The planner then replans. The owner approves if the budget rises by more than 50% or new L3+ side effects appear.

**De-escalate** when the owner says "just the number" or one step suffices.

**Never** escalate automatically twice in a row, and never enter T3 automatically. Misroutes become benchmark cases.

---

## 7. Knowledge routing policy

**Procedure for each sub-question.**

1. **Classify** its type (Haiku, JSON; keyword rules if that degrades).
2. **Look up** the route, budget and stop rule in the table below.
3. **Run the primary route and climb the ladder once:** re-frame in the corpus's vocabulary, switch preset, widen `dense_top_k`/`sparse_top_k` or `parent_context`. Judge coverage **by reading the returned text for the entities asked about**, never by score thresholds.
4. **If there is still a gap:** the secondary route, then labelled model knowledge, or ask the owner if a decision depends on it.
5. **Emit an Evidence Bundle** and `knowledge.*` events.

| Sub-question type | Primary | Then | Never |
|---|---|---|---|
| Owner material (notes, course, homework) | Noetrix `/search` (`concept`/`synthesis`) | ask owner | web |
| Owner code ("how did I implement…") | Noetrix `preset: code`, naming the library and course | model (labelled) | web |
| Method or concept | Noetrix `concept` | model (labelled) | — |
| Facts about this project's data | compute (sandbox) | — | model |
| Derivation or maths | compute (sympy plus a numeric check) | Noetrix for notation | arithmetic in text |
| Current fact (versions, prices, APIs, rules) | light web (ported ARGUS search and fetchers) | ARGUS deep research if decision-critical | stale model memory |
| Literature or state of the art | ARGUS deep research (budgeted) | Noetrix books | — |
| Tooling how-to | light web docs | Noetrix code | — |
| Owner preference or business context | ask owner, with a default | memory of past decisions | a model guess |

```yaml
bundle: {id: evb_…, sub_question: "Validation scheme for churn snapshots?", type: method_concept,
         route: noetrix, route_reason: "method question; vault covers ML courses",
         coverage: covered, confidence: medium, cost: {usd: 0.0, ms: 2140},
         conflicts: [{items: [ev_3, ev_7], note: "course uses k-fold; docs recommend time-based"}]}
items:
  - id: ev_3
    source_kind: noetrix_chunk      # noetrix_chunk | argus_finding | web_page | artifact | computation | owner | model
    locator: {id: "…", origin_id: "…", source_file: "ML/Lecture07.pdf", pages: [12, 12]}
    provenance: source              # authored | source | web | computed | owner | model  (generated is never evidence)
    quote: "…"                      # verbatim; re-checked with GET /chunks/{id} before citing
    credibility: {score: 0.82, base: 0.85, freshness: 1.0, corroboration: 0.96, verdict: null}
    retrieved_at: 2026-11-01T10:20:11Z
    content_hash: "sha256:…"
```

**Credibility.** `score = base × freshness × corroboration × verdict`, with every factor recorded.

- **Base values:** owner-authored 0.9; books, papers and official docs 0.85; an ARGUS finding judged "supported" 0.8; a blog 0.5; a forum 0.35; model knowledge 0.3.
- **Caps:** an unjudged ARGUS finding is capped at 0.5. Noetrix `generated` chunks are never evidence.

**When sources disagree:**

1. For empirical questions about the project's data, **the computation wins**.
2. For time-sensitive facts, **the freshest authoritative source wins**, and older owner notes are flagged.
3. For notation, **the owner's course material wins**, with a footnote where the literature differs.
4. Method choices are never resolved automatically: present the trade-offs, and ask the owner (with a default) when a decision depends on it.
5. Anything unresolved becomes a `conflict` record shown under "Where sources disagree". The critic blocks reports that hide one.

**Provenance.** Artifacts carry lineage (input hashes, code cells, image digest, seed, evidence ids). Reports cite `[n]` and `[a:…]`. Tap-to-verify shows the quote, or the code cell with its output.

---

## 8. Cookbook format

```yaml
id: stats.ab_test
version: 1.2.0
title: A/B test, design or analysis
tier_min: T1
match: {intents: [ab_test, experiment, uplift], data_kinds: [tabular.events], keywords: [a/b, variant, lift, mde]}
params:
  mode: {type: enum, values: [design, analyze], required: true}
  metric: {type: column_ref, required_if: {param: mode, eq: analyze}}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2}
  bayesian: {type: bool, default: false}
requires: [{name: events, kind: dataset.tabular, when: {param: mode, eq: analyze}}]
produces: [{name: decision_memo, kind: report.md, deliverable: true}]
steps:
  - id: design
    when: {param: mode, eq: design}
    agent: analyst
    skills: [stats.power, stats.experiment_design]
    outputs: [{name: design_spec, kind: spec.json, schema: ab_design.v1}]
    acceptance: [{check: py, ref: stats/checks/power_recompute.py}]
  - id: srm
    when: {param: mode, eq: analyze}
    agent: analyst
    skills: [stats.srm]
    inputs: [{name: events}]
    outputs: [{name: srm, kind: result.json, schema: srm.v1}]
    on_fail: ask_owner                    # sample-ratio mismatch → owner decides
  - id: analyze
    when: {param: mode, eq: analyze}
    depends_on: [srm]
    agent: analyst
    skills: [stats.two_sample, {id: stats.bayes_ab, when: {param: bayesian, eq: true}}]
    outputs: [{name: analysis, kind: result.json, schema: ab_result.v1}]
    acceptance: [{check: py, ref: stats/checks/ci_recompute.py}, {check: critic, rubric: stats/rubrics/ab.v1}]
  - id: memo
    agent: writer
    inputs: [{name: design_spec, optional: true}, {name: analysis, optional: true}]
    outputs: [{name: decision_memo, kind: report.md}]
    acceptance: [{check: citations_resolve}, {check: numbers_traced}]
budgets: {T1: {usd: 0.30, wall_s: 600}, T2: {usd: 1.00, wall_s: 1800}}
eta_priors: {design: {p50_s: 60, p90_s: 150}, analyze: {p50_s: 180, p90_s: 480}}
knowledge: {noetrix_queries: ["A/B test power analysis", "sample ratio mismatch"], argus: never}
tests: {goldens: [goldens/ab_known_lift.yaml, goldens/ab_srm_trap.yaml]}
```

**Skill packs** live at `skills/<pack>/SKILL.md`. The front matter (id, version, one-line description) is always visible to the agent; the body loads when a step names the skill. Alongside: `checks/*.py` (typed, deterministic, run in the sandbox), `templates/`, and `rubrics/` for the critic. Our runtime loads these into any provider's prompt.

**Initial catalogue (44).**

| Area | Cookbook id: purpose |
|---|---|
| Research | `research.lit_review`: ARGUS + Noetrix books → cited state-of-the-art brief<br>`research.method_selection`: candidate methods → trade-off matrix<br>`knowledge.vault_answer`: cited answer from the vault only |
| Data | `data.discover_public`: public datasets with licence, size and fit<br>`data.ingest_files`: inbox or attachments → raw zone, schema, profile, contract draft<br>`data.ingest_api`: paginated pull with rate limits and drift detection<br>`data.scrape_site`: robots-aware scraping → tables (gated)<br>`data.sql_extract`: read-only extract, `EXPLAIN` checked first<br>`data.license_pii_audit`: licence classification + PII scan in the sandbox |
| Data engineering | `de.contract_and_dq`: data contract + data-quality suite<br>`de.elt_medallion`: idempotent bronze/silver/gold loads in DuckDB<br>`de.pipeline_package`: dbt-duckdb or Python package with tests |
| Databases | `db.select_engine`: OLTP/OLAP/document/graph/time-series/vector choice → ADR<br>`db.erd_normalized`: 3NF model, DDL, Graphviz ERD<br>`dwh.requirements`: DWH and ETL/ELT requirements from goal and data<br>`dwh.kimball_star`: bus matrix, grain, facts, dimensions, SCD<br>`dwh.data_vault`: hubs, links, satellites |
| EDA and features | `eda.profile`: profile, missingness, distributions, outliers<br>`prep.clean_impute`: cleaning and imputation without leakage<br>`fe.tabular`: feature engineering and selection inside CV pipelines |
| Statistics and maths | `stats.hypothesis_test`: test choice from diagnostics (Welch by default), effect sizes, CIs<br>`stats.ab_test`: power, SRM check, frequentist and Bayesian analysis<br>`stats.regression_inference`: OLS/GLM with diagnostics and robust SEs<br>`stats.multiple_testing`: FWER/FDR control<br>`prob.model_fit`: distribution fit, goodness of fit, Monte Carlo<br>`math.derive_verify`: derivation checked with sympy and numerically |
| ML, DL, NLP, GenAI | `ml.tabular_classification`: split → baselines → tuned GBM → calibration → explanation → model card<br>`ml.tabular_regression`: the same with residual analysis<br>`ml.clustering_segmentation`: stability and validity checks, segment profiles<br>`ml.explain_fairness`: SHAP and permutation importance, fairness metrics<br>`dl.train_finetune`: PyTorch on the GPU profile with checkpoints<br>`nlp.text_classification`: TF-IDF/embedding baselines → fine-tune → error analysis<br>`genai.rag_eval`: retrieval metrics and groundedness |
| Time series | `ts.forecast_univariate`: naive/ETS/ARIMA, rolling-origin backtests, intervals<br>`ts.forecast_hierarchical`: global models + reconciliation<br>`ts.anomaly_detection`: decomposition + robust scores + alert rules |
| Causal and BI | `causal.observational_ate`: DAG, identification, DML/IPW/matching, refutations<br>`causal.did_synth_control`: DiD, event study, synthetic control, placebos<br>`bi.kpi_tree_dashboard`: KPI tree, metric SQL, HTML dashboard<br>`mkt.funnel_cohort_clv`: funnels, cohorts, BG/NBD + Gamma-Gamma CLV<br>`mkt.attribution_mmm`: Markov/Shapley attribution; Bayesian MMM |
| Viz, reporting and MLOps | `viz.chart`: chart-type choice and an accessible plot (T1)<br>`report.analysis_or_slides`: cited report (md/html/pdf) or slides, with assumptions and limitations<br>`mlops.handoff`: lockfile, image digest, data hashes, packaging, registry mirror, monitoring and retraining plan |

---

## 9. Mini App

| Screen | Key interactions |
|---|---|
| **Home** `#/` | Active runs with ETA bars and spend. Badges for waiting gates and questions. Spend against caps. A health strip (providers, Noetrix, ARGUS, kernels, tunnel). |
| **New** `#/new` | Request text and attachments (resumable chunked upload), project picker, tier override. A live dry run shows, for example, "T2 · ml.tabular_classification · ~$1.40 · ~25 min". |
| **Run** `#/run/<id>` | ETA p50/p90 with its basis and a budget meter. A DAG/timeline with status chips and live events. A step drawer: inputs and outputs, tool and LLM calls with cost, checks, notebook cells. Actions: pause, cancel (drains first), retry a step, fork from a step. |
| **Plan gate** | Steps, side effects (L3/L4 highlighted), budget and ETA, a diff against the previous revision, critic notes. Approve (MainButton), edit, or reject. |
| **Artifacts** | Datasets (schema, stats, a masked 50-row preview rendered on the server). Figures. Notebooks as sanitised HTML. Reports with **tap-to-verify** for citations *and* computed numbers. Model cards. "Send to chat". |
| **Evidence** | Bundles per sub-question: the route and why, items with provenance and credibility, conflicts, assumptions. |
| **Projects, Cookbooks, Engines** | Catalogue and lineage. Cookbook success, cost and a compile preview. ARGUS's engines screen reused, plus data-policy constraints and judge-diversity warnings. |
| **Ops, Settings** | Queue and leases, kernels, resource gates, error and fallback rates, ETA calibration, cost by agent and model, outbox lag. Auto-approve thresholds, caps, verbosity, themes. |

**Push and polling.**

- **Push:** `GET /api/runs/{id}/stream` tails events through `LISTEN/NOTIFY` with a 15 s heartbeat. `stream.js` reads it through `fetch` and a `ReadableStream`, sending `Authorization` and `Last-Event-ID`.
- **Fallback:** after 3 failed reconnects, or behind a quick tunnel, the client polls `GET /api/runs/{id}/events?after=<seq>` every 2 s on the same cursor, so nothing is lost.

**From ARGUS:** reused: `auth.py`, the sanitiser and citation spans in `render.py`, CSP, the shell, router, themes and `api.js`. New: session tokens, SSE and the screens above.

**In Telegram:**

- One progress card per run, edited in place at most every 3 s and only when something changed.
- Gate and question cards with inline buttons and an "Open in console" `web_app` deep link.
- Results as a short summary, plus documents (≤ 50 MB) and figure albums (≤ 10).
- Anything over 4,096 characters goes to the Mini App.

---

## 10. Event log, ETA and observability

```yaml
id: 918273                     # global bigserial, for tailing across runs
run_id: run_01JCA3…            # run_id + seq is unique; seq is gapless, allocated in the same transaction
seq: 214
ts: 2026-11-01T10:22:33.123Z   # database clock only
kind: step.tool_result
step_id: ml.split
attempt: 1
call_seq: 7
actor: agent:analyst           # system | owner | agent:<id> | service:argus
level: info
summary: "sandbox.exec ok · 2.1 s · 3 outputs"      # ≤ 140 chars, for cards
data: {tool: sandbox.exec, ms: 2140, outputs: ["art://churn-q4/5d2c…"]}
cost: {usd: 0.0, in_tok: 0, out_tok: 0, cache_read_tok: 0}
refs: {journal: jr_…, blob: "cas:sha256:…"}   # large payloads live in the CAS
trace_id: 4bf9…
schema_v: 1
```

**Event kinds:**

- `run.*`: created, classified, planned, approved, draining, paused, paused_quota, resumed, completed, failed, cancelled, forked
- `plan.revision_*`
- `step.*`: ready, started, llm_call, tool_call, tool_result, progress, acceptance, retry, degraded, completed, failed
- `gate.*` and `question.*`
- `knowledge.*`: route_decided, evidence_added, conflict
- `artifact.*`: created, published
- `budget.*`: reserved, committed, warning_80, exhausted
- `eta.updated`
- `sandbox.*`: oom, timeout, reaped

After commit, `NOTIFY run_events '<run_id>:<seq>'` wakes the Telegram cards and the SSE streams.

**ETA, computed from history and never guessed.**

1. **Duration key:** `(cookbook step, agent, model tier, data-size bucket)`. Log-durations are Normal with a conjugate prior from the cookbook's `eta_prior`: μ₀ = ln p50 and σ₀ = (ln p90 − ln p50) / 1.2816. Each finished run updates it.
2. **Running steps:** the remaining time is the lognormal E[T − t | T > t].
3. **Runs:** 500 seeded Monte Carlo draws over the remaining DAG through the scheduler's own simulator, including contention at the resource gates, give p50/p90.
4. **External calls:** priors from Noetrix `/stats` (p50/p95 per endpoint) and from ARGUS's past runs.
5. **Waiting:** time waiting for the owner is shown separately, and queue wait is added.
6. **Display:** "~14 min (p90 26) · from 12 past runs".
7. **Calibration:** the share of steps finishing under p90 is kept within 85–95% by a monthly adjustment of σ.

**Metrics** are SQL views, also exposed in Prometheus format:

- p50/p95 latency by agent, role and model
- tokens and USD by run, agent, model, provider and day
- cache hit ratio
- error rate by class; fallback and degradation rate
- first-try acceptance rate; critic rejection rate
- how often the owner is asked, and how long gates wait
- ETA coverage
- sandbox OOMs and timeouts
- Noetrix latency and abstention rate; ARGUS queue wait

**Traces:** OpenTelemetry spans `run → step → llm.call | tool.call`. `trace_id` is stored on events, so the Mini App can link into Phoenix.

**Cost ledger:** `ledger(ts, run_id, step_id, call_key, provider, model, kind, in/out/cache_read/cache_write/reasoning tokens, usd, price_ref, estimated)`.

- Each call **reserves** an estimate (from `count_tokens`, plus `max_tokens` × the output price) against the step, run and day caps under an advisory lock, then **commits** the actual cost.
- At 80% of a cap the owner is notified; at the cap, the step's `on_exhausted` policy applies.

---

## 11. Top 10 risks

| # | Risk | Mitigations |
|---|---|---|
| 1 | **Host unavailable:** sleep, Windows Update reboots, Docker Desktop starting only at sign-in. | Fenced leases and resume; drain on SIGTERM (120 s grace); a "back online" message. Stage 2 moves the control plane to a VPS; optionally, a WSL distro started by a scheduled task at boot. |
| 2 | **9P bind mounts on A:** slow metadata, no inotify, unreliable locks. | Hot state on ext4 volumes; NTFS copies written once; the M0 benchmark decides `workspace_mode`. |
| 3 | **Runaway cost.** | Budgets reserved per call, step, run and day; tool-call caps; prompt caching; effort set per role; a hard stop at the cap. |
| 4 | **Silent statistical or ML errors** (leakage, wrong test, evaluation on training data). | Deterministic validators in skills; critic rubrics; a benchmark with synthetic truth; `numbers_traced`; mandatory limitations sections. |
| 5 | **Sandbox escape or exfiltration.** | No egress; a network per project; non-root; no capabilities; read-only root; no secrets; only `sandboxd` creates containers; gVisor on the VPS. |
| 6 | **Prompt injection through fetched content.** | Content wrapped as data; schema-validated tool arguments; gates; no high-impact tools; critic checks for deviations; an injection suite. |
| 7 | **Quota and 429 storms** (ARGUS judged 0 of 73 findings). | Rate limiters per provider; a quota latch; fallbacks across providers; a `paused_quota` state instead of hollow output. |
| 8 | **Integration drift** (Noetrix, ARGUS, Host guards). | Capability probes; contract tests against `/schema`; versioned adapters; circuit breakers. |
| 9 | **Reconciler bugs.** | A small surface; property-based and crash-injection tests; golden replays; DBOS or Temporal as plan B. |
| 10 | **Scope too large to build.** | Vertical slices; frozen contracts; cookbooks as data; T0/T1 by M4; breadth deferred to M9. |

---

## 12. Build plan sketch

| M | Scope | Proves | Subagents |
|---|---|---|---|
| **M0** Foundations + spikes | Repo skeleton, Compose with Postgres, settings that hold env-var names, CI. Spikes recorded as ADRs: (a) moving Docker's disk image, and a 9P-vs-volume benchmark on A:; (b) reaching Noetrix, ARGUS and FreeLLMAPI from containers (`allowed_hosts`); (c) named tunnel with SSE through `fetch` in the iOS, Android and Desktop WebViews; (d) an unattended reboot; (e) WSL memory with Noetrix running | Platform assumptions, measured | Opus lead + 1 Sonnet |
| **M1** Engines port | ARGUS engines, DS roles, native Anthropic driver, Noetrix provider kind, ledger, prices, fake drivers | Calls to any LLM, fallbacks, exact cost accounting | 2 Sonnet + Opus reviewer |
| **M2** Run lifecycle core | Migrations, event append with `NOTIFY`, fenced `run_queue`, outbox, gateway with allow-list and progress card, T0 path | Chat end to end; kill -9 and sleep tests pass | Opus (leases), Sonnet (gateway) |
| **M3** IR + reconciler | IR models, cookbook loader, compiler and validator, `schedule()`, step runtime and journal, replay and fork, gates in Telegram | Replay matches exactly; gates block only their branch; crash resume | 2 Opus WPs, Sonnet tests |
| **M4** Sandbox | `sandboxd`, kernel agent, `ds-py`, notebook journaling, limits and reaper; T1 cookbooks | No egress, no Docker access, read-only root; OOM handling; **T1 usable** | Opus (security), Sonnet (images) |
| **M5** Agents + 8 cookbooks | Agent charters; skill packs v1; `eda.profile`, `stats.ab_test`, `ml.tabular_classification`, `ts.forecast_univariate`, `db.erd_normalized`, `data.ingest_files`, `report.analysis_or_slides`, `knowledge.vault_answer` | **T2 on benchmark tasks within budget** | Sonnet content, Opus critic |
| **M6** Knowledge | Noetrix client, researcher, Evidence Bundles, conflicts, question cards; ARGUS client plus the ARGUS-side work packages | Every route recorded; every citation resolves | Opus policy, Sonnet clients |
| **M7** Mini App v1 | Shell port, sessions, SSE and fallback, screens, named tunnel | Live console on 3 clients | Sonnet UI, Opus security review |
| **M8** ETA + observability + evaluation | Duration model, Monte Carlo, calibration; OTel and Phoenix; benchmark of 40+ tasks; goldens in CI; regression gates | p90 coverage 85–95%; a deliberately bad change is blocked | Opus design, Sonnet harness |
| **M9** Breadth | Remaining cookbooks, `ds-r` and GPU images, MLflow mirror, T3 phases, local Bot API option, Agent SDK executor (flag) | Each cookbook passes its golden | Parallel Sonnet per domain, Opus critic |
| **M10** Hardening | Restore drill, escape and injection red-team suites, runbooks, `llm-engines` extraction, Stage 2 rehearsal | Restore in under 30 min; red-team suite passes | Opus lead |

**Parallel tracks.** M1 ∥ M2 after M0. M4 ∥ M3 once the IR contracts freeze. M6 ∥ M7 after M5's API contracts. M9 fans out by domain.

**Working rules from ARGUS v4:**

- A frozen contracts document per session.
- One work package per subagent, owning its files, one commit each.
- Hermetic tests plus a live acceptance table at the end of each milestone.
- Nothing installed or configured without verification; no undeclared fallbacks.

---

## 13. Three questions for Fable

1. **Replay and topology.** If an LLM supervisor, or a LangGraph topology compiled from the plan, decides control flow:
   - What exactly do you persist so that run N replays offline to byte-identical artifacts?
   - How do you replan in mid-run without breaking checkpoint or topology compatibility?
   - How does a gate on one branch avoid freezing the others, when supersteps are barriers and `interrupt()` pauses the graph?
2. **Windows reality.** Where exactly do Postgres, the DuckDB files and kernel working sets live on the owner's PC? How do you handle 9P bind mounts (no inotify, slow metadata, unreliable locks), psycopg's incompatibility with the ProactorEventLoop if any Python runs natively, Docker Desktop starting only at sign-in, and WSL2's memory cap with Noetrix already holding about 4.2 GB? What happens after an unattended reboot?
3. **Agents versus skills, MCP versus HTTP.**
   - Justify every agent beyond eight by a distinct tool-permission profile or decision authority: what does a separate "Statistician" have that `analyst` + `stats.*` + deterministic validators lacks, given each agent adds a hand-off, a prompt and a class of routing error?
   - If Noetrix sits behind MCP, who owns backpressure against a single-replica, single-writer, roughly 3.3 GB service, and where do typed, versioned contracts live?

---

## 14. Gemini Argon reconciliation

Corrections, checked against the Noetrix docs:

- No preset enables HyDE (`synthesis` has `use_hyde: false`).
- `/search` returns `results`, and `/query` returns `sources`.
- Scores are in reranker units (the docs show 6.2 and 3.8), so a fixed 0.35 cut-off means nothing.
- Ids are stable but not content hashes (canvas chunks keep their id when edited).
- `/search` items carry no `source_file`, and `GET /chunks/{id}` carries no `provenance`.
- Noetrix is at 0.32.0, not 0.29.x.

| Gemini proposal | Verdict | Why |
|---|---|---|
| LangGraph hierarchical supervisor | **Reject** | Sampled control flow can't be replayed; a deterministic reconciler runs the plan as data (D1). |
| aiogram 3 | **Reject** | Nothing to reuse; PTB 22.8 already runs ARGUS's tested bot code. |
| 13-persona roster | **Adapt** | Data Quality Auditor → deterministic DQ gate and `de.contract_and_dq`; Model Governance → `ml.explain_fairness` and a critic rubric; LLMOps/RAG → `genai.rag_eval`; Tech Writer → `writer` (adopted). |
| Forum topics per department, plus `#live-trace-logs` | **Reject (v1)** | Builds an org chart into the UI, widens the allow-list to a group, and a trace stream in chat hits flood limits. Traces live in the Mini App; at most one thread per *project* later. |
| Local Bot API server for 2 GB uploads | **Adapt (M9, optional)** | Real (unlimited downloads, 2000 MB uploads). In v1, big files come through `workspace\inbox` or resumable Mini App uploads. |
| Out-of-band artifact bus, `artifact://` pointers | **Adopt** | The same as our CAS + DuckDB/Parquet with `art://` refs; LLMs see schemas and summaries. |
| Postgres checkpointer + time travel by replying | **Adapt** | Postgres yes (plan, journal and step tables). A reply stays conversational context; forking is an explicit "Fork from here" button mapped through `tg_messages` to (run, revision, step). |
| Single edited status message | **Adopt** | ARGUS already does it; ours is throttled to ≥ 3 s and edited only on change. |
| Never put raw rows in prompts | **Adapt** | The data-policy egress filter: ≤ 20 masked rows (`cloud_ok`), none (`redacted`), local models only (`local_only`). |
| Never compute maths in text | **Adopt** | As the `numbers_traced` check: every number traces to a computation or a citation. |
| Least-privilege tools | **Adopt** | The agent's tool profile ∩ the step's allow-list, with levels L0–L4. |
| Never evaluate on training data; leakage at r > 0.98 | **Adopt / adapt** | Holdout fingerprints and split checks are deterministic; r > 0.98 is one detector among others (single-feature AUC ≈ 1, timestamps after the outcome). |
| ≤ 4,096-character messages | **Adopt** | Longer content goes to the Mini App or a file. |
| Shapiro-Wilk/Levene before choosing a test | **Adapt** | Welch by default, with diagnostics and effect sizes; gatekeeping on pre-tests distorts error rates. |
| `EXPLAIN` before running SQL | **Adopt** | Built into `data.sql_extract`, with read-only credentials. |
| uv venvs as a sandbox | **Reject** | No isolation. |
| Noetrix presets per department | **Adapt** | Presets follow question *shape* (`code`, `concept`, `synthesis`), as Noetrix's guide says. |
| Cheapest-first 5-rung ladder with score ≥ 0.35 | **Adapt** | Noetrix says climb **once** and judge coverage by reading the text; HyDE and decompose are LLM calls that cost money. |
| `/api/vault/search` as a check that a topic is absent | **Reject** | It finds files by name, not by content. |
| `GET /stats` for scope discovery | **Adapt** | `/outline` and `/schema` discover scope; the latency in `/stats` feeds our ETA. |
| `/compare` on the hot path | **Adapt** | Tuning and eval only; multi-part retrieval uses `/evidence_pack`. |
| Stable ids + `GET /chunks/{id}` | **Adopt** | Evidence keeps `id`, `origin_id` and `lookup_available`; check before citing; the file comes from the chunk and the provenance from the search item. |
| MCP permission tiers → Telegram approval buttons | **Adopt (concept)** | Read / mutating / destructive map onto our L1 / L3 / L4 gates, mirrored over HTTP from `GET /api/schema`. |
| PaddleOCR on demand (wake and stop the sidecar) | **Adapt** | We don't operate Noetrix's containers. Photos of maths go to a vision-capable model; vault ingestion uses the gated `noetrix_ingest`. |
| `.canvas` ERD and causal-graph editing | **Adapt** | ERDs and DAGs are our artifacts (Graphviz SVG + JSON) with an optional gated export. `POST /api/canvas/file` edits an existing canvas (mutating; guarded by `base_sha256`). |
| Switching to the Laya reranker during GPU training | **Reject** | Experimental and refused unless enabled; we set only the per-call `rerank`. |
| Hermes Agent and DeepSeek `dsh`; "33.7k vs 4.8k tokens" | **Not relied on** | Unverified and illustrative; our cost claims come from the ledger. |
| Model tiering (Claude 4.5 Haiku, DeepSeek-R1, o3-mini) | **Superseded** | The registry binds current models per role. |
