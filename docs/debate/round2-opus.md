# Round 2: Opus cross-critique

> Debater A (Opus 5.5), 2026-11-01. I read `round1-fable.md` and the existing engines port (`src/ds_agents/`, 62 tests).
> Six web lookups, all for verification: LangGraph *Graph API*, *Interrupts*, *Use the Graph API* (parallel branches, `defer`) and *Durable execution* (that page returned nothing usable); DBOS *Workflows* and *Queues*. "Verified" below means one of those pages, or code in the ARGUS repo, says it.

## 1. Answers to Fable's three challenges

**1. "What would a `time_series` persona add over `analyst.ts` plus a skill bundle plus a deterministic selector?"**
Nothing, and I did not propose personas. Fable's test for an agent (a different stance, tool surface or model family) is the same as mine (different permissions, authority or independence). Applied strictly, it removes three more agents. Two are Fable's: `profiler` is "mostly code; cheap for semantic labels" and `librarian` is "cheap memory.write". One is mine: `mlops` (§3).

**2. "If the planner picks methods free-form, how do the same profile and goal give the same test, and what stops forking paths without pre-registration?"**
In Round 1 my planner selected only cookbooks and parameters, but methods were then chosen inside agent steps. There were no decision tables and no lock, so the challenge lands. I adopt both of Fable's mechanisms (§2):

- Methods come from CSV decision tables evaluated by the compiler. The LLM (`method.select`) is asked only when a table returns `tie` or `unknown`, and its answer is recorded in the plan revision.
- The pre-registration block is part of the plan digest and is locked at the plan gate.

That makes determinism a testable statement: `compile(cookbook versions, profile digest, goal params, prefs, recorded choices) → digest` is a pure function. I adopt Fable's "plan determinism 100%" CI gate to check it.

**3. "If the Agent SDK or Managed Agents executes, how do you honour C4 and the critic-family rule, and where does a dead session resume? If one LangGraph node per agent, how does a compiled plan fit a static topology?"**
Neither applies to my design.

- The core is provider-neutral: it runs on the `ds_agents.engines` registry. Agents are role configurations that a step invokes, not graph nodes, and the topology never encodes the plan. On this we agree.
- The Agent SDK stays optional, as an executor for code-writing steps under a Claude profile. Its session is a cache, like a kernel: if it dies, the *step attempt* fails and restarts from the recorded calls.
- The critic is a separate role binding, so the family rule is unaffected.

What remains in dispute is narrower: **what durably executes the plan's DAG** (§3, D1).

## 2. Concessions: what I adopt from Fable

1. **Pre-registration locked at the plan gate.** Locked fields: hypotheses, primary metric, alpha and sidedness, multiplicity family and correction, stop rule, CV scheme, baselines, holdout fingerprint. Additions:
   - **Outcome-blind profiling for confirmatory tasks:** before the lock, the profiler computes no outcome-by-arm summaries (no conversion by variant).
   - **Exploratory analyses** are allowed but labelled, and excluded from confirmatory claims.
   - **Deviations** become `plan.deviation` events that the owner must acknowledge.
   - **`critic.grounding`** checks every confirmatory claim against the lock.
