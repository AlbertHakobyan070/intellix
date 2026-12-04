# CONSENSUS — the DS Agents design, as settled by the debate

> Debaters: **Opus 5.5** (platform & reliability lens) and **Fable 5.1** (DS methodology & agent-cognition
> lens). Rounds: independent proposals ([`round1-opus.md`](round1-opus.md), [`round1-fable.md`](round1-fable.md)),
> cross-critiques ([`round2-opus.md`](round2-opus.md), [`round2-fable.md`](round2-fable.md)), then this
> document by the moderator (the main session), which resolves what Round 2 left open.
> Inputs: [`../research/context-pack.md`](../research/context-pack.md), the Gemini "Argon" conversation, the
> ARGUS research report, and the ARGUS and Noetrix repositories.
>
> **This file is the single source of truth.** `TRD.md`, `IMPLEMENTATION_PLAN.md` and every build
> session follow it; a change to a decision here needs an ADR in `docs/adr/`.

---

## 0. The design in twelve lines

1. **A plan compiler + a durable executor + a methodological critic** — not a chat swarm.
2. Every request becomes a **typed Plan IR** compiled deterministically from versioned **cookbooks**, a data
   profile and **decision tables**; LLMs fill only declared choice points, and every choice is recorded.
3. **Pre-registration** (hypotheses, primary metric, α, multiplicity, stop rule, CV scheme, baselines,
   holdout fingerprint) is locked into the plan digest at the plan gate; deviations are owner-acknowledged events.
4. A pure, level-triggered **`schedule(plan, state) → actions`** runs the DAG on a durable substrate:
   **DBOS Transact on Postgres** (plan A), settled by an **M0 bake-off** (§2 D1).
   **Superseded in part by [ADR-0001](../adr/0001-run-substrate.md)** (owner-accepted 2026-11-02): the substrate is
   the in-house reconciler on Postgres, with DBOS as plan B; the bake-off returned undecided and `adr-panel` chose it.
5. **Seven agents** with specialist **desks** (profiles) and ~25 **skill packs**; domains are skills, not personas.
6. Code runs in **hardened per-project Jupyter kernels** (Python, R, SQL via DuckDB), no egress, one notebook
   cell per step, kernels are caches; data moves as **artifacts** identified by sha256.
7. **Knowledge routing** per sub-question: compute · Noetrix (owner's vault) · light web · ARGUS (judged
   research) · labelled model knowledge · ask the owner. Every number traces to a computation; every claim to evidence.
