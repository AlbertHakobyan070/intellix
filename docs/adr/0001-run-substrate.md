# ADR-0001: Run substrate (CONSENSUS D1): the in-house reconciler; DBOS with owner-addressed queues as plan B

| | |
|---|---|
| Status | **Accepted 2026-11-04.** Owner-accepted 2026-11-02; the confirming re-run passed (`results/reconciler.json`: `decide_reconciler` accepted, c1-c9 and c11 pass at time scale 1.0), so it is accepted in full on the owner's behalf under the owner's delegation (DECISIONS L-42, L-47). Items 2 and 9 were amended 2026-11-03 without the owner (see the note after item 10); the owner's sign-off covers the text as amended |
| Date | 2026-11-02 |
| Decides | CONSENSUS D1 (run substrate), after the M0 bake-off returned `decide() = undecided` |
| Amends | D1's selection rule: the reconciler is chosen although its trigger ("neither passes 3 and 6") did not fire |
| Depends on DBOS c7? | **No.** The authoritative DBOS run, `results/dbos.json` (94b18f3; `time_scale` 1.0, c7 with its real 24 h leg), is plan-B evidence only: it fails c6 alone (2 overlapping driver pairs), and `decide()` with `results/langgraph.json` still returns `undecided` |

## Context

D1 settles the substrate with a bake-off on one 7-step plan, judged by `harness.results.decide(dbos, langgraph)`
(`prototypes/bakeoff/harness/results.py`): DBOS if it passes 1-8 and 10; else LangGraph if it passes 1-6 and its LOC
is at most 1.25 x DBOS's; else the reconciler if neither passes both 3 and 6; else `undecided`.

Evidence (fixed code: both runs started 2026-11-02T02:38Z, after `dcaa06c`; `time_scale` 1.0; Postgres and runner image
digests recorded in both files; `results/langgraph.json` committed in 70debb2, `results/dbos_no-c7.preview.json` in 0f0f16f):

| # | Criterion | DBOS 3.4.0, 588 LOC (`results/dbos_no-c7.preview.json`) | LangGraph 1.2.19, 356 LOC (`results/langgraph.json`) |
|---|---|---|---|
| 1 | dependent_starts | pass: s3 started 1.103 s after s1, s2 still running | **fail**: s3 started 840.227 s after s1 (limit 5 s) |
| 2 | branch_independent | pass | **fail**: s5 unfinished, s6 not started while the s4 gate waited |
| 3 | kill_after_call_3 | pass: 0 reissued, 0 double charges | pass: 0 reissued, 0 double charges |
| 4 | replan_no_stale | pass | pass |
| 5 | offline_replay | pass: 5 artifacts identical | pass: 5 artifacts identical |
| 6 | single_driver | **fail**: 4 overlapping driver pairs, 1 effect, 0 duplicates | pass: 0 overlaps, 1 effect |
| 7 | gate survives kill -9 + real 24 h timeout | not in this file (pass in `results/dbos.json`, 94b18f3) | n/a |
| 8-11 | DBOS-only | pass | n/a |

`decide()` = **undecided**: DBOS fails 6; LangGraph fails 1 and 2; the reconciler branch does not fire because
LangGraph passes 3 and 6. A DBOS c7 pass cannot change this, since c6 already fails.

Causes, read from the code:
- **LangGraph c1/c2** come from the Pregel superstep barrier: a step's successors wait for every node of the same
  superstep, so a dependent waits for a slow sibling and a waiting gate holds its sibling branch. The parts the
  prototype wrote itself (the per-run `pg_try_advisory_lock(hashtextextended(run_id,0))` plus `driver_epoch` bump in
  `proto_langgraph/worker.py`, the `FOR SHARE` fence raising `Fenced` in `kernel.py`, the call journal) are the ones
  that passed 3-6. Removing the barrier means one graph per step scheduled from outside LangGraph, i.e. a
  reconciler that uses LangGraph only as a checkpointer.
- **DBOS c6**: `step_workflow` is enqueued on shared queues (`batch`, `argus`, `gate`) that every executor
  dequeues, so one run's step workflows ran on both executors at once. No duplicate effect occurred (the
  `calls_done`/effects advisory locks held), but M0 review findings 7 and 8 define "drive" to include step
  workflows, so this is a real violation of "two workers never drive one run". Re-reading c6 so that only
  `reconcile` counts as driving would make DBOS pass; this ADR rejects that reading because it weakens the guarantee.

