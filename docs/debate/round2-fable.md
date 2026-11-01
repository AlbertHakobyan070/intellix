# Round 2 — Fable's cross-critique of Opus's Round 1

Verified for this round: LangGraph docs (interrupts, graph API), DBOS Transact docs (workflows, queues), psycopg 3 async docs; locally, Noetrix `serve_api.py` (0.32.0: `/search` → `results`, `/query` → `sources`, `/evidence_pack` → `evidence`), `docs/api.md`, and the existing `src/ds_agents/` engines package (four tiers, three provider kinds, grounding, `RunLedger`, `CallRecord` with observer; pytest is not installed here, so the 62-test claim stands unverified by me).

## 1. Answers to Opus's three challenges

**Q1 — replay and topology.** First a correction of premise: Round 1 never proposed an LLM supervisor or a graph compiled from the plan. The kernel graph was fixed and the plan was data, so "a replan breaks checkpoint or topology compatibility" does not apply to it. The two objections that *do* apply I have verified and concede:

- *Supersteps are barriers.* The graph-API docs: "Nodes that run in parallel are part of the same super-step"; the next superstep starts when the current one ends. A scheduler node that fans out ready steps with `Send` therefore cannot dispatch what a 30-second EDA step unblocked until the 20-minute training step beside it finishes. The Functional API (`@entrypoint`/`@task`) removes the barrier for task futures but not the next point.
- *`interrupt()` pauses the whole thread.* The interrupts docs: "Graph execution gets suspended", "The node restarts from the beginning of the node where the interrupt was called when resumed", and simultaneous interrupts on parallel branches are resumed together. A branch-local `ask_owner` (an SRM failure) would freeze a parallel profiling branch. Opus's reconciler and DBOS both block only the gated branch.

What I persist for an offline replay to byte-identical artifacts, now adopting Opus's journal: the plan revision digest (RFC 8785), the engines snapshot, cookbook/skill/image digests, `seed_root` with per-step seeds, `step_key = H(plan_digest, step_id, input hashes, skill digests, engines digest, image digest, seed)`, one journal row per LLM/tool call keyed `(step, attempt, call_seq, request_digest)` with request and response bodies in the CAS, every sandbox cell's source and outputs, and every artifact digest. The existing `CallRecord` already carries `run_id`, `step_id` and `attempt`; it needs `call_seq` and `request_digest`. Replay drives the same pure `schedule()` with a driver that serves recorded responses; cells re-execute; digests must match, with a declared tolerance for DL steps whose GPU kernels are not bit-stable. A mid-run replan is a new revision: upstream artifacts reused by hash, downstream steps re-keyed; a change to a pre-registered item is a `protocol.deviation` that needs the owner.

**Q2 — Windows reality.** I concede the layout and go further on two points.