2. **CSV decision tables with `choice` points** (`test_selector`, `problem_to_model_family`, `db_selection` with its "why not" column). The `MethodChoice` record is `{selected, alternatives, rule_or_rationale}`.
3. **Fable's named checks library** (`schema.* dq.* stat.* leak.* model.* fc.* causal.* report.* repro.*`, with `on_fail: retry|degrade|gate|abort|warn`), run before any LLM reads results. It replaces my ad-hoc `checks/*.py` references.
4. **One critic with three passes** (plan, results, grounding). `skip_item` never counts as a pass.
5. **Roster names `intake` and `reporter`;** my `mlops` agent is dropped. `data_engineer` runs packaging and image builds, `analyst.ml` runs monitoring design, and the librarian service handles registry writes.
6. **Cookbook format:** one Markdown file per cookbook with YAML front matter (the compile part), a SKILL.md-compatible body and CSV tables beside it, so the owner can edit it in Obsidian. One condition: `when` / `applies_when` strings are parsed by a restricted grammar (`path op literal`, joined by `and`/`or`) into an AST stored in the plan. Nothing is ever evaluated as code.
7. **Path URIs with a mandatory digest:** `art://<project>/<run>/<step>/<name>`, where the sha256 is the identity used for idempotency, caching and replay. Committed artifacts live on `A:/DS_Agents` (NTFS) as the system of record. I withdraw my content-addressed store with a separate publisher, provided the M0 benchmark of commit throughput passes. Hot kernel data and Postgres stay on ext4 volumes.
8. **ETA inputs:** `step_stats` keyed by engines profile; tokens/s × token budget for LLM steps; Noetrix `/stats` p95; ARGUS stage timings; a "prior" label; and Fable's p50 + p80 display.
9. **Evaluation:** Fable's suites (quick-qa, single-step, workflow, project, traps, external) mined from the owner's coursework; paired bootstrap and McNemar tests; a sealed test split; gates on plan determinism and trap recall.
10. **Two self-corrections:** the package is `ds_agents`, not `dsa`, and the engines port already exists. D11 is now "finalise the roles". The tiers are cheap / strong / frontier / judge.

## 3. Holds: what I still dispute

### D1: what executes the DAG

All three options share the same core: the plan is data, read by a scheduler that compares plan to state and acts on the difference. They differ only in the durable substrate underneath.

| Criterion | (A) LangGraph kernel (Fable) | (B) my reconciler | (C) DBOS under the same scheduler |
|---|---|---|---|
| **Barriers** | **Verified:** parallel nodes share a super-step, "the entire superstep is transactional", and `defer=True` waits for tasks "anywhere in the graph". A fast branch's dependents wait for the slowest sibling unless long steps become submit/poll jobs. | None | None: each plan step is its own workflow. |
| **Gates on one branch** | **Verified:** `interrupt()` suspends the run until `Command(resume)`; parallel interrupts resume by id; matching is index-based; the resumed node "restarts from the beginning". Gates must be data, with `interrupt()` only when nothing can run. | Native | `DBOS.recv` inside the step's workflow (moderator-listed; confirm in the spike). |
| **Replans** | At super-step boundaries. | Fenced cancel. | Cancel "preempts… at the beginning of its next step" (verified), then enqueue. |
| **Leases / workers** | None in open-source LangGraph; Fable's `SKIP LOCKED` jobs table has no expiry or fencing, so it needs B's code. | Native | **Verified:** queues are persisted and seen by every process, with worker and global concurrency, rate limits, dedup and priority. Recovery across executors not verified. |
| **Crash and resume** | **Verified:** the interrupted node re-runs from its start, so a long agent step repeats every LLM call unless a journal is added. | Journal | **Verified:** a completed step "will never be re-executed". Each LLM or tool call as a step gives resume inside a step; start order must be deterministic. |
| **Byte-identical replay** | No: checkpoints are "at super-step boundaries, not mid-function", so replay re-samples. | Yes | Recovery yes; an audit replay of a finished run reuses B's driver. |
| **ARGUS driver reuse** | Highest: `RunControl`, `GraphDrained`, `durability="sync"` (`runs.py:509`). Its gate detection (`snap.next`) is specific to ARGUS's graph. | UX layer | UX layer; drain = cancel at the next step. |
| **LOC and risk** | ~1.5k; the recursion limit caps super-steps per execution (verified) and must be set per plan. | ~1.2k, all ours | ~0.7k plus a new dependency (3.x) and determinism discipline. |
| **Owner's expectation** | Matches | Deviates | Deviates |

**Position.**

- **C over B.** C keeps B's semantics but replaces the riskiest code in my Round 1 design (leases, journal, queue).
- **The shape of C:** each plan step is a workflow with id `run:rev:step:attempt` (the id is the idempotency key, verified), enqueued per resource class. Each call is a DBOS step, and each finished step runs an idempotent `reconcile(run)`.
- **Against A,** the issues are structural: every fix for them turns A into B running inside LangGraph.

**What would change my mind: an M0 bake-off.** Run the same 7-step plan on A and C prototypes against six scripted tests:

