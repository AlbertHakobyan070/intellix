# SPEC — DS Agents system specification

> **What the system is and how it behaves**, independent of implementation detail. Product intent:
> [`PRD.md`](PRD.md). Technical design: [`TRD.md`](TRD.md). Decisions: [`debate/CONSENSUS.md`](debate/CONSENSUS.md).
> Normative words: **must**, **must not**, **should**, **may**.

---

## 1. System context

```mermaid
flowchart LR
  OWNER((Owner)) -- chat --> TG[Telegram]
  OWNER -- Mini App --> TG
  TG <--> DSA["DS Agents<br/>(PC today; VPS/AWS later)"]
  DSA -- method & owner-material evidence --> NX["Noetrix<br/>course-vault RAG"]
  DSA -- judged web research --> AR["ARGUS<br/>research bot"]
  DSA -- completions --> LLM["LLM providers<br/>Claude · OpenAI-compatible · local"]
  DSA -- data in --> SRC["Data sources<br/>files · URLs · APIs · databases"]
  DSA -- gated writes --> EXT["External systems<br/>databases · vault · git"]
```

DS Agents serves **one owner**. It accepts requests in Telegram, turns them into plans, executes them on the
owner's machine, and returns deliverables. It **must not** act on external systems without the owner's approval.

## 2. Components and responsibilities