DBOS 3.4.0 routing facts (wheel `dbos-3.4.0-py3-none-any.whl` from PyPI, sha256 `78f6015d…1912`, source read; see
"Verified" below):
- Partitioned queues (`register_queue(..., partition_concurrency, partition_worker_concurrency, partition_limiter)`
  with `SetEnqueueOptions(queue_partition_key=...)`) cap concurrency per key across executors; they do not pin a key
  to an executor. `partition_concurrency=1` per run would pass c6 only by serialising s1 and s2, breaking c1 and D3.
- The only routing primitive is `DBOS.listen_queues(names)`, callable once and only before `launch()`.
- Recovery re-enqueues a workflow on its original queue, falling back to `INTERNAL_QUEUE_NAME` only when it had none
  (`_recovery.py`, `reenqueue_for_recovery` in `_sys_db.py`); every executor always dequeues the internal queue
  (`_queue.py`). Dequeue and recovery filter on `application_version`.
- `DBOS.resume_workflow(workflow_id, queue_name=...)` is public; the prototype's cross-executor recovery uses the
  private `DBOS._recover_pending_workflows` (`proto_dbos/worker.py:349`).

So fixing DBOS needs per-executor queues, a run-ownership lease of our own, a takeover path for a dead executor's
queued work, and a version-drain policy, on top of 588 LOC and a second system database. The DBOS prototype already
owns its journal (`calls_done`), effect dedupe, steps and gates tables; DBOS contributes durable workflow recovery,
`recv`/`send` and queues, and the queues are what broke c6.

## Decision

**The platform builds on the in-house reconciler** (`src/ds_agents/engine/substrate_reconciler.py`, M2/M3), made
from the parts of the LangGraph prototype that passed 3-6, with LangGraph removed. The `RunSubstrate` protocol in
the TRD is unchanged. One Postgres (`dsa_core`); no second system database; no new dependency (psycopg, asyncio).
LangGraph is rejected. DBOS with owner-addressed queues is **plan B**, described below and not built unless the
confirming re-run fails.

1. **Run lease.** A worker loop selects `running` runs. For each it tries
   `pg_try_advisory_lock(hashtextextended(run_id, 0))` on a dedicated lease connection (session lock: the server
   releases it when the session dies), then `UPDATE core.runs SET driver_epoch = driver_epoch + 1 RETURNING
   driver_epoch`. No heartbeat table, no clock-based expiry. The lease connection sets libpq TCP keepalives and a
   `statement_timeout`; a liveness probe on it every 5 s. On a probe failure the driver cancels every in-flight task
   of the runs it held, retries the probe twice, then exits the process (`os._exit(70)`; the container restarts).
   Session advisory locks require a direct or session-pooled connection: never a transaction-pooling pgbouncer
   (D19 Stage 3 constraint).
2. **Fence.** Every journal, ledger, artifact-registry, gate, step-status and outbox transaction begins with
   `SELECT driver_epoch FROM core.runs WHERE id = $run FOR NO KEY UPDATE` and raises the typed `Fenced` error (plus a
   `run.fenced` event) if the epoch is not ours. Fenced transactions are short (see 4), so a claimant's epoch
   `UPDATE` is never blocked behind a provider call. A transaction that fences two runs (a fork) takes them in
   ascending id order (M1 §5.6).
3. **Driver.** One asyncio loop per leased run: `state = rows; actions = schedule(plan, state)` (the pure function
   D1 already requires); each ready step becomes an asyncio task; any step completion, gate decision, replan or
   cancel wakes the loop. There is no superstep, so a dependent starts as soon as its inputs exist (c1) and a gate is
   a task waiting on a row, blocking only its branch (c2).