1. A dependent of a 1-minute step starts within 5 s while its 15-minute sibling is still running.
2. Branch B finishes while branch A waits at a gate, and resuming A does not re-run B.
3. `kill -9` after call 3 of 5 re-issues only calls 4–5, and the ledger is not charged twice.
4. A mid-run replan leaves no stale writes.
5. An offline replay reproduces identical artifact digests.
6. Two workers never drive the same run.

**The rule:** if A passes all six with at most 25% more code than C, choose A, because familiarity and ARGUS reuse win a tie. If neither passes tests 3 and 6 cleanly, fall back to B as a minimal build.

### Other holds

- **Seven agents, not nine.** `profiler` and `librarian` are deterministic services, each with one cheap role (`data.profile_summary`, `memory.episode`), no tool loop and no distinct stance or model family. They fail Fable's own criterion.
  - *Would change my mind:* a profiling job that needs an iterative, judgement-driven tool loop, such as reconciling schemas across many files. Even then it becomes a `profile` step run by `data_engineer`, not a new agent.
- **Levels L0–L4 plus a data policy.** I adopt Fable's L2 (network egress or paid calls). I keep a separate **L4 for destructive actions**: confirmed per action with the exact list echoed, never approved automatically, and never pre-approved at a plan gate (Noetrix's "destructive" tier).
  - The data policy (`cloud_ok | redacted | local_only`) already exists in `ds_agents.llm` (`data_policy`, provider `locality`). Fable's design has nothing that stops dataset rows from reaching cloud models.
  - *Would change my mind:* only the owner declaring that all of the owner's data may go to cloud providers.
- **ETA aggregation.** Fable's §10 says "plan ETA = longest path" but then "remaining = Σ remaining steps", and a sum over-estimates any parallel DAG.
  - Keep critical-path aggregation, with a seeded Monte Carlo band (cheap for fewer than 50 nodes) and a survival-conditional estimate for running steps. Calibrate the p80 to 75–85% coverage.
  - *Would change my mind:* if the simple critical path meets the coverage target in M8, drop the Monte Carlo.
- **Containers, not Windows host processes.** On Windows, psycopg's async mode needs the selector event loop, and that loop has no asyncio subprocesses. ARGUS's tunnel supervisor calls `asyncio.create_subprocess_exec` (`webapp/tunnel.py:58`). Postgres must use a named volume, never an NTFS bind mount.
  - *Would change my mind:* an M0 run showing a native gateway that is stable with a pinned loop policy.

## 4. Proposed merged decision table