8. **Postgres 17 is the system of record** (runs, revisions, events, journal, ledger, gates, outbox, artifacts,
   `step_stats`); DuckDB + Parquet per project; everything runs as **Linux containers**, with Docker's disk
   image under `A:\DS_Agents\runtime` (on the owner's PC: ADR-0009).
9. **Telegram** (python-telegram-bot, long polling) is the front door; the **Mini App** is the ARGUS console
   reshaped, behind a **named Cloudflare tunnel**, live over SSE read through `fetch`; its
   **Agent Studio** shows the team at work in 3D, projected from the event log (D21).
10. The **engines layer is already built** (`src/ds_agents/`, ported from ARGUS): any provider, native Claude,
    Noetrix as provider and grounding, per-role bindings, failure policies, data policy, priced call records.
11. **ETA from history** (lognormal per step key, Monte Carlo over the DAG), an append-only event log, a cost
    ledger that reserves before every call.
12. Eleven milestones (M0–M10) with frozen contracts, built by Opus/Sonnet Claude Code sessions with saved workflows.

## 1. What the debate changed (vs. the starting assumptions)

| Starting assumption (owner's research, Gemini) | Settled | Why |
|---|---|---|
| LangGraph supervisor/graph as the core | **No LangGraph kernel by default**; it competes in the M0 bake-off and stays available as an optional step executor | Both debaters verified in the LangGraph docs that supersteps are barriers (a slow branch holds back dependents of fast ones) and that `interrupt()` suspends the run and restarts the node on resume — a gate on one branch freezes the others. Every fix turns it into a reconciler inside LangGraph. |
| 8–13 department personas | **7 agents + desks + skill packs** | A separate agent is justified only by different permissions, authority/stance, or model family; personas add hand-offs and routing errors without capability. |
| aiogram 3 | **python-telegram-bot** | Reuses ARGUS's tested bot code (progress card, gate buttons, drain semantics). |
| Forum topics per department | **Rejected for v1**; a topic per *project* is a later option | One owner, one private chat; traces belong in the console, not chat (flood limits). |
| Bind-mount `A:` / native Windows processes | **Linux containers; ext4 volumes inside a VHDX stored under `A:`** (on the owner's PC: ADR-0009) | psycopg async needs the selector loop on Windows, which cannot run asyncio subprocesses; Postgres must not sit on an NTFS bind mount; 9P mounts lack inotify and reliable locks. |
| Free-form method choice by agents | **Decision tables + pre-registration** | Determinism and protection against forking paths become testable (plan determinism 100 % gate). |

## 2. Decisions D1–D22

| D | Decision | Notes / owner of the argument |
|---|---|---|
| **D1 Run engine** | **Superseded in part by [ADR-0001](../adr/0001-run-substrate.md)** (owner-accepted 2026-11-02): the run substrate is the in-house reconciler, with DBOS (owner-addressed queues) as plan B; the bake-off returned undecided. Original text: Plan IR (data) + pure `schedule(plan, state) → actions` + step runtime (manual tool loop over `ds_agents.llm`) + call **journal** (request/response bodies in the CAS) + **outbox** for L3+ side effects. Durable substrate behind a `RunSubstrate` interface: **plan A DBOS Transact** (each plan step = a workflow with id `run:rev:step:attempt`, the id is the idempotency key; each LLM/tool call = a DBOS step; queues per resource class; `recv` for branch-local gates; cancel = preempt at next step). **M0 bake-off** of DBOS vs a LangGraph kernel on the same 7-step plan, six scripted tests (below) + four DBOS criteria. Rule: DBOS wins if it passes; LangGraph wins only if it passes all six with ≤ 25 % more code than DBOS (familiarity, ARGUS reuse); if neither passes tests 3 and 6 cleanly, build the minimal in-house reconciler specified against DBOS semantics. Claude Agent SDK = optional `executor: claude_agent_sdk` for code-writing steps (M9, flag); Managed Agents rejected (hosted sandbox cannot see `A:`; Claude-only). | Opus (reconciler → DBOS), Fable (LangGraph → DBOS); bake-off and tie rule: Opus; DBOS criteria: Fable |
| **D2 Telegram** | `python-telegram-bot>=22.8,<23`, long polling (`timeout=50`, limited `allowed_updates`), one `gateway`, **a new bot token** (separate from ARGUS); webhook only on a VPS; PTB lags Bot API 10.3 → core methods + `do_api_request` for gaps. | both |
| **D3 Topology** | Compose services: `postgres`, `gateway` (bot only), `api` (Mini App + REST + SSE, `:8790`), `orchestrator` (scheduler, step runtime, engines, knowledge clients, publisher, outbox; no public port), `sandboxd` (`:8791`, the only Docker API client), `kernel-*`, `cloudflared`; profile `obs`: `phoenix :6006`, `mlflow :5000`. Concurrency: 2–3 runs + an interactive lane; ≤ 3 parallel steps per run; resource gates `llm:<provider>`, `noetrix=4`, `argus=1`, `kernel` partitioned by project, `sandbox_mem_gb`, `gpu=1`. Control from `api`/`gateway` to `orchestrator` through a Postgres `commands` table + `NOTIFY`. | Opus R1 topology; `api` kept separate from `gateway` for failure isolation (moderator) |
| **D4 Storage** | **Postgres 17** (`pgvector/pgvector:pg17`) in a named volume: runs, plan revisions, events (gapless per-run `seq`), journal, ledger, gates, questions, commands, outbox, artifact registry, `step_stats`, substrate tables. **DuckDB + Parquet** per project (medallion zones). **Artifacts**: identity = sha256 (idempotency, caching, replay); registry maps the readable alias `art://<project>/<run>/<step>/<name>` → `art://<project>/sha256/<hex>`. Primary copies in an ext4 CAS volume, published write-once to `A:\DS_Agents\workspace` (default); the M0 commit-throughput benchmark may move primary copies to NTFS (Opus R2 variant). **Settled by [ADR-0003](../adr/0003-artifact-primary-copies.md)** (accepted 2026-11-02): the benchmark kept primary copies on ext4 (named volume `dsa_cas`). `ArtifactStore` protocol: `LocalStore` now, `S3Store` later. Docker disk image relocated to `A:\DS_Agents\runtime\docker-data` (C1). **Settled by [ADR-0009](../adr/0009-docker-disk-image-location.md)** (accepted 2026-11-03): on the owner's PC the image stays on the NVMe `G:` (`G:\DockerData\DockerDesktopWSL`), and C1 is relaxed for this development PC. | crossover settled by moderator: sha256 identity + path alias |
| **D5 Sandbox** | Per-project long-lived kernels created only by `sandboxd` from digest-pinned images (`ds-py`, `ds-py-ml`, `ds-py-gpu`, `ds-r`); a **kernel agent** (HTTP over `jupyter_client`) inside the container records every cell to `.ipynb`; **internal per-project network** (reachable by `sandboxd`/`orchestrator`, no egress; `--network none` would make the kernel unreachable); non-root, read-only root, all capabilities dropped, cpu/mem/pids limits, tmpfs `/tmp`; the LLM names a profile, never flags or mounts; kernels are caches (state via artifacts; rebuilt after OOM/sleep); new packages only via gated derived-image builds; L2 egress per step via an allow-listed proxy, approved; memory admission control and an idle reaper; one retry on a larger profile after OOM. | Opus (+ Fable's notebook-as-trace) |
| **D6 Agents** | **Seven agents**: `intake` (triage, tiering, batched questions, T0 answers), `planner` (cookbook selection, parameters, pre-registration draft, compile/validate, replans), `researcher` (knowledge routing, evidence bundles, ARGUS/Noetrix/light web), `data_engineer` (desks: acquisition & licence/PII, ELT & data quality, DB/ERD/DWH design, MLOps packaging), `analyst` (desks: EDA & features, statistics & probability, maths, ML/DL, NLP/GenAI, time series, causal & experiments, BI & marketing, visualisation), `reporter` (reports, notebooks narrative, memos, slides, chat summaries; computes nothing), `critic` (three passes: plan, results, grounding; another model family where possible). **Services, not agents**: profiler, librarian (episodic memory, MLflow mirror, gated vault ingest), compiler/validator, checks runner, ETA estimator, ledger, PII/licence scanners, egress filter, publisher, `sandboxd`. | Opus R2 (7) over Fable R2 (8 with `mlops`): MLOps is a desk of `data_engineer` + `analyst.ml` monitoring design, not a distinct authority |
| **D7 Plan IR** | pydantic v2 IR: immutable revisions, digest = sha256(RFC 8785 canonical JSON over steps, cookbook/skill/image digests, input digests, engines snapshot, recorded choices); step kinds `agent_task | tool | knowledge | gate | map | reduce | free`; inputs/outputs as artifact contracts; tools ⊆ agent profile; `side_effect_max`; acceptance = checks by id (`schema.* dq.* stat.* leak.* model.* fc.* causal.* report.* repro.*`, `on_fail: retry|degrade|gate|abort|warn`) + critic rubric; budgets; retry; `on_exhausted: replan|degrade:<name>|skip|ask_owner|abort`; `step_key`/`call_key` idempotency; replay (`--audit` serves recorded responses), rerun, fork. **Pre-registration block** locked at the plan gate; **outcome-blind profiling** before the lock for confirmatory tasks; exploratory analyses labelled and excluded from confirmatory claims; `plan.deviation` events need owner acknowledgement. `MethodChoice {selected, alternatives, rule_or_rationale}` artifacts. CI gate: plan determinism 100 %. | Opus IR + Fable pre-registration/checks/MethodChoice |
| **D8 Tiers** | **T0 answer** (intake + ≤ 1 knowledge route; ≤ $0.03, ≤ 30 s) · **T1 task** (one cookbook step, compiled without the planner LLM; ≤ $0.25, ≤ 5 min) · **T2 workflow** (planner + critic + plan gate, auto-approved within policy; ≤ $3, ≤ 60 min) · **T3 project** (phases, each a gated plan; ≤ $10/phase; never entered automatically). Deterministic features + one structured Haiku call; owner flags override; escalate on twice-failed acceptance, missing prerequisites, unparameterised required params, estimate over cap; never escalate twice in a row automatically; SRM or leakage flags gate at any tier. | both |
| **D9 Knowledge** | **Amended by [ADR-0020](../adr/0020-vault-first-literature-route.md)** (owner-accepted 2026-12-01): the `literature` row is now the Noetrix vault (`synthesis`) first, then ARGUS, which also runs when the vault holds fewer than two citable items; both routes feed one bundle. Question kinds (`empirical, method, procedure, definition, current_fact, literature, owner_context, derivation, tooling`) → route table (TRD §Knowledge routing); Noetrix by question shape (`concept`/`code`/`synthesis`, `/evidence_pack` for multi-part), ladder climbed once, coverage judged by reading text, never by score thresholds; Evidence Bundles `{route, route_reason, coverage, conflicts, items[{source_kind, locator, provenance, quote (verbatim, re-checked), credibility = base × freshness × corroboration × verdict}]}`; Noetrix `generated` is never evidence; numbers cite computed evidence only; conflicts: computation wins on data (after a pipeline-suspect check), freshest authority wins on time-sensitive facts, owner's notation wins on notation, method conflicts go to the owner with a default; a report cannot hide an open conflict. | both |
| **D10 Cookbooks** | **One Markdown file per cookbook** (`cookbooks/<area>/<id>.md`, Obsidian-native): YAML front matter = the compiled part (id, semver, match, params, requires/produces, steps, budgets, eta_priors, knowledge queries, goldens); body = SKILL.md-compatible procedure, interpretation language, pitfalls. **Skill packs** `skills/<pack>/`: `SKILL.md` + `checks/*.py` + `templates/` + `rubrics/` + `tables/*.csv`. **Decision tables are CSV** (first-match rows, mandatory wildcard default row, `why_not` and `source` columns), **conditions use a restricted grammar** (`path op literal` joined by `and`/`or`, sets, ranges) parsed to an AST stored in the plan — never evaluated as code. Goldens in CI. Catalogue: 81 ids built in waves (`COOKBOOKS.md`). | crossover settled by moderator in favour of the Obsidian-native file + separate skill packs |
| **D11 Engines** | The existing `ds_agents.engines` package (tiers cheap/strong/frontier/judge; kinds `openai_compatible`/`anthropic`/`noetrix`; grounding; `RunLedger`; `data_policy` + provider `locality`). **Role catalogue: §3.** Judges bind to another family when a key exists (the `hybrid*` profiles bind Gemini), else a persistent diversity banner. Append-only history: large tool output is digested *before* it enters the history (`util.digest_output`) because Claude 5.5-generation models reject edited history with thinking blocks on accounts created on/after 2026-08-31 (verified in the Claude API reference: "preserved thinking"). | Opus (append-only) — Fable's "unverified" note is resolved: verified |
| **D12 Events, ETA, observability** | Postgres event log is the truth (gapless `seq`, `NOTIFY run_events`), JSONL mirror published with the run; OpenTelemetry → Phoenix (optional); MLflow mirror for experiments. **ETA**: durations keyed by (cookbook step, agent, engines profile/tier, data-size bucket), lognormal with a Normal-inverse-gamma update from the cookbook's `eta_prior`; survival-conditional remaining time for running steps; seeded Monte Carlo over the remaining DAG including resource-gate contention (critical path); LLM steps add tokens/s × budget; Noetrix `/stats` p95 and ARGUS stage timings as priors; display **p50 and p80** with "from N past runs" or "prior"; owner wait shown separately; calibrate p80 to 75–85 % coverage (drop Monte Carlo if the plain critical path meets it). Ledger reserves (count_tokens + max_tokens × price) per call/step/run/day before the call, commits after; 80 % alert; cap → the step's policy. | Opus method, Fable inputs/display |
| **D13 Mini App** | ARGUS console port (vanilla ES modules, hash router, arsenal kit, Noetrix themes, CSP); `initData` → 12 h session token; live updates via SSE read with `fetch` + `ReadableStream` (EventSource cannot send `Authorization`), `Last-Event-ID`, 15 s heartbeat, polling fallback (always polling behind a quick tunnel); screens = union of both proposals ([`../MINIAPP_APP_FLOW.md`](../MINIAPP_APP_FLOW.md)). | both |
| **D14 Tunnel** | Named Cloudflare tunnel → `api:8790` (only `/`, `/static/*`, `/api/*`), optional Access + WAF rate limit; Tailscale Funnel alternative; quick tunnel for development only (no SSE, 200 in-flight cap); admin UIs never public. | Opus (verified quick-tunnel limits) |
| **D15 ARGUS** | HTTP client of ARGUS's console API + three small ARGUS work packages (service token, `origin=dsa`/`notify_chat=false`/`external_ref`, auto-approve flags); `argus=1` queue; findings → evidence (unjudged capped at 0.5); busy → queue with ETA; down → degrade to light web + Noetrix + labelled model knowledge. Light-web route uses ARGUS's ported fetchers/search in-process. ([`../ARGUS_INTEGRATION.md`](../ARGUS_INTEGRATION.md)) | both |
| **D16 Noetrix** | Existing `NoetrixClient` (`/search`, `/evidence_pack`, `/chunks/{id}`, `/health`, `/schema`, `/outline`, `/stats`; ladder once) + per-role grounding + `noetrix` provider kind; semaphore 4, per-run cache, circuit breaker; token only in `orchestrator`; MCP only for Claude Code sessions; scale-out via read replicas / server-mode vector DB / Pinecone, an endpoint list on our side. ([`../NOETRIX_INTEGRATION.md`](../NOETRIX_INTEGRATION.md)) | both |
| **D17 Security** | One allow-listed owner; secrets per container, never in sandboxes or prompts; `sandboxd` sole Docker client; side-effect levels **L0** read/compute · **L1** workspace write · **L2** egress or paid calls (approved at the plan gate within budget) · **L3** external write or vault ingest (gated, outbox, at most once) · **L4** destructive (confirmed per action with the exact list echoed; never auto-approved; never pre-approved at a plan gate). **Data policy** per project `cloud_ok | redacted | local_only` enforced where data enters a prompt (≤ 20 masked rows / none / local models only) and in the engine facade (implemented). Fetched content is data (delimited, instruction-stripped); per-step tool allow-lists; prompt-injection test suite; Fable 5.1 excluded for no-retention projects. | Opus levels/data policy, Fable L2 |
| **D18 Evaluation** | Suites: `quick-qa`, `single-step`, `workflow`, `project`, `traps` (planted leakage, SRM, Simpson's paradox, non-stationarity, peeking, duplicates across splits), `external` (DSBench, DA-Code, InfiAgent-DABench, DataSciBench, DAComp subsets, quarterly); synthetic-truth generators; goldens mined from the owner's coursework (via Noetrix); recorded-call replays as CI goldens. Deterministic checks first; judges from another family (`eval.judge`) with κ; paired bootstrap and McNemar; sealed test split with an opening ledger. Gates: cookbook goldens 100 %, plan determinism 100 %, trap recall ≥ 90 %, success not more than 2 points below baseline (paired interval), cost and ETA-coverage bounds. | union |
| **D19 Deployment** | Stage 1 PC (Compose) → Stage 2 hybrid (control plane `postgres`/`gateway`/`api` on a VPS; `orchestrator` workers + `sandboxd` + kernels on the PC over Tailscale) → Stage 3 AWS (EKS with a gVisor pool or ECS, RDS, S3, Secrets Manager, ALB). Unattended boot: Docker Desktop + auto sign-in, or Docker Engine in a systemd WSL2 distro started at boot (M0 spike decides). | Opus stages, Fable boot option |
| **D20 Build** | **Amended by [ADR-0019](../adr/0019-checkpoint-c1-portfolio-pause.md)** (owner-accepted 2026-11-28): the build stops at checkpoint C1 (the knowledge loops, five demo jobs, backup and a regression gate), then pauses; M9 breadth and most of M10 are deferred. Original text: M0 spikes + D1 bake-off → M1 roles, schema & contracts → M2 run lifecycle core → M3 IR, compiler, scheduler, step runtime, journal, gates → M4 sandbox, T1 → M5 checks, critic, decision tables, first 8 cookbooks (T2) → M6 knowledge routing → M7 Mini App → M8 ETA, observability, evaluation → M9 breadth (cookbook waves, `ds-r`, GPU, T3, local Bot API option, Agent SDK executor) → M10 hardening. Contracts frozen per milestone; one work package per subagent with disjoint files; Opus for kernel/sandbox/reviews/methodology, Sonnet for content/UI/tests. ([`../IMPLEMENTATION_PLAN.md`](../IMPLEMENTATION_PLAN.md)) **Sequencing relaxed by [ADR-0010](../adr/0010-overlapping-milestone-tracks.md)** (accepted under the owner's delegation, 2026-11-03; owner review open): a milestone may run as two tracks once the contracts each consumes are frozen ([`../blueprints/SCHEDULE.md`](../blueprints/SCHEDULE.md)). | both |
| **D21 Agent Studio** | Owner request (2026-11-01): the Mini App shows each agent as an animated 3D character, alone (**Roster**) and in a shared room (**Studio**): working, thinking, queued, waiting on upstream agents, handing artifacts over, being reviewed by the critic, waiting at the owner's window for a gate or question, paused, blocked, done. Presence is a **projection**: a pure, deterministic `project(events, plans, at)` in `src/ds_agents/studio/` run by the `api` (snapshot + SSE deltas + replay timeline); it stores nothing, changes nothing and carries only allow-listed fields. Status = pose + icon + label; identity = the validated `--c1…--c7` slots in catalogue order; the stream going stale is shown, never hidden. Three.js vendored and tree-shaken (CSP unchanged), procedural low-poly cast in v1, one WebGL context, quality tiers and a 2D fallback, reduced motion honoured; a text List view and `/team` in chat. Built in M7 (M7-8…M7-11). ([`../AGENT_STUDIO.md`](../AGENT_STUDIO.md)) | moderator, from the owner's request |
| **D22 Recipe Book** | Owner request (2026-11-01): an owner-facing companion to the cookbooks. Recipes (`recipes/<area>/<id>.md`, YAML front matter + Markdown) give fill-in prompt templates with typed slots mapped to cookbook params, attachments, outputs, a fit verdict (great / with care / not a fit + the better alternative) and typical time and cost from history; plus a commands guide, a template library and **hooks** (schedule / inbox file / run event / threshold → a recipe), which only create `commands` rows, so gates, data policy and budgets apply, the first run is gated and later runs auto-approve only on an identical plan digest. CI proves every recipe's example request classifies to its cookbook. Surfaces: `#/recipes`, `/recipes`, intake's closest-recipe answer. Visual walkthroughs (studio replay clips, plan diagrams) after M10. ([`../RECIPE_BOOK.md`](../RECIPE_BOOK.md)) | moderator, from the owner's request |

### The M0 bake-off (D1)

Same 7-step plan on prototype C (DBOS) and prototype A (LangGraph kernel); scripted, repeatable tests:

1. A dependent of a 1-minute step starts within 5 s while its 15-minute sibling is still running.
2. Branch B finishes while branch A waits at a gate; resuming A does not re-run B.
3. `kill -9` after call 3 of 5 re-issues only calls 4–5, and the ledger is not charged twice.
4. A mid-run replan leaves no stale writes.
5. An offline replay reproduces identical artifact digests.
6. Two workers never drive the same run.

Plus for DBOS: (7) a branch-local gate survives `kill -9` and a 24 h durable timeout; (8) a dynamic DAG driven by
`wait_first` replays deterministically; (9) fork-from-step reuses upstream artifacts by hash; (10) DBOS's system
schema and version churn coexist with our migrations; (11) recovery of another process's in-flight work.
Result recorded as ADR-0001 (run `adr-panel` if it is not clear-cut).

## 3. Engine role catalogue (final)

Edits the provisional `src/ds_agents/engines/roles.py` (applied in this commit).

| Role | Tier | JSON | Policy (degradation) | Used by |
|---|---|---|---|---|
| `intake.classify` | cheap | yes | degrade `rules_classification` | intake |
| `intake.clarify` | cheap | yes | degrade `ask_generic_questions` | intake (question cards with buttons) |
| `chat.answer` | strong | no | raise | intake (T0; grounded via `RoleBinding.grounding`) |
| `plan.draft` | frontier | yes | raise | planner |
| `plan.repair` | strong | yes | raise | planner (replans) |
| `plan.review` | judge | yes | degrade `unreviewed_plan_banner` (auto-approve off) | critic, plan pass |
| `method.select` | strong | yes | degrade `owner_choice_gate` (the owner picks among the table's options; default after timeout = the table's tie order, flagged) | planner, analyst, on table ties only |
| `knowledge.route` | cheap | yes | degrade `rules_routing` | researcher |
| `knowledge.digest` | cheap | yes | skip_item (source dropped, listed) | researcher, light web |
| `knowledge.synthesize` | strong | no | raise | researcher (may bind kind `noetrix`) |
| `specialist.reason` | strong | no | raise | analyst, data_engineer |
| `design.schema` | strong | yes | raise | data_engineer (ERD, DDL, DWH specs, DB selection memo) |
| `code.write` | strong | no | raise | analyst, data_engineer |
| `code.repair` | strong | no | raise | analyst, data_engineer (bounded) |
| `data.profile_summary` | cheap | yes | skip_item (raw profile shown) | profiler service |
| `util.digest_output` | cheap | no | degrade `head_tail_truncation` | step runtime (before output enters history) |
| `review.critique` | judge | yes | degrade `unreviewed_output_banner` (report gate manual) | critic, results pass |
| `review.grounding` | judge | yes | skip_item (claims unjudged, never "passed"; untraced numbers cut) | critic, grounding pass |
| `report.section` | strong | no | skip_item (gap banner; all skipped → raise) | reporter |
| `report.summary` | cheap | no | degrade `first_paragraph_summary` | reporter, chat cards |
| `memory.episode` | cheap | yes | skip_item (structured fields only) | librarian service |
| `eval.judge` | judge | yes | skip_item (task unjudged) | bench only |
| `util.extract` | cheap | yes | skip_item | any |
| `util.title` | cheap | no | degrade `timestamp_title` | any |

`MUST_RAISE`: `chat.answer, plan.draft, plan.repair, knowledge.synthesize, specialist.reason, design.schema,
code.write, code.repair`. `ALL_SKIPPED_RAISES`: `report.section, knowledge.digest` (a report with no sections, or
research with every source dropped, raises instead of shipping hollow).

## 4. Gemini "Argon" reconciliation (merged verdicts)

| Proposal | Verdict |
|---|---|
| LangGraph hierarchical supervisor | **Reject as core**; LangGraph kernel competes in the M0 bake-off; optional executor |
| aiogram 3 | **Reject** — python-telegram-bot reuse |
| 13 personas | **Adapt** — responsibilities become desks, skills, checks: Data Quality Auditor → `de.contract_and_dq` + `dq.*`; Model Governance → `ml.explain_fairness` + critic rubric; LLMOps/RAG → `genai.*`; Tech Writer → `reporter` |
| Forum topics per department + `#live-trace-logs` | **Reject (v1)**; one topic per project later; traces live in the console |
| Local Bot API server (2 GB) | **Adapt** — optional M9; v1 uses the inbox folder and resumable Mini App uploads |
| Out-of-band artifact bus (DuckDB/Parquet, pointers) | **Adopt** — CAS + `art://` + DuckDB per project |
| Postgres checkpointer + time travel by reply | **Adapt** — Postgres yes; "Fork from here" is an explicit button |
| Single edited status message | **Adopt** (≥ 3 s, only on change) |
| No raw rows in prompts | **Adapt** — data-policy egress filter (≤ 20 masked rows / none / local only) |
| Never compute maths in text | **Adopt** — `numbers_traced` check; sympy + numeric cross-check |
| Least-privilege tools | **Adopt** — agent profile ∩ step allow-list, L0–L4 |
| Never evaluate on training data; leakage at r > 0.98 | **Adopt / adapt** — holdout fingerprints and split checks; r > 0.98 is one detector among several |
| Assumption pre-tests before choosing tests | **Adapt** — Welch by default; diagnostics reported, no gatekeeping on pre-tests |
| `EXPLAIN` before SQL | **Adopt** — in `data.sql_extract`, read-only credentials |
| Noetrix presets per department | **Adapt** — presets by question *shape*; no preset turns HyDE on |
| 5-rung ladder with score ≥ 0.35 | **Adapt** — climb once; scores are reranker units; read the text |
| `/stats`, `/compare`, stable ids + `/chunks/{id}` | **Adopt** (`/stats` for scope + ETA priors; `/compare` for tuning/eval only; dereference ids before citing) |
| MCP permission tiers → approval buttons | **Adopt** — read/mutating/destructive → L1/L3/L4 gates |
| PaddleOCR wake-on-photo; Laya reranker switching | **Later / reject** — Noetrix's own ops |
| `.canvas` ERD/causal editing | **Adapt** — our ERD/DAG artifacts, optional gated export to `.canvas` |
| Hermes Agent, DeepSeek `dsh`, token figures | **Not relied on** (unverified) |

## 5. Verified facts used by the decisions

- LangGraph 1.2.19 / `langgraph-checkpoint-postgres` 3.2.0 current; supersteps transactional barriers; `interrupt()`
  suspends the run, resumed node restarts from its beginning; checkpoints only between supersteps; `defer=True`
  waits for tasks anywhere in the graph (both debaters, LangGraph docs).
- DBOS: completed steps never re-execute; workflow ID is an idempotency key; persisted queues with worker/global
  concurrency, rate limits, priorities, deduplication, partition keys; durable timeouts; `recv`/`set_event`;
  cancel preempts at the next step. **Not yet verified**: recovery of another process's in-flight work; fork-from-step
  (M0 tests 9, 11). **Since measured** (`prototypes/bakeoff/results/dbos_no-c7.preview.json`, commit 0f0f16f): both
  pass. Test 9 forks the plan with the prototype's own code, not `DBOS.fork_workflow`; test 11's takeover calls
  the private `DBOS._recover_pending_workflows`. Relevant to plan B only ([ADR-0001](../adr/0001-run-substrate.md)).
- python-telegram-bot 22.8 supports Bot API 10.0; Telegram is at 10.3.
- Cloudflare quick tunnels: no SSE, 200 in-flight requests, "testing and development" only.
- psycopg async is incompatible with Windows' default Proactor loop; the selector loop cannot run asyncio
  subprocesses (ARGUS's tunnel supervisor uses one).
- Noetrix 0.32.0: `/search` → `results` (+ HTTP 200 with `error` on a bad knob), `/query` → `sources`,
  `/evidence_pack` → `evidence`; no preset enables HyDE; scores are reranker units; `replicas: 1` by design.
- Claude: Opus 5.5 thinking cannot be disabled (effort default `medium`); forced `tool_choice` 400s on
  Opus 5.5/Sonnet 5.5/Fable 5.1; sampling parameters rejected from API version 2026-10-21; preserved thinking
  requires append-only history (accounts created on/after 2026-08-31); Fable 5.1 requires 30-day retention.

## 6. Open items (decided by measurement, not debate)

| Item | Decided in | By |
|---|---|---|
| DBOS vs LangGraph vs reconciler | M0 bake-off (returned undecided), then `adr-panel` | [ADR-0001](../adr/0001-run-substrate.md): **owner-accepted 2026-11-02**, the in-house reconciler with DBOS as plan B; Accepted in full when `prototypes/bakeoff/results/reconciler.json` passes |
| Docker Desktop + auto sign-in vs Docker Engine in a WSL2 distro | M0 boot spike | ADR-0002 |
| Artifact primary copies: ext4 CAS + publish vs NTFS | M0 commit-throughput benchmark | [ADR-0003](../adr/0003-artifact-primary-copies.md): **accepted 2026-11-02** (3-repetition run, 6f07261): primary copies on the ext4 volume `dsa_cas`; NTFS holds published deliverables and exports |
| Reaching native Noetrix/ARGUS/FreeLLMAPI from containers (`host.docker.internal`, `allowed_hosts`) | M0 networking spike | [ADR-0004](../adr/0004-host-services-from-containers.md): **accepted 2026-11-02** (post-restart probe, 43c5a09): all three via `host.docker.internal`, with that name in Noetrix's `security.allowed_hosts` |
| SSE through the named tunnel in iOS, Android and Desktop WebViews | M0 tunnel spike | ADR-0005 |
| WSL2 memory budget with Noetrix running | M0 memory spike | ADR-0006 |
| Monte Carlo vs plain critical path for ETA | M8 calibration | ADR |