- *Where state lives.* Postgres in a named ext4 volume, never a bind mount (fsync and ownership fail on 9P). DuckDB files and kernel working sets in the `dsa_projects` volume (DuckDB needs POSIX locks; 9P locks are unreliable). C1 is honoured by relocating the Docker Desktop disk image to `A:\DS_Agents\runtime\docker-data` (a global setting, so Noetrix's volumes move too if it is ever containerised; an ADR) and publishing write-once copies to `A:\DS_Agents\workspace`. Only `workspace\inbox` is bind-mounted, read by `/ingest` into the CAS. My Round-1 "bind-mount `A:/` with a hot cache" is withdrawn.
- *psycopg and the Proactor loop.* psycopg's docs: "On Windows, Psycopg is not compatible with the default ProactorEventLoop." Forcing the Selector loop breaks `asyncio` subprocess pipes, which the tunnel supervisor and any kernel control need. No single native process can have both, so every Python service runs as a Linux container. Note that the repo's `docs/TELEGRAM_PC_LINK.md` §6 still schedules gateway, orchestrator and sandboxd as Windows Task Scheduler host processes; it must be rewritten to a Compose stack.
- *Docker Desktop starts only at sign-in.* Two options for M0: (a) auto sign-in plus "start Docker Desktop at login" (simplest, least secure); (b) Docker Engine CE inside a systemd-enabled WSL2 distro started by a Task Scheduler job "At startup" (`wsl -d ds-agents --exec systemctl start docker`), which removes the Desktop GUI and licence from the boot path. I prefer (b) for unattended reboots; the M0 spike decides.
- *WSL2 memory.* `.wslconfig` `memory=` at about half of RAM, `autoMemoryReclaim=gradual`; `sandboxd` admits a kernel only when free memory covers its profile; one retry on a larger profile after OOM (Opus). Noetrix today runs natively on Windows, so its 4.2 GB sits outside the WSL2 cap; if it is containerised the cap must include it.
- *After an unattended reboot.* The startup task brings the stack up; pending workflows resume from their last completed step; kernels are caches rebuilt from artifacts; the gateway posts "back online: N runs resumed, M gates pending" and re-posts the gate cards.

**Q3 — agents versus skills; MCP versus HTTP.** Concede eight agents. My `profiler` has no distinct permission profile: it is deterministic code plus the existing cheap `data.profile_summary` role, so it becomes the first `tool` step of `eda.profile`. My `librarian` (memory, MLflow, gated vault ingest) merges into `mlops`, whose L3 profile is the right home for post-delivery external writes. `reporter` is `writer`; `intake` is `concierge`. What survives from my roster: per-step skill bundles with library allow-lists for `analyst`, and the critic's three passes (plan, results, grounding). On MCP: we agree. Backpressure is owned by the orchestrator's `NoetrixClient` (already in `ds_agents/engines/noetrix_client.py`, synchronous, wrapped in `to_thread`) with a semaphore of 4, a per-run cache and a circuit breaker; the typed contracts are its dataclasses, versioned by probing `/schema` and `/health` at run start. MCP is for Claude Code sessions only.

## 2. Concessions

- **D1**: no LangGraph kernel. Barriers, global pause, opaque checkpoints and the need for a Postgres queue anyway are all verified or self-evident. ARGUS reuse is unaffected: what ports is the bot side (progress card, gate buttons, attach-on-action, drain semantics as a control command), not the graph.
- **D3**: all Python in Linux containers; `api` separate from `gateway`; `sandboxd` as the sole Docker client; `NOTIFY` wake-ups.
- **D4**: content-addressed `art://<project>/<sha256>` for immutable blobs (the mutable DuckDB warehouse stays a volume file with exported snapshots); Postgres 17 in a volume.
- **D5**: a kernel agent over `jupyter_client` inside the container instead of a kernel gateway's WebSocket protocol in the orchestrator; digest-pinned images; gated derived images for new packages.
- **D6**: eight agents (above).
- **D7**: `on_exhausted: replan | degrade | skip | ask_owner | abort`, the outbox for L3+ tools, and the journal.
- **D12**: lognormal durations with conjugate priors and Monte Carlo over the DAG. Refinement: use a Normal-inverse-gamma update so σ is learned per key rather than adjusted monthly, and report p90 coverage as a bench metric.
- **D13**: SSE read through `fetch` and a `ReadableStream` (`EventSource` cannot send `Authorization`); polling behind a quick tunnel (no SSE, 200 requests in flight).
- **D17**: L0–L4 with per-project `data_policy`; both `DataPolicy` and provider `locality` already exist in `ds_agents/engines/schema.py` and are enforced in `llm.py`.
- **Noetrix facts**: my Round-1 §14 was wrong that `/search` returns `sources`; it returns `results` (and HTTP 200 with `error` on a bad knob or failed rerank). Opus's §14 corrections all check against `docs/api.md`.
- **Methodology**: Welch by default and no pre-test gatekeeping; SRM failure → ask the owner. Already mine, and agreed.

## 3. Holds

**H1 — DBOS Transact as the durable-execution substrate, not an in-house reconciler.** Opus lists DBOS as plan B. It should be plan A, because Opus's 1.2k-LOC reconciler re-implements what DBOS ships as an MIT library on Postgres: workflows that "resume the workflow from the last completed step"; steps that once completed "are never re-executed"; a custom workflow ID that "acts as an idempotency key"; queues with worker and global concurrency, a `limiter` that "suits rate-limited APIs such as many LLM APIs", priorities, deduplication, partition keys (`partition_concurrency=1` keyed by project gives one running kernel job per project), durable timeouts; `DBOS.recv` / `set_event` for waiting on a decision; `DBOS.wait_first` for "schedule as others complete". The mapping: run = workflow; step = child workflow enqueued with the deterministic id `run/step/attempt`; a gate = a child workflow blocking on `recv` with a durable 24-hour timeout, so only its branch waits; resource gates = queues (`llm:<provider>` with a limiter, `noetrix` at 4, `argus` at 1, `kernel` partitioned by project); replay = DBOS's recorded step outputs plus our journal, with `DBOSStepNondeterminismError` as a free divergence check. The determinism rule ("a workflow function must be deterministic; non-deterministic work belongs in steps") is exactly the shape of a Plan IR interpreter. What we still own is the pure `schedule()` policy, the step runtime and the event log, which is where the DS value is, not leases, fencing and kill -9 matrices. On the comparison criteria: replans are data in all three options; resume is automatic in DBOS and custom in the reconciler; replay is journal-based in both; ARGUS run-driver reuse is bot-side in both; build risk is lowest with DBOS and highest with the reconciler; the owner's expectation of LangGraph is met by neither, and the owner's Round-1 report's LangGraph leads were about graph mechanics we no longer need. *What changes my mind:* an M0 spike in which DBOS fails any of (a) a branch-local gate surviving a kill -9 and a 24-hour timeout, (b) a dynamic DAG driven by `wait_first` replaying deterministically, (c) fork-from-step with artifact reuse by hash, (d) its system schema or version churn colliding with our migrations. Then Opus's reconciler, specified against DBOS's semantics.

**H2 — the pre-registration block and `protocol.deviation` events in the Plan IR.** Opus has holdout fingerprints and critic rubrics; a rubric reviews what it is shown, pre-registration constrains what may be run (primary metric, hypotheses, alpha, multiplicity, stop rule, CV scheme, baselines), locked into the revision digest at the plan gate. *Changes my mind:* a traps-suite result showing peeking and multiplicity gaming caught at the same rate without it.

**H3 — deterministic decision tables as versioned skill-pack data.** `tables/*.yaml` (test selector, model family, CV scheme, forecasting ladder, DB selection) with golden tests, emitting a `MethodChoice` artifact `{selected, alternatives, rule}`; the `method.select` LLM role runs only on `tie`/`unknown` and is recorded. Opus's cookbooks say "test choice from diagnostics" in prose. *Changes my mind:* an LLM-chosen method matching the tables' traps-suite pass rate across three model families.

**H4 — the bench includes the owner's graded coursework and public DS-agent subsets, not only synthetic truth.** Synthetic truth measures correctness; the owner's homework measures "done the way I was taught", which is the partner experience; DSBench/DA-Code/DataSciBench/DAComp subsets place us against the field quarterly. Additive, so no evidence needed to merge.

**H5 — judge-family diversity enforced, not only warned.** `review.*` and `plan.review` bind to a non-Claude judge wherever a key exists (the `hybrid` profiles already bind Gemini as judge); the all-Claude profiles carry a persistent banner in the report header and the Mini App. Kept from both proposals: SRM or leakage flags gate regardless of tier; never enter T3 automatically.

## 4. Proposed merged decision table

| D | Merged decision |
|---|---|
| D1 | Plan IR interpreted by a pure `schedule()`; durable execution, queues, branch-local gates, recovery and fork on **DBOS Transact over Postgres** (M0 spike; Opus's reconciler as the fallback, specified against DBOS semantics); LangGraph dropped from the core; `executor: claude_agent_sdk` flagged, M9. |
| D2 | python-telegram-bot 22.x, long polling in `gateway`, webhook mode only on the VPS. |
| D3 | Compose services `postgres`, `gateway`, `api`, `orchestrator`, `sandboxd`, `kernel-*`, `cloudflared`, optional `phoenix`/`mlflow`; no native Windows Python; `TELEGRAM_PC_LINK.md` §6 rewritten accordingly. |
| D4 | Postgres 17 (pgvector image) as the system of record; CAS `art://<project>/<sha256>`; Parquet lake + DuckDB per project in ext4 volumes; `workspace\` as write-once published views; Docker disk image under `A:\DS_Agents\runtime`. |
| D5 | Per-project hardened kernels (`ds-py`, `ds-py-ml`, `ds-py-gpu`, `ds-r`) with a kernel agent, no egress, notebook journaling, memory admission control. |
| D6 | Eight agents: concierge, planner, researcher, data_engineer, analyst (skill bundles per step), mlops (+ memory and gated vault ingest), writer, critic (three passes, other family). |
| D7 | Opus's pydantic IR (digests, `step_key`, outbox, replay, fork) + the pre-registration block, the checks taxonomy and `MethodChoice` artifacts. |
| D8 | T0–T3 with deterministic features + one Haiku call; never T3 automatically; SRM/leakage → gate at any tier. |
| D9 | Opus's route table (incl. light web) + conflict rules (computation wins on data; pipeline suspect before "finding"; method conflicts to the owner with a default); Evidence Bundles with multiplicative credibility. |
| D10 | YAML cookbooks with structured `when:`; `SKILL.md` packs with `checks/`, `templates/`, `rubrics/` and `tables/`; goldens in CI. |
| D11 | The existing `ds_agents` package as is (tiers cheap/strong/frontier/judge; kinds openai_compatible/anthropic/noetrix; grounding; `RunLedger`); role catalogue in §5; profile names as in `ds_agents_engines.json`. |
| D12 | Postgres event log as truth (gapless `seq`, `NOTIFY`), OTel → Phoenix, MLflow mirror; lognormal ETA with conjugate priors (NIG) and DAG Monte Carlo; p90 coverage tracked. |
| D13 | ARGUS console port; SSE via `fetch` with cursor polling fallback; screens: Opus's set + a data-profile view and a critic panel (checks, deviations). |
| D14 | Named Cloudflare tunnel to `api` only; Tailscale Funnel fallback; quick tunnel = polling mode. |
| D15 | ARGUS over its HTTP console API with a service token and `origin=dsa` (three small ARGUS WPs); `argus` queue concurrency 1. |
| D16 | Typed async Noetrix client (semaphore 4, cache, breaker, probes); MCP for Claude Code sessions; replicas later. |
| D17 | L0–L4 gates + `data_policy` per project; secrets per container; `sandboxd` the only Docker client; fetched content as data. |
| D18 | Hermetic synthetic-truth tasks + owner-coursework goldens + traps + public subsets; deterministic checks, other-family judges, paired bootstrap, sealed test split; regression gates. |
| D19 | PC Compose → VPS control plane with PC workers over Tailscale → AWS (EKS gVisor pool, RDS, S3). |
| D20 | Opus's M0–M10 with M0 spikes extended by the DBOS spike and the WSL2 Docker-Engine boot spike; M5 adds the decision-table skill packs. |

## 5. Final engine role catalogue (merged roster)

Changes to `src/ds_agents/engines/roles.py`: four new roles, `method.select` moves from must-raise to degradable. Tiers unchanged.

| Role | Tier | JSON | Policy class (degradation) | Used by |
|---|---|---|---|---|
| `intake.classify` | cheap | yes | degrade (`rules_classification`) | concierge |
| `intake.clarify` | cheap | no | degrade (`ask_generic_questions`) | concierge |
| `chat.answer` | strong | no | raise | concierge, T0 (grounded via `RoleBinding.grounding`) |
| `plan.draft` | frontier | yes | raise | planner |
| `plan.repair` | strong | yes | raise | planner (replans) |
| `plan.review` | judge | yes | degrade (`unreviewed_plan_banner`) | critic, plan gate |
| `knowledge.route` | cheap | yes | degrade (`rules_routing`) | researcher |
| `knowledge.digest` *(new)* | cheap | yes | skip_item (page or finding dropped, listed) | researcher, light web |
| `knowledge.synthesize` | strong | no | raise | researcher; may bind to kind `noetrix` |
| `method.select` | strong | yes | degrade (`table_default_choice`, flagged) *(was raise)* | analyst, planner, on table ties only |
| `specialist.reason` | strong | no | raise | analyst, data_engineer |
| `design.schema` *(new)* | strong | yes | raise | data_engineer (ERD, DDL, DWH specs) |
| `code.write` | strong | no | raise | analyst, data_engineer, mlops |
| `code.repair` | strong | no | raise | same, bounded retries |
| `data.profile_summary` | cheap | no | skip_item (raw profile shown) | `eda.profile` step |
| `review.critique` | judge | yes | degrade (`unreviewed_output_banner`) | critic, results |
| `review.grounding` | judge | yes | skip_item (claims unjudged, never passed) | critic, report gate |
| `report.section` | strong | no | skip_item (gap banner) | writer |
| `report.summary` | cheap | no | degrade (`first_paragraph_summary`) | writer, Telegram card |
| `memory.summarize` *(new)* | cheap | yes | skip_item (no episode written, logged) | mlops, at delivery |
| `eval.judge` *(new)* | judge | yes | skip_item (task unjudged) | bench only |
| `util.extract` | cheap | yes | skip_item | any |
| `util.title` | cheap | no | degrade (`timestamp_title`) | concierge |

## 6. Factual corrections of Opus's document

1. **D11 / §12 M1**: the engines port is not future work in `dsa/engines/`; it exists as `src/ds_agents/engines/` with the native Anthropic driver (effort, `cache_control`, betas, refusal as `DriverError` kind `refusal`, streaming above 16k), the `noetrix` kind, per-role grounding, `RunLedger` and the observer hook. Opus's profile names (`balanced`, `max-quality`, `local`, `private-local`) do not match the file: `free-proxy`, `claude-max`, `claude-fable`, `hybrid`, `hybrid+noetrix`, `local-ollama`; and there are four tiers, not three.
2. **D11 risk** "Claude 5.5 rejects edited history on newer accounts": not among the cached Claude API facts in the context pack; should be marked unverified.
3. **D1 rejected column**: attributes "a graph compiled from the plan / an LLM supervisor" to the other side; Round 1 proposed a fixed kernel with the plan as data. The barrier and global-pause objections hold; the topology-compatibility objection does not apply.
4. **§5 determinism**: "not deterministic … since API 2026-10-21 rejects temperature" implies temperature 0 was deterministic; it never was. The journal is required either way.
5. **Noetrix memory**: 4.2 GB (D5, Q2) and about 3.3 GB (D16, Q3) in the same document; one figure, measured at M0.
6. **§4 critic default**: "Fable 5.1 on `max-quality` for T3" — in the file, Fable is the frontier and judge engine of the `claude-fable` profile; `claude-max` binds Opus 5.5.
7. **§14**: Opus's Noetrix corrections verified: `/search` → `results`, `/api/vault/search` finds files by name, `POST /api/canvas/file` with `base_sha256` is `mutating`, `security.allowed_hosts` is the key. One nuance: `GET /stats` is also the corpus overview by domain and file type (serve_api.py:1724), so it serves scope discovery as well as ETA.