| D | Merged decision |
|---|---|
| D1 | The plan is data, read by a level-triggered scheduler. Durable substrate: **DBOS (Opus) vs LangGraph kernel (Fable), decided by the M0 bake-off**; a tie goes to LangGraph. The Agent SDK is an optional executor; Managed Agents is rejected. |
| D2 | python-telegram-bot `>=22.8,<23`, long polling, one gateway, a new token; webhook only on a VPS. |
| D3 | Linux containers: `gateway` (bot + Mini App :8797), `orchestrator` (control API :8790 + scheduler and workers), `sandboxd` (the only Docker client), `postgres`, `cloudflared`; Phoenix and MLflow optional. Queue in Postgres; 2–3 runs plus an interactive lane. |
| D4 | Postgres 17 on a named volume holds runs, revisions, events, ledger, gates, artifact registry, `step_stats` and the substrate's tables. DuckDB plus Parquet per project. Artifacts on `A:/DS_Agents` with `art://` paths and a sha256; `ArtifactStore` local now, S3 later. |
| D5 | Long-lived per-project kernels (`ds-py`, `ds-r`, `ds-dl`) created only by `sandboxd`, on an **internal per-project network** (no egress); non-root, read-only root, capabilities dropped, limits. Hot data on ext4; results committed at step end; one cell per step. Packages only via gated image builds. |
| D6 | 7 agents: intake, planner, researcher, data_engineer, analyst (profiles stats/ml/ts/causal/nlp/viz/maths), critic (passes: plan, results, grounding), reporter. Profiler and librarian are services; domains are cookbooks plus skills. |
| D7 | Typed IR; immutable revisions; a digest over steps, cookbook versions, input digests, engines snapshot and recorded choices; a locked pre-registration block; checks by id; idempotency keys; gates by level; plan determinism checked in CI. |
| D8 | T0–T3 with Fable's signal rules and my hysteresis; T1 skips the planner LLM; tier decisions are events. |
| D9 | Each sub-question gets a kind and a route: compute; Noetrix by question shape; ARGUS or light web for current facts; labelled model knowledge; or the owner. Evidence carries provenance, credibility and verified quotes. Numbers cite computed evidence only. |
| D10 | Markdown with YAML front matter, a SKILL.md body and CSV decision tables; restricted condition grammar compiled to an AST; golden tests; Fable's catalogue (81 ids) built in waves. |
| D11 | The existing `ds_agents.engines` port, with the role catalogue in §5. The judge runs on a different model family when a key exists; otherwise a diversity banner appears. |
| D12 | The Postgres event log (plus a JSONL mirror) is the source of truth; OTel to Phoenix; MLflow for experiments. ETA from `step_stats` with priors, aggregated along the critical path with a p50/p80 band and calibration tracking. |
| D13 | ARGUS's console stack; screens are the union of both proposals. SSE read through `fetch` with a session token; polling as fallback, and always polling on a quick tunnel. |
| D14 | A named Cloudflare tunnel; Tailscale Funnel as the alternative; a quick tunnel only in development; admin UIs never public. |
| D15 | ARGUS over HTTP with a service token and `origin`/`notify` flags (a small ARGUS PR); one ARGUS run at a time; findings become evidence; when busy, queue with an ETA. |
| D16 | The existing `noetrix_client.py` (`/search`, `/evidence_pack`, `/chunks`, ladder climbed once) plus per-role grounding; semaphore, per-run cache, circuit breaker; MCP secondary; replicas later. |
| D17 | One owner; secrets per container, never in sandboxes or prompts. Levels: **L0** read/compute, **L1** workspace write, **L2** egress/paid, **L3** external write or vault ingest, **L4** destructive (confirmed per action). Declared L2 is approved at the plan gate within budget. `data_policy` is enforced. Fetched content is data; an injection test suite. |
| D18 | Fable's suites, plus synthetic-truth generators for the trap and workflow suites, plus recorded-call replays as CI goldens. Deterministic checks first; judges from another family with κ; paired bootstrap; a sealed test split. Gates: goldens 100%, determinism 100%, trap recall ≥ 90%, success within −2 points, plus bounds on cost and ETA coverage. |
| D19 | PC (Docker data under `A:`) → hybrid (control plane on a VPS, workers on the PC via Tailscale) → AWS (gVisor, RDS, S3, EKS). |
| D20 | M0 spikes and the D1 bake-off → roles and Postgres schema → executor → sandbox and T1 → checks, critic and first cookbooks (T2) → knowledge routing → Mini App → ETA and evaluation → breadth → hardening. Contracts frozen per milestone; Opus for kernel, sandbox and reviews; Sonnet for content, UI and tests. |

## 5. Final engine role catalogue

The table edits the provisional `roles.py` with minimal churn. It keeps the existing purpose-based ids, adds three roles and changes three policies or formats; cost per agent comes from the step owner in each `CallRecord`.