| Component | Responsibility | Must not |
|---|---|---|
| **gateway** | Telegram I/O: commands, messages, files, cards, buttons; the single poller of the bot token | run plans; hold provider keys beyond the bot token |
| **api** | Mini App server: auth (`initData` → session), REST, live stream, uploads, Agent Studio presence (a pure projection of the event log) | expose anything but the console; run plans; store or invent presence state |
| **orchestrator** | intake → plan → execute → review → deliver: the scheduler, step runtime, engines, knowledge clients, ledger, publisher, outbox | talk to Docker directly |
| **sandboxd** | create, exec, limit and reap project kernels from pinned images | accept arbitrary flags, mounts or images from callers |
| **kernels** | run Python / R / SQL cells for one project; write artifacts | reach the network (unless a step's approved egress), hold secrets |
| **postgres** | system of record: runs, plans, events, journal, ledger, gates, outbox, artifacts, stats | live on an NTFS bind mount |
| **cloudflared** | the Mini App's public HTTPS entry | route anything but the console paths |

## 3. The team

**Agents** (roles with decision authority, a tool profile and a model binding):

| Agent | Decides | Desks / skill areas | Highest side-effect level |
|---|---|---|---|
| `intake` | tier, parameters, which questions to ask; answers T0 | triage, vault answers | L0 |
| `planner` | cookbooks, parameters, pre-registration draft, replans; method choice on table ties | planning | L0 |
| `researcher` | knowledge route per sub-question; what counts as evidence | Noetrix navigation, literature review, light web, ARGUS | L2 (paid search, ARGUS) |
| `data_engineer` | how data is acquired, modelled, stored, moved, packaged | acquisition & licence/PII · ELT & data quality · DB/ERD/DWH design · MLOps packaging | L3 (external writes, gated) |
| `analyst` | how data is analysed within the locked plan | EDA & features · statistics & probability · maths · ML/DL · NLP/GenAI · time series · causal & experiments · BI & marketing · visualisation | L1 (workspace) / L2 (GPU, paid) |
| `reporter` | how results are communicated; computes nothing | reports, notebooks, memos, slides, chat summaries | L1 |
| `critic` | whether a plan, a result or a report may proceed | methodology, leakage, grounding | L0 (read-only sandbox) |

**Services** (deterministic code, not agents): profiler, compiler/validator, checks runner, librarian (memory,
MLflow mirror, gated vault ingest), ETA estimator, ledger, PII/licence scanners, egress filter, publisher.

## 4. Requests and tiers

Every inbound message becomes a **run**. Intake classifies it:

| Tier | Behaviour | Gates | Default cap |
|---|---|---|---|
| **T0 answer** | one answer, at most one knowledge route, labelled with its source | none | $0.03, 30 s |
| **T1 task** | one single-step cookbook compiled without the planner LLM | L3+ only | $0.25, 5 min |
| **T2 workflow** | planner compiles 1–2 cookbooks + knowledge steps; critic reviews plan and results | plan gate (auto-approved within policy), report gate when the critic degrades | $3, 60 min |
| **T3 project** | phases, each a gated T2-style plan, with project memory | every phase gate, never auto-approved | $10 per phase |

Rules:
- The owner **may** force a tier (`/ask`, `/task`, `/plan`, `/project`).
- The system **must not** enter T3 automatically and **must not** escalate twice in a row on its own.
- An SRM or leakage flag **must** open a gate at any tier.
- Missing parameters **must** be asked in one batched question card with defaults.

## 5. Plans

A **plan** is an immutable, versioned document (Plan IR) with a digest. It lists steps, their owners (agents),
inputs and outputs (artifact contracts), allowed tools and side-effect levels, acceptance checks, budgets,
retries, failure policies, gates and a **pre-registration block**.

- **Compilation must be deterministic**: the same cookbook versions, data-profile digest, goal parameters,
  preferences and recorded choices produce the same digest.
- **Method choices** (test, model family, CV scheme, forecasting ladder, database engine) **must** come from
  versioned decision tables; the LLM is consulted only on a table tie or unknown, and on its failure the owner
  chooses. Every choice is recorded with its rule or rationale and the alternatives.
- **Pre-registration** (hypotheses, primary metric, α and sidedness, multiplicity correction, stop rule, CV scheme,
  baselines, holdout fingerprint) **must** be locked at the plan gate. Profiling for confirmatory tasks **must** be
  outcome-blind before the lock. A later change is a **deviation** the owner must acknowledge; exploratory
  results are labelled and **must not** support confirmatory claims.
- A **replan** produces a new revision with a reason; the owner approves it if the budget grows by more than 50 %
  or a new L3+ side effect appears.
- A plan **may** be **forked** from any step (upstream artifacts reused by hash) and **replayed** offline.

### Plan lifecycle

```mermaid
stateDiagram-v2
  [*] --> drafted: planner compiles
  drafted --> reviewed: critic plan pass
  reviewed --> awaiting_owner: gate required
  reviewed --> locked: auto-approved within policy
  awaiting_owner --> locked: approve
  awaiting_owner --> drafted: edit (new revision)
  awaiting_owner --> rejected: reject
  locked --> executing
  executing --> drafted: replan (new revision)
  executing --> [*]: run ends
  rejected --> [*]
```

## 6. Runs and steps

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> classifying
  classifying --> answering: T0
  classifying --> planning: T1-T3
  planning --> gated: plan gate
  gated --> running: approved
  gated --> cancelled: rejected
  running --> waiting: gate, question or quota pause (only that branch)
  waiting --> running: answered / quota refilled
  running --> draining: cancel requested
  draining --> cancelled: current step finished, state kept
  running --> reviewing: all steps done
  reviewing --> report_gate: critic degraded or owner policy
  reviewing --> delivered
  report_gate --> delivered
  answering --> delivered
  running --> failed: a step exhausted with abort
  cancelled --> queued: /continue
  delivered --> [*]
```

Step attempt states: `ready → running → (succeeded | failed | skipped | degraded)`; a failed attempt **may** retry
up to its limit with fresh context; on exhaustion its `on_exhausted` policy applies (`replan`, `degrade:<name>`,
`skip`, `ask_owner`, `abort`).

Guarantees:
- A step **must** be scheduled as soon as its inputs exist (no waiting for unrelated branches).
- A gate or question **must** block only its own branch.
- After a crash, reboot or sleep, a run **must** resume from its last completed call; completed calls **must not**
  be re-issued or re-charged.
- An external write (L3+) **must** execute at most once.
- Two workers **must not** drive the same run.

## 7. Execution

- Code runs only in the project's **kernel** (Python, R, DuckDB SQL), one notebook cell per step attempt, with
  the step's seed. Kernels have no network unless the step declares approved egress to allow-listed hosts.
- Data moves between steps as **artifacts** (Parquet, DuckDB tables, JSON specs, figures, models, notebooks,
  reports), identified by sha256 and referenced by `art://` URIs. **Raw rows must not enter prompts** beyond the
  project's data policy.
- New packages are installed only by building a derived image, after approval.

## 8. Knowledge and evidence

Each sub-question gets a **kind** and a **route**:

| Kind | First route | Then |
|---|---|---|
| empirical (about this data) | compute | — (never answered from memory) |
| method / definition | Noetrix (`concept`) | labelled model knowledge |
| procedure / "how did I do X" | Noetrix (`code`, name the library) | labelled model knowledge |
| derivation | compute (sympy + numeric check) | Noetrix for notation |
| current fact | light web | ARGUS if decision-critical |
| literature / state of the art | ARGUS | Noetrix books |
| owner context / preference | ask the owner (with a default) | memory of past decisions |

- **Evidence** records route, provenance (`authored | source | web | computed | owner | model`), locator, verbatim
  quote (re-checked before citing), and credibility. Noetrix **generated** text **must never** be evidence.
- **Every number in a deliverable must trace** to a computation (artifact + cell) or a citation; untraceable
  numbers are cut and listed.
- **Conflicts** are recorded; a report **must not** hide an open conflict. Computation wins on questions about
  the data (after checking the pipeline), the freshest authority on time-sensitive facts, the owner's material on
  notation; method conflicts go to the owner with a default.

## 9. Review

The **critic** runs three passes:
1. **plan** — methodology, pre-registration completeness, CV and leakage design, power, side effects;
2. **results** — deterministic checks first (`schema.* dq.* stat.* leak.* model.* fc.* causal.* report.* repro.*`),
   then judgement on assumptions, effect sizes, multiplicity, variance, calibration;
3. **grounding** — every claim and number in the report against artifacts and evidence.

The critic **should** run on another model family than the writers; when it cannot, a diversity banner is shown.
A skipped critic batch **must never** count as a pass.

## 10. Side effects and data policy

| Level | Meaning | Approval |
|---|---|---|
| L0 | read / compute | none |
| L1 | write the project workspace | none |
| L2 | network egress or paid calls | at the plan gate, within budget |
| L3 | external write or vault ingest | gated; executed once via the outbox |
| L4 | destructive (delete, drop, overwrite external) | confirmed per action with the exact list; never auto-approved; never pre-approved |

**Data policy** per project: `cloud_ok` (≤ 20 masked rows may reach cloud models), `redacted` (no rows; schemas and
aggregates only), `local_only` (only local models; enforced in the engine facade before any request).

## 11. Interfaces

- **Telegram**: commands in [`PRD.md` §6](PRD.md#6-telegram-commands); cards (progress, plan gate, approval,
  question, result, problem) in [`CONSOLE_UX_BRIEF.md` §7](CONSOLE_UX_BRIEF.md#7-telegram-chat-surfaces). One
  progress card per run, edited at most every 3 s; messages ≤ 4,096 characters.
- **Mini App**: screens and flows in [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md).
- **Agent Studio**: `GET /api/studio` (snapshot), `GET /api/studio/stream` (presence deltas), `GET /api/runs/:id/studio/timeline` (replay) and `/team` in chat. Each agent has one presence state at a time, the highest of `waiting_owner > blocked > paused > handing_off > reviewing > working > thinking > queued > waiting > done > idle` over its activities; presence is a deterministic function of events, plan revisions and the instant, and a lost stream is shown as stale ([`AGENT_STUDIO.md`](AGENT_STUDIO.md)).
- **Noetrix**: [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md). **ARGUS**: [`ARGUS_INTEGRATION.md`](ARGUS_INTEGRATION.md).
- **LLM providers**: through the engines registry only (`ds_agents.llm.complete(role, …)`); no other code
  imports a provider SDK.

## 12. Operability

- **Events**: every run has an append-only event log with a gapless sequence; the chat card, the console and the
  Agent Studio are views of it.
- **ETA**: estimated from past durations of the same step kind (never guessed); shown as p50/p80 with its basis
  ("from N past runs" or "prior"); time waiting for the owner shown separately.
- **Cost**: every LLM call reserves budget before it is sent and commits the actual cost after; caps per call,
  step, run and day; an alert at 80 %; at the cap, the step's policy applies.
- **Health**: `/status` and the Ops screen show every component; a component going down produces one message and
  one when it is back.
- **Cancel** drains (the current step finishes, state is kept); `/continue` resumes.

## 13. Degradation rules

Nothing degrades silently. Each degradation has a **name**, an **event**, and a **banner** on the deliverable:

| Situation | Behaviour |
|---|---|
| a role's engines all fail | its policy: raise (step fails), skip the item (listed), or the named degradation |
| every provider out of quota | the run pauses at the step (`paused_quota`) and resumes when quota returns |
| Noetrix down | grounding runs ungrounded with a banner; required grounding fails the step |
| ARGUS busy / down | queue with ETA / degrade to light web + Noetrix + labelled model knowledge |
| critic unavailable | deliverable marked "not reviewed"; the report gate becomes manual |
| kernel OOM | one retry on a larger profile; then the step's policy |

## 14. Glossary

**Artifact** — an immutable output identified by sha256. **Cookbook** — a versioned workflow template that compiles
into plan steps. **Skill pack** — knowledge + checks + decision tables + rubrics loaded into an agent for a step.
**Desk** — a specialist profile of an agent (e.g. `analyst` · statistics). **Decision table** — a CSV of first-match
rules choosing a method. **Gate** — a point where the owner decides. **Evidence bundle** — the evidence gathered for one
sub-question. **Journal** — the record of every LLM/tool call of a run, enabling resume and replay. **Outbox** — the
at-most-once queue for external side effects. **Run substrate** — the durable execution layer under the scheduler
(the in-house reconciler on Postgres, plan A per ADR-0001; DBOS Transact is plan B).