4. **`durable_call` in three phases** (fixes the judges' "transaction held across the provider call" flaw):
   (a) fenced transaction: look up `core.journal` by `call_key` + input digest; if `ok`, return the recorded
   response (never re-issued, never re-charged); else insert/refresh the row as `issued` with our epoch;
   (b) make the provider/tool call **outside** any transaction, via `ds_agents.llm.complete` or the tool runtime;
   (c) fenced transaction: write the response (CAS body), set `ok`, and write the ledger charge, in one commit.
   Only an `ok` row is a completed call. A crash between (b) and (c), or a zombie fenced at (c), leaves an `issued`
   row: the next driver re-issues it (allowed: the call never completed) and emits the named degradation
   `call.reissued_uncommitted` with the prior epoch, so a possible provider-side double charge is visible in the
   budget, never silent. The ledger is charged once.
5. **Gates.** A row with `deadline_at = now()` (database clock) `+ timeout`, written when the gate opens. The driver
   waits on `NOTIFY gates` or until the earliest `deadline_at`; after a crash it recomputes from the row, so a 24 h
   timeout is durable without a timer service. On timeout the plan default applies (L4 defaults to reject),
   recorded as a decision event.
6. **Outbox (L3+).** The `pending -> in_flight` claim and the dedupe key commit in one fenced transaction; an
   interrupted `in_flight` becomes `unknown` and is never auto-retried (TRD rule unchanged). At most once.
7. **Recovery.** A surviving or restarted worker takes the lease and re-drives from rows; completed calls come back
   from the journal; `issued` rows are re-issued with the event in 4.
8. **Cancel.** The attempt's status is checked at every call boundary and before every fenced write.
9. **Resource classes are global, not per worker.** A slot is `pg_try_advisory_lock(class_key, slot_no)` for
   `slot_no < capacity` (`interactive` 1, `batch` 3, `gpu` 1, `argus` 1), taken on the lease session that holds the
   lock of the attempt's own run, and released by the server if that session ends. An attempt holds a slot only while
   it is `running`. A gate-kind step's attempt is inserted `waiting_gate` and never takes one. A non-gate attempt
   releases its slot once its `waiting_gate` status commits; after the decision, once `running` commits, it takes one
   again as a new start does. Every acquisition (a new start, a return from a gate wait, a re-drive after a takeover)
   also keeps the run within its own `Capacity` (`per_class` and `max_parallel_steps`, D3), counted by the run's
   single driver. A step waiting for a slot emits a named `step.queued` event. A worker releases a run's lock only
   after that run's step tasks have ended, because ending that session also drops the run's slots.
10. **Drive identity.** Drive spans log `worker@host:pid:epoch`, so two processes can never share an identity in the
    c6 detector.

**Amended 2026-11-07, without the owner (DECISIONS L-64; M3b-D21; owner review open).**
- Item 2: "gate" means the driver's gate writes (open, expire, cancel). The pump's write of an owner's decision takes the
  same run-row lock with no epoch compare, because the pump holds no epoch; M2a's `cancel` already works this way.

**Amended 2026-11-03, without the owner (DECISIONS L-31; owner review open).**
- Item 2: `FOR SHARE` became `FOR NO KEY UPDATE`, which M1 built (M1-D12; M1 §5.6, which assigns this edit to the
  lead). Under `FOR SHARE`, two fenced transactions of one run that both appended an event deadlocked. Under
  `FOR NO KEY UPDATE`, the second waited for the first and both committed, and an insert that references `core.runs`
  was not blocked (measured at M1's freeze).
- Item 9: the slot was held for the step's lifetime. So an owner gate opened inside a step on one branch held a slot
  that another branch needed, against "a gate blocks only its branch" (criterion 2), and capacity was exceeded when the
  attempt resumed (M3a-D31, M3a §6.5).
- Its evidence is M3-7's tests, not the confirming run. The run's gates are gate-kind steps, which hold no slot, and
  M3's 24 h leg reruns c7 on the same 7-step plan. M3-7 must show four things: an in-step gate on one branch, while
  another branch's steps hold every `batch` slot, does not delay that branch; the returning attempt queues, then
  continues; a lease kill or a takeover during the wait re-drives it with no leaked slot; after a takeover with four
  running rows, at most three execute.
- Two classes are kept safe outside the substrate, which is frozen from M3's 24 h leg until 11-13. An ARGUS step whose
  ARGUS run waits at ARGUS's own plan gate waits without leaving `running`, so it keeps its `argus` slot (M6's
  contract). `gpu` is re-decided when M9-3 makes its profile runnable, because a gpu kernel keeps its device while its
  attempt waits.
- The confirming run stays valid: this edit touches no file it imports. The confirming-run paragraph and the Verified
  section still describe the prototype's `FOR SHARE`.
- Items 2 and 9 as amended are plan A's. If the confirming run fails, the adr-panel re-decides item 9 for plan B, where
  a DBOS queue holds a step workflow's slot for its whole life.

`substrate_ref` becomes the plain key `"<run>:<rev>:<step>:<attempt>"`. `core.leases` (the TRD's old fallback
design) is dropped in favour of `core.runs.driver_epoch` plus the advisory lock.

**Plan B (only if the confirming re-run fails): DBOS 3.4.x with per-run executor ownership.** Per-executor queues
`<class>:<executor>` and `gate:<executor>` via `listen_queues` (before launch); `core.runs.owner_executor` and
`owner_epoch` claimed in one transaction; every enqueue targets the owner's queues; the same epoch fence on every
app write; a lint test failing the build on any `DBOS.start_workflow` or `resume_workflow` without `queue_name`;
takeover of a dead executor's work with `DBOS.resume_workflow(wid, queue_name=<class>:<me>)` after acquiring its
liveness lock and a DB-clock grace; fixed executor ids, no conductor key; explicit `version_drain_required`
degradation on an `application_version` mismatch. A fence abort inside a `@DBOS.step` must hard-exit the process
before DBOS checkpoints the exception. Plan B's authoritative DBOS c7 result is in `results/dbos.json` (94b18f3):
pass, with the real 24 h leg.

**Confirming re-run** (`results/reconciler.json`). Amended 2026-11-03, without the owner, to the prototype as built:
proto-reconciler decisions 5 (kernel lineage), 13 (two lease-kill legs) and 3 (the claimant ends the superseded
epoch's drive span), in `docs/notes/M0-spikes/0001-reconciler.md` and indexed in `docs/notes/DECISIONS.md`; owner
review open. The owner accepted (32a746c) "`kernel.py`: `proto_langgraph` minus `kernel.build` and
`AsyncPostgresSaver`, plus 1-10 above" and one lease-kill scenario, "pass = its next write is `Fenced`". Add
`prototypes/bakeoff/proto_reconciler/` (`adapter.py`, `worker.py`, `kernel.py`, `store.py`, `criteria.py`).
`kernel.py` and `store.py` are written against 1-10 above, not edited from `proto_langgraph`, which has no three-phase
`issued`/`ok` journal, gate rows, outbox, slots or probed lease connection. From it they keep the per-run advisory
lock with the `driver_epoch` bump, the `FOR SHARE` fence raising `Fenced`, `affected()` and the adapter layout. Extend
`Adapter.name`/`BakeoffResult.proto` with `"reconciler"` and add `decide_reconciler(result)`: accepted only if it
passes **1-9 and 11** (c7, c8 and c9 and c11 ported from `proto_dbos/criteria.py` to a substrate-neutral form: gate
survives kill -9 plus a real 24 h timeout; dynamic DAG replays identically after kill -9; fork reuses by hash;
recovery by another worker with 0 double charges). c10 (DBOS system DB coexistence) is n/a. c6 is the shared c6, run
unchanged, plus an adversarial lease-kill scenario in two legs (an `extra_criteria()` override of id 6, so the result
keeps ids 1-11): `pg_terminate_backend` on the leasing worker's lease connection during a call long enough to outlast
the takeover and the 5 s probe. In the `fence` leg the probe is set slower than that call (`RECONCILER_PROBE_S`), so
the old driver's next write must be `Fenced`; in the `probe` leg the 5 s probe must see the loss first, so the old
driver writes nothing. One leg alone would leave the fence untested: with a 5 s probe the old worker usually exits
before it writes. Each leg passes only if the old worker exits 70 and records no call, charge, artifact or effect
after the cut (database clock), and the other worker takes the run over, re-issues only the `issued` call with the
event and the run succeeds: 0 double ledger charges, exactly 1 effect, 0 overlapping `worker@host:pid:epoch` drive
intervals. The claimant ends the superseded epoch's drive span right after its claim, so 0 overlaps there follows from
the claim itself; the independent checks are the absence of records after the cut and the `run.fenced` and
`call.reissued_uncommitted` events. Run on the PC at `time_scale` 1.0 with image digests, c6 with two workers, c7 with
a real kill -9 and 24 h timeout (about 1.6 h plus 24 h). Commit `prototypes/bakeoff/results/reconciler.json` and its
logs. ADR-0001 becomes Accepted only when that file passes **and** the owner signs off.

## Consequences

- Every CONSENSUS guarantee is kept, and each maps to a re-run criterion: steps start as soon as inputs exist (c1);
  a gate blocks only its branch (c2); completed calls are never re-issued or re-charged (c3, c11, journal `ok` rows);
  L3+ writes at most once through the fenced outbox (c6 effects, c7); two workers never drive one run (session
  advisory lock + epoch fence, c6 including the lease-kill scenario); durable gates (c7); determinism, replay and
  fork unchanged (c5, c8, c9); every failure mode is a typed error plus a named event.
- D1's selection rule is amended: the reconciler is chosen on the evidence although its trigger did not fire. The
  CONSENSUS D1 row was annotated "superseded in part by ADR-0001" once the owner accepted (2026-11-02, 32a746c).
- We own durable timers, recovery and the driver loop. c7, c11 and the lease-kill scenario run on every change to
  `substrate_reconciler.py` (hermetic fake-clock versions in CI; the real 24 h leg before each milestone sign-off).
- One process drives a run, so a run's steps do not spread across hosts. Fits D3 (2-3 runs, at most 3 parallel
  steps); heavy compute runs in kernels behind `sandboxd`.
- `dsa_dbos_sys`, its migrations, DBOS version churn (c10) and the `dbos` production dependency go away; `dbos` stays
  pinned for the bake-off only.
- M2 waits on the confirming re-run (one to two sessions plus about 26 h of wall time).
- A provider-side double charge is possible only for an `issued` call interrupted by a crash or lease loss; it is
  visible as `call.reissued_uncommitted`, not hidden.

## Alternatives considered

Panel scores (3 judges, mean of totals):

| Option | Score | Why not chosen |
|---|---|---|
| **Reconciler from the LangGraph prototype's lease, fence and journal, DBOS plan B** (chosen) | 37.67 | Chosen. Weaknesses fixed above: three-phase `durable_call` (no transaction across the call), global resource slots, lease-connection keepalives/self-exit, uncommitted-reissue event |
| DBOS 3.4 with per-run executor ownership (owner-addressed queues, epoch fence, liveness-lock takeover) | 37.33 | Fixes c6 on paper, but adds per-executor queues, takeover, self-kill, version drain and a lint-only guard against affinity breaks, and rests on undocumented behaviours (recovery keeps `queue_name`, internal queue always dequeued) plus the private recovery API. Kept as plan B |
| DBOS with a single active orchestrator (cluster-wide epoch-fenced leader lease) | 36.67 | c6 passes by construction (the second worker never launches); with a shared `executor_id` the c6 detector cannot see a deposed leader; the fence does not cover DBOS system tables, so a fenced abort inside a `@DBOS.step` can be checkpointed as the step's output and replayed instead of re-issued |
| LangGraph restructured (one graph per step, or `Send` fan-out without the barrier) | not scored separately | Becomes the reconciler with LangGraph as a checkpointer: more code, no value left |
| Re-read c6 so only `reconcile` counts as driving (DBOS passes) | rejected | Weakens a CONSENSUS guarantee |

## Follow-ups

1. Done 2026-11-03: `prototypes/bakeoff/proto_reconciler/`, the substrate-neutral c7/c8/c9/c11 port, the lease-kill
   c6 scenario, `"reconciler"` in the result schema and `decide_reconciler()`, with hermetic self-tests (`cab4288`,
   `999611a`, `009702c`, merged into `milestone/M0` as `11df276`; DECISIONS L-13). One hermetic self-test is flaky:
   `test_each_seeded_fault_fails_its_criterion[6-no_fence-…]`, whose cause pattern misses when the cut worker is
   fenced at `load`. CI failed on it at `11df276` and passed at `94b18f3`, with the same prototype code. The fix is
   pending on `claude/proto-reconciler-97d920`.
2. Run it on the PC at `time_scale` 1.0 with digests (all criteria; c7 real 24 h); commit
   `results/reconciler.json` and logs. If it fails: re-open with `adr-panel`, plan B, and the authoritative DBOS c7.
   The command is the one in the header of `prototypes/bakeoff/compose.bakeoff.yaml`, run in `bakeoff-runner`:
   `python -m harness.run --proto reconciler --time-scale 1.0`. `DSA_BAKEOFF_DB_URL` must connect as a CREATEDB-only
   role: the runner refuses any other role before it resets anything (review M0 #26). The one-time role setup is in
   the same header; the lead created `dsa_bakeoff_runner` (DECISIONS L-14). `BAKEOFF_PG_IMAGE_DIGEST` and
   `BAKEOFF_RUNNER_IMAGE_DIGEST` must be exported, or `decide_reconciler` refuses the result. Status 2026-11-03: the
   first run, started 04:30:55Z, passed c1-c6 and was killed 6 h into c7's 24 h leg when Docker Desktop restarted at
   12:23Z (DECISIONS L-15; c1-c6 logs in `var/bakeoff-results-killed-2026-11-03T1223Z/logs/reconciler/`, not
   committed; the c8, c9 and c11 logs there are the container pre-flight's, at time scale 0.05). The harness
   cannot resume and `decide_reconciler` reads one complete result, so the run was restarted from the start at
   12:31Z (L-16). Done 2026-11-04: that run ended 14:07Z and passed (c1-c9 and c11; c7's real leg timed out
   after 86400.1 s; c6's fence leg fenced `call_commit`, its probe leg nothing, as L-22 requires). The result and
   logs are committed as `results/reconciler.json` and `results/logs/reconciler/` (DECISIONS L-47).
3. Done 2026-11-02: the owner accepted the reconciler; CONSENSUS D1 annotated. Status becomes Accepted when 2 passes.
4. TRD updated (Overview, Run substrate, Database schema, Pinned versions, Open items) as owner-accepted 2026-11-02, and
   the remaining DBOS-as-plan-A wording synced across the docs the same day; Accepted in full after 2.
5. M2 contract (`docs/contracts/M2.md`): `core.runs.driver_epoch`, `Fenced`, journal `issued|ok` states, events
   `run.fenced`, `call.reissued_uncommitted`, `step.queued`.
6. ~~Delete `proto_langgraph` after acceptance (TRD rule), but only once `proto_reconciler` passes 2.~~ Done 2026-11-05: deleted after the restart (DECISIONS L-48); its result stays in `results/langgraph.json`.

## Verified

- Result files and `decide()`: read `prototypes/bakeoff/results/langgraph.json`,
  `prototypes/bakeoff/results/dbos_no-c7.preview.json`, `prototypes/bakeoff/harness/results.py`;
  `var/bakeoff-results-full/` held only `logs/` (2026-11-02).
- Lease and fence: `proto_langgraph/worker.py:21-25`, `kernel.py:41, 186-190`; private API at
  `proto_dbos/worker.py:349`; `BakeoffResult.proto` was `Literal["dbos", "langgraph"]` (2026-11-02, before `cab4288`).
- DBOS 3.4.0 wheel sha256 from PyPI metadata: `78f6015dbcfffb1a981a371a37a46b1991949b3bf9b5f03d1588f53475081912`.
  Downloaded wheel re-hashed to the same value; source read: `register_queue(..., partition_concurrency, ...)`
  (`_dbos.py:1177`); `listen_queues` raises "listen_queues called after DBOS is launched" (`_dbos.py:4314`);
  `resume_workflow(workflow_id, *, queue_name=None, shard_key=None)` public (`_dbos.py:2641`);
  `_recover_pending_workflows` docstring "Internal." (`_dbos.py:2390`); internal queue always added to the dequeue
  set (`_queue.py:918`); `application_version == app_version` filters in `_sys_db.py`. Not verified: DBOS
  checkpointing of an exception raised by a fenced abort inside `@DBOS.step` (plan B mitigates by hard exit).
- 2026-11-03, at 94b18f3: `decide(dbos, langgraph)` over `results/dbos.json` and `results/langgraph.json` returns
  `undecided`, and DBOS fails only c6. `BakeoffResult.proto` and `Adapter.name` admit `"reconciler"`, and
  `decide_reconciler` is in `harness/results.py`. Lineage: `proto_reconciler/kernel.py` and `store.py` read against
  `proto_langgraph/kernel.py` and `worker.py`; both use `pg_try_advisory_lock(hashtextextended(run_id, 0))`, a
  `driver_epoch` bump per claim, the `FOR SHARE` fence raising `Fenced` and the same fixpoint `affected()`. The c6 legs:
  `proto_reconciler/criteria.py` (`_lease_kill`). The killed run's c1-c6 `pass` results: its logs in
  `var/bakeoff-results-killed-2026-11-03T1223Z/logs/reconciler/`, written 04:46-06:05Z. The c8, c9 and c11 logs there,
  written 04:28-04:29Z, are the container pre-flight's at time scale 0.05: `run.main` writes logs to
  `RESULTS/logs/<proto>` whatever `--out` says (`harness/run.py:144`), and `test_reconciler_criteria_live.py` runs
  1-6, 8, 9 and 11 at 0.05.
- Noetrix was not searched; nothing here rests on it.