| Role | Tier | JSON | Policy | What the policy does | Used by |
|---|---|---|---|---|---|
| `intake.classify` | cheap | yes | degrade `rules_classification` | keyword and size rules pick the tier; the owner confirms | intake |
| `intake.clarify` | cheap | **yes** (changed) | degrade `ask_generic_questions` | the fixed question template, shown as buttons | intake |
| `chat.answer` | strong | no | raise | the T0 answer fails visibly | intake |
| `plan.draft` | frontier | yes | raise | cookbook choice, parameters, pre-registration draft | planner |
| `method.select` | strong | yes | **degrade `owner_choice_gate`** (changed) | on a table tie, the owner picks from the enumerated options | planner |
| `plan.repair` | strong | yes | raise | the step's `on_exhausted` policy applies (usually ask the owner) | planner |
| `plan.review` | judge | yes | degrade `unreviewed_plan_banner` | the plan goes to the gate marked "not reviewed"; auto-approve is off | critic (plan pass) |
| `knowledge.route` | cheap | yes | degrade `rules_routing` | the static route table | researcher |
| `research.digest` | cheap | yes | skip_item (**new**) | that source is dropped from the evidence | researcher |
| `knowledge.synthesize` | strong | no | raise | may be bound to the `noetrix` provider kind | researcher |
| `data.profile_summary` | cheap | **yes** (changed) | skip_item | the raw profile is shown without semantic labels | profiler service |
| `specialist.reason` | strong | no | raise | interpretation and next action inside a step | analyst, data_engineer |
| `code.write` | strong | no | raise | — | analyst, data_engineer |
| `code.repair` | strong | no | raise | — | analyst, data_engineer |
| `util.digest_output` | cheap | no | degrade `head_tail_truncation` (**new**) | large tool output is digested *before* it enters the append-only history | step runtime |
| `review.critique` | judge | yes | degrade `unreviewed_output_banner` | the deliverable is marked "not reviewed"; the report gate becomes manual | critic (results pass) |
| `review.grounding` | judge | yes | skip_item | that batch's claims are marked unjudged; numbers the deterministic matcher cannot find are cut | critic (grounding pass) |
| `report.section` | strong | no | skip_item | a gap banner; listed in `ALL_SKIPPED_RAISES` so a report with no sections raises instead of shipping hollow | reporter |
| `report.summary` | cheap | no | degrade `first_paragraph_summary` | — | reporter |
| `memory.episode` | cheap | yes | skip_item (**new**) | the episode is stored with structured fields only | librarian service |
| `util.extract` | cheap | yes | skip_item | that item is dropped | any |
| `util.title` | cheap | no | degrade `timestamp_title` | — | any |

**Classes.** Must-raise: `chat.answer`, `plan.draft`, `plan.repair`, `knowledge.synthesize`, `specialist.reason`, `code.write`, `code.repair`. Add `ALL_SKIPPED_RAISES = {report.section}`.

## 6. Factual corrections of Fable's document

1. **Noetrix response fields (§14).** `/search` returns `results`, not `sources`. `/query` returns `sources` and `/evidence_pack` returns `evidence` (the moderator checked `serve_api.py`; our `noetrix_client.py` agrees).
2. **Sandbox networking (D5).** A container started with `--network none` has only loopback, so the orchestrator cannot reach a `jupyter_kernel_gateway` inside it over TCP, and the kernel cannot reach a "Postgres service". It needs an internal per-project network, or an exec/socket transport.
3. **SSE through the tunnel (D13 + D14).** "SSE works through the tunnel" conflicts with the quick-tunnel fallback: quick tunnels do not support SSE (Cloudflare's docs, checked in Round 1). Also, a browser `EventSource` cannot send the `Authorization: tma …` header that ARGUS's API requires, so it needs `fetch` streaming or a session token.
4. **ETA (§10).** It says "longest path" and also "Σ remaining steps"; these are inconsistent for parallel steps.
5. **Catalogue size (§8).** It is labelled "65 ids" but lists **81** distinct ids.
6. **Native host processes (D3).** On Windows, psycopg async (which `AsyncPostgresSaver` uses) needs the selector event loop, which cannot run asyncio subprocesses. ARGUS's tunnel supervisor depends on them (`tunnel.py:58`). This is unaddressed, not wrong.
7. **Postgres volume (D4, `var/`).** A Postgres data directory bind-mounted from NTFS runs into ownership and permission checks and slow fsync; it must be a named volume (with the VHDX relocated under `A:` for C1).
8. **Engines names (D11).** The real package is `ds_agents`, the driver kind is `anthropic` (not `anthropic_native`), and there are four tiers including `frontier`.
9. **`defer` (§1 note).** `defer` is now verified in current LangGraph docs, but it waits for pending tasks "anywhere in the graph", so it cannot serve as a per-branch join.
