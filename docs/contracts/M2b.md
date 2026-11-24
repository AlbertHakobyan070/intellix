# M2b frozen contracts: the run substrate, the T0 path, the orchestrator process and compose

Frozen before implementation, on `milestone/M0` at 3e50492, by the architect under the owner's delegation to the lead.
Nothing in this file has been reviewed by the owner. The decisions taken here are in §0; the questions this file
could not settle are in §14, for the lead.

M2b is the run-substrate half of M2 (`docs/blueprints/SCHEDULE.md`, amendment A1). It covers work packages **M2-4,
M2-5 and M2-7** of `docs/IMPLEMENTATION_PLAN.md` §M2, plus **M2-8**, a new package for the orchestrator process that this
contract adds (M2b-D4). M2's exit criteria are checked when M2b closes. Under SCHEDULE A5 (agreed by the owner, L-49), M2
signs off on c3, c6, c11 and the lease-kill scenario, with no 24 h leg.

Sources, in order:
- CONSENSUS D1 as amended by ADR-0001, plus D3, D8, D9, D12, D17;
- ADR-0001 (Accepted), items 1-10 and Follow-up 5;
- ADR-0008 §1.2 (accepted by the owner, e04222e);
- `docs/contracts/M1.md` §5.6, §8 and §9;
- `docs/contracts/M2a.md` §4, §5, §8.5 and §15;
- `docs/contracts/M3a.md` §3, §6 and §12. Its contract of record is the tip of `claude/m3a-wave1` (25c7917), under
  L-40; it is not on `milestone/M0`;
- TRD Run substrate (the "As built in the M0 prototype" note included), Events, Budgets and Services;
- DECISIONS L-22, L-26, L-30, L-31, L-41, L-46 to L-56, and proto-reconciler decisions 3, 11, 12, 15 and 27;
- `prototypes/bakeoff/proto_reconciler/kernel.py`, `store.py` and `worker.py`, which passed the confirming run (L-47).

**How to read this file.** Sections marked **Frozen** are binding: implementers match the names, fields, types,
defaults, SQL, texts and behaviour exactly. A needed change goes back to the architect, and one that touches a
CONSENSUS decision needs an ADR. Later pieces may *add* to what is here (a field with a default, a keyword-only
parameter with a default, an enum member, a kind) but never change it without an ADR. The Scope phase of
`build-milestone` transcribes §12 and rewrites nothing.

## 0. Decisions in this contract, at a glance

| # | Decision | Section |
|---|---|---|
| M2b-D1 | M2b is W0, M2-4, M2-5, M2-8 and M2-7. **Build gate:** M3a's `plan/selection.py`, `engine/state.py` and `engine/actions.py`, merged into `milestone/M0` before W0 | §1, §12 |
| M2b-D2 | **(Q1) `cancel_step` is done by the driver that holds the run, in a fenced transaction. It is never an unfenced UPDATE.** In the process that holds the run's lease, `cancel_step` writes the cancellation itself. In any other process it writes nothing. If the rows already record the request (the run is `draining` and its latest `run.draining` has mode `now`), it only wakes this process's worker loop. Otherwise it raises `Fenced`. Every driver, on every tick, cancels the live attempts of a draining-now run that it holds | §6.4 |
| M2b-D3 | **(Q2) `reconcile(run_id)` only wakes. It sends no NOTIFY and adds no channel.** In-process, it kicks the worker loop for that run. Across processes, the wake is the `run_events` NOTIFY of the event that the command's own transaction appended, and a claim scan every 1 s covers a lost NOTIFY. It never claims a run and never drives one in the caller's task | §6.5 |
| M2b-D4 | **(Q3) Placement.** The worker loop, the driver, the slots and the lease probe all live in `substrate_reconciler.py` (M2-4). That keeps one file as the unit that SCHEDULE rule 6 freezes for the 24 h leg. The program seam is `engine/program.py` (W0). `dsa serve orchestrator` is `engine/orchestrator.py` plus `cli_serve.py`, in the new package M2-8 | §6, §7, §9, §12 |
| M2b-D5 | **(Q4a) Slot keys.** A slot is `pg_try_advisory_lock(hashtext('dsa:slot:' \|\| class), slot_no)`, with `slot_no` in `0 .. SLOT_CAPACITY[class]-1` (1, 3, 1, 1). It is taken on the lease session of the attempt's own run. Each session keeps the set of slots it holds, because advisory locks are re-entrant within a session | §6.3 |
| M2b-D6 | **(Q4b) Exit 70.** Any failed statement on any held run's lease session (probe, unlock, slot or claim), and any `psycopg.OperationalError` in a drive, is a lease loss. The worker then cancels and awaits every step task of every held run, and retries the failing session's probe twice, 1 s apart. If a retry succeeds, it re-claims each held run under a new epoch. If both fail, it calls `os._exit(70)`. A failed listener also exits 70. `os._exit` is used because it is the only stop that also ends a provider call that runs in a worker thread (`acomplete` uses `asyncio.to_thread`), and that skips every `finally` block | §6.2 |
| M2b-D7 | Each lease session sets `statement_timeout = 5s` and server-side TCP keepalives of 10, 5 and 3 (proto-reconciler decision 27). Its `application_name` is `dsa-lease:<worker>`, cut to 63 characters | §6.2 |
| M2b-D8 | Claimable runs are `created`, `planning`, `running` and `draining`, plus `paused`, `paused_quota` and `awaiting_gate` when the run has a live attempt, and any run with an orchestrator outbox row `in_flight` past its lease, whatever its status: its driver sweeps the row to `unknown` (in `_tick`, or under D16 when the drive fails) and releases, so one claim and one event (M3b-D36). A driver releases its run when the run is terminal, or not claimable with no step task left | §6.6 |
| M2b-D9 | New kinds: `step.slot_acquired` (ADR-0008 §1.2) and `run.claimed`, which makes drive spans visible in the database. `RunFenced.at` gains the members `load`, `slot`, `step_status` and `run_status`. M2b gives the data models of the kinds it first emits | §4 |
| M2b-D10 | The worker runs `LISTEN` before its first claim and re-reads the rows after each claim (the TRD note). A driver that learns it was deposed starts nothing more. Its step tasks are **not** cancelled: each runs to its own next fenced write and is fenced there, so the write fence is exercised. Its lease session is dead, so the worker's release fails and D6 applies | §6.6, §6.7 |
| M2b-D11 | The seam to `schedule()`: a `RunProgram` returns M3a's `Action` values. M2b applies `StartStep`, `CompleteRun` and `FailRun`; any other kind raises `NotImplementedError("M3-7: <kind>")`. M3-7 swaps the program for `schedule()` over `RunState` | §7 |
| M2b-D12 | A `created` run with no approved revision is bootstrapped by the driver: the program returns the one-step intake revision, which is inserted as approved by `auto:intake`, and the run goes `created → running`. A resumed `created` run that already has an approved revision goes straight to `running` (M2a §15) | §6.7, §8.1 |
| M2b-D13 | In M2b a request that classifies above T0 (and is not forced to T0) ends `failed`, with reason `tier_unavailable:<tier>` and a problem card that says `/ask` answers it directly. It is never answered silently as T0 (§14 item 3) | §8.3 |
| M2b-D14 | Everything an attempt writes besides its calls goes into the attempt's fenced finish transaction: its outputs, `run.classified`, the tier update and the result card. So a re-drive can never add a second card or a second `run.classified` | §6.7, §8.3 |
| M2b-D15 | A quota pause (L-41) on the single-branch T0 path: the run goes `paused_quota` and gets a problem card, while the attempt stays `running` and keeps its slot. The call is retried every 120 s and the run resumes when the call succeeds or on `/continue`. A drain ends the attempt `cancelled` with failure `drained` | §8.3 |
| M2b-D16 | An unexpected exception in a drive fails the run with reason `internal_error:<Type>` and a scrubbed message (logged at critical), rather than crash-looping the process | §6.7 |
| M2b-D17 | SIGTERM stops claiming. From then on, `durable_call` phase (a) raises `WorkerStopping` before it writes anything. Calls already in flight finish and commit. The leases are released after at most 100 s, inside compose's 120 s grace, and the process exits 0. An attempt cut this way stays `running` and is re-driven without `call.reissued_uncommitted` | §6.8 |
| M2b-D18 | A second orchestrator's pump waits on standby. `PumpLockUnavailable` is retried every `poll_s`, and its worker loop keeps running | §9 |
| M2b-D19 | Service logins come from `dsa secrets logins`, which sends client-side SCRAM verifiers (`PGconn.encrypt_password`). Services get libpq `PG*` variables, never a URL. There is no migration for logins | §10.2 |
| M2b-D20 | The compose healthcheck is `dsa healthcheck <service>`: the freshest heartbeat of this container's own instance is at most `STALE_AFTER_S` old | §10.3 |
| M2b-D21 | The vocabularies M3a leaves to M2b. `route_hints` are D9's nine question kinds. `risk_flags` are `srm`, `leakage`, `pii`, `external_write` and `destructive` | §8.4 |
| M2b-D22 | `cancel_step` reasons map to M3a failures: `owner`, `system` and `run_failed` → `cancelled`; `superseded`, `drained` and `rejected` → themselves. Any other reason raises `ValueError` before any I/O. Contract case 9's reason becomes `owner` | §6.4 |
| M2b-D23 | T0 reserves fixed estimates, `llm_usd` 0.01 for classify and 0.02 for the answer, both under T0's 0.03 cap. Each is a `ponytail:` constant that M3-4's estimator replaces | §8.3 |
| M2b-D24 | **Amendment (lead, during M2-5).** The intake step id is `intake.t0` wherever §8 names the step: `INTAKE_STEP`, the `CallSpec` `step_id`, the `FailRun` reason `abort:intake.t0:<failure>` and the aliases `art://<project>/<run>/intake.t0/<name>`. The agent stays `intake`. Reason: M1's frozen `STEP_ID` and `ALIAS` patterns need a dot, so `intake` does not validate | §8.1, §8.2, §8.3 |
| M2b-D25 | **Amendment (lead, at the M2-4 review; B-13).** §11's probe leg passes when A attempts no fenced write: its only `run.fenced`, if any, has `at = "load"`. The fence leg's "next write is Fenced at commit" takes the same `load` exemption. Reason: B's `run.claimed` NOTIFY can wake A's driver before the 5 s probe, and §6.7 step 2 (D10) then has it append `run.fenced` at `load`, which is a re-read, not a write | §11 |
| M2b-D26 | **Amendment (lead, at the M2-4 review; B-4 and review finding 1).** In `paused`, `paused_quota`, `awaiting_gate`, and in `draining` with mode `drain`, the driver re-attaches a live attempt through the program's `StartStep(resume=True)` actions only, and starts nothing new. It releases the run only by D8's rule (not claimable, no step task left), so a run with a live attempt but no task is held, not released into a re-claim loop. Reason: with "apply nothing", a restarted orchestrator left a drained run `draining` forever, and a paused run was released and re-claimed every scan | §6.7 |
| M2b-D27 | **Amendment (lead, at the M2b merge review; B-17).** D16's fail path ends the run's live attempts in the same fenced transaction that fails the run: the attempt whose task raised ends `failed`, every other live attempt `cancelled` with reason `run_failed` (failure `cancelled`, message `cancelled: run_failed`); each appends its `step.<end>` (`StepEnded`) and `PgLedger.release_calls` releases its reservations, as `cancel_step` does. The raising attempt's error is `AttemptError(failure="error", message=cut_chars(f"internal_error:<Type>: <scrubbed message>", 500))`: the lead's ruling named `failure="internal_error"`, which M3a's frozen `Failure` does not have, so `error` (§6.7's value for any other exception) carries it and the message names it. Reason: a D16-failed run kept a `running` attempt and its held reservations | §6.7 |
| M2b-D28 | **Amendment (lead, at live check L1; L-62).** The providers' default URLs are `127.0.0.1`, which is the container itself. The orchestrator's non-secret `environment` also sets `FREELLMAPI_BASE_URL` and `NOETRIX_BASE_URL` to `host.docker.internal` (the registry already reads both through `base_url_env`). | §10.1 |

## 1. What M2b consumes (Frozen)

| From | Used for |
|---|---|
| M1 `engine/substrate.py`: `CallSpec`, `CallHooks`, `RunSubstrate`, `Fenced`, `LeaseUnavailable`, `RunNotStartable`, `StepCancelled`, `StepAlreadyLive`, `SubstrateError`, `STARTABLE`, `_failure` | the driver, the step runner. M2-4 does not take `substrate.py` or `substrate_fake.py` (L-38) |
| M1 `engine/substrate_reconciler.py` (handed over under SCHEDULE rule 6: M1-7 → M2-4 → M3-7) | completed in §6 |
| M1 `db.pool.connect`, `make_pool`, `conninfo_from_env`, `describe` | every connection |
| M1 `events.append.append_event`, `events.calls.CallCollector`, `LedgerEventHooks`; `budget.pg_ledger.PgLedger` (`release_calls`) | events, T0 call hooks, releasing an attempt's reservations at its end (M1-D29) |
| M1 `artifacts.registry.register`, `artifacts.cas.LocalCas`, `BlobStore` | T0 outputs, the engines snapshot, bodies |
| M1 `plan.ir` (`PlanRevision`, `Step`, `Pins`, `Budget`, `ArtifactContract`, `ResourceClass`), `plan.canonical` (`plan_digest`, `step_key`, `substrate_ref`, `digest`) | the intake revision and keys |
| M2a `engine/lifecycle.py` (`set_status`, `settle_drain`, `live_attempts`, `LIVE_ATTEMPT`, `TERMINAL`), `engine/commands.py` (`CommandPump`, `PumpContext`, `PumpLockUnavailable`, `PumpLockLost`), `outbox.enqueue_tg`, `gateway/cards.py` (`problem_card`, `result_t0_card`, `RunView`), `health/heartbeats.py` (`Heartbeater`, `INTERVAL_S`), `health/probes.py`, `payloads.py` (`RunStatusData`, `HeartbeatDetail`, `STALE_AFTER_S`), `logs.setup_logging` | the orchestrator process, cards, run-status events |
| M3a `plan/selection.py` (`Classification`, `CookbookCandidate`), `engine/actions.py` (`Action`, `StartStep`, `CompleteRun`, `FailRun`), `engine/state.py` (`Failure`, `OutputRef`) | M2-5's output, the program seam, attempt errors |
| `engines.registry` (`load_config`, `current_config`, `resolve_snapshot`), `llm.acomplete`, `llm.QuotaExhausted`, `llm.EngineDegraded`, `llm.EngineError` | the T0 path |

**Build gate (M2b-D1).** M3a's three modules above must be on `milestone/M0` before W0 starts; the lead merges them.
Until then only this contract exists. No M2b file imports `ds_agents.engine.schedule`.

## 2. Packaging (Frozen)

No new dependency. Verified against the installed psycopg 3.3.6 (from `uv.lock`):
- `AsyncConnection.notifies(*, timeout, stop_after)` (`connection_async.py:404`);
- `PGconn.encrypt_password(passwd, user, algorithm)` (`pq/abc.py:219`).

## 3. Database (Frozen)

M2b's range is 0015-0019 (SCHEDULE A3), and the highest file on `milestone/M0` is `0012_chat_project.sql`. W0 commits
exactly one migration, verbatim:

```sql
-- 0015_kinds_m2b.sql (M2b): the event kinds M2b adds (docs/contracts/M2b.md §4). Must equal
-- src/ds_agents/events/kinds.d/M2b.json (M1's kinds test compares them).
INSERT INTO core.event_kinds (kind, since) VALUES ('run.claimed', 'M2b'), ('step.slot_acquired', 'M2b');
```

There is no DDL change. The tables, the fence (M1 §5.6), the journal states `issued | ok | error | retryable`,
`core.runs.driver_epoch` and the grants are M1's and M2a's, unchanged (M1-D11 closed that part of ADR-0001 Follow-up 5).
Logins are set by a command, not by a migration (§10.2).

## 4. Events (Frozen)

`src/ds_agents/events/kinds.d/M2b.json` = `{"piece": "M2b", "migration": "0015_kinds_m2b.sql", "kinds": ["run.claimed",
"step.slot_acquired"]}`.

W0 adds these models to `src/ds_agents/events/models.py` and `EVENT_MODELS`, as that module's docstring says ("the
milestone that first emits them adds them here"). It also adds a valid example of each to `VALID` in
`tests/events/test_models.py` and regenerates the schemas with `DSA_WRITE_SCHEMAS=1`. Every model is `Frozen`.

```python
class StepQueued(Frozen):            # step.queued (ADR-0008 §1.2); the prototype's {step, class} is gone
    revision: PosInt
    attempt: PosInt
    resource: ResourceClass
    reason: Literal["max_parallel_steps", "per_class", "global_slot"]   # M2-4 appends only global_slot

class StepSlotAcquired(Frozen):      # step.slot_acquired
    revision: PosInt
    attempt: PosInt
    resource: ResourceClass

class RunClaimed(Frozen):            # run.claimed (M2b-D9)
    epoch: PosInt
    worker: Annotated[str, Field(min_length=1)]     # worker@<host>:<pid>; the drive identity is f"{worker}:{epoch}"
    previous_epoch: NonNegInt                       # epoch - 1: the drive span this claim ends (proto decision 3)

class AttemptError(Frozen):          # core.step_attempts.error and the error of StepEnded (M3a §6.5)
    failure: Failure                 # M3a engine/state.py
    message: Annotated[str, Field(max_length=500)]  # scrubbed (M1 §9.6)

class StepEnded(Frozen):             # step.completed, step.failed, step.cancelled
    revision: PosInt
    attempt: PosInt
    resource: ResourceClass
    duration_ms: NonNegInt | None    # finished_at - started_at, database clock
    outputs: tuple[OutputEntry, ...] = ()   # step.completed only
    error: AttemptError | None = None       # step.failed and step.cancelled only

class OutputEntry(Frozen):           # also the shape of core.step_attempts.outputs (M1 DDL comment)
    name: NameStr
    alias: AliasStr
    sha256: Sha256Str

class RunPlanned(Frozen):            # run.planned
    revision: PosInt
    digest: Sha256Str
    diff_summary: str = ""
    reason: str

class ServiceDegraded(Frozen):       # service.degraded (a run event)
    service: NameStr                 # "noetrix" in M2b
    reason: Annotated[str, Field(max_length=300)]
```

`run.classified` is mapped to M3a's `Classification`. Schema files are `contracts/schemas/event_<kind>.v1.json`, with
dots written as underscores, one per kind: `step_queued`, `step_slot_acquired`, `run_claimed`, `step_completed`,
`step_failed`, `step_cancelled` (the three `StepEnded` files are identical), `run_planned`, `run_classified` and
`service_degraded`. `RunFenced.at` becomes `Literal["start_step", "issue", "commit", "error", "load", "slot",
"step_status", "run_status"]`, an addition, and `event_run_fenced.v1.json` is regenerated.

| Kind | Appended by | Transaction | Actor, level |
|---|---|---|---|
| `run.claimed` | `claim()` | the claim's own, on the lease session (§6.2) | `system`, info |
| `run.fenced` | the fenced side | its own (M1 §9.2) | `system`, warn |
| `step.queued`, `step.slot_acquired` | the slot taker (§6.3) | fenced, `at = "slot"` | `system`, info (as `step.started`) |
| `step.completed`, `step.failed` | the attempt's finish (§6.7) | fenced, `step_status` | `system`, info / warn |
| `step.cancelled` | `cancel_step` (§6.4) | fenced, `step_status` | `system`, info |
| `run.planned`, `run.started`, `run.completed`, `run.failed`, `run.paused_quota`, `run.resumed`, `run.cancelled` (drained) | the driver | fenced, `run_status`; status kinds through `lifecycle.set_status` / `settle_drain` | `service:orchestrator` |
| `run.classified`, `service.degraded` | M2-5's finish hook | the attempt's finish transaction | `agent:intake`, info / warn |

## 5. Errors (Frozen)

New, in `substrate_reconciler.py` (they are the reconciler's; `substrate.py` is not M2-4's):

```python
class LeaseLost(SubstrateError): ...       # run_id | None, why: a statement on a lease session failed (§6.2)
class WorkerStopping(SubstrateError): ...  # the worker is stopping (§6.8); raised before any write
```

Also:
- `cancel_step` with an unmapped reason raises `ValueError` before any I/O. On a process that does not hold the run,
  and where the rows do not back the request, it raises `Fenced(run_id, None, current)`.
- `reconcile` with a malformed run id raises `ValueError`.
- An `Action` kind M2b does not apply raises `NotImplementedError("M3-7: <kind>")`, which the drive turns into D16's
  `internal_error`.
- `engine/orchestrator.py` adds `OrchestratorConfigError(ValueError)`, which names the variable and never its value.

## 6. The reconciler (Frozen; `engine/substrate_reconciler.py`, M2-4)

### 6.1 Constants

```python
SLOT_CAPACITY = {"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}     # ADR-0001 item 9; global, not per run
PROBE_S = 5.0                 # lease probe interval (ADR-0001 item 1); tests and the fence leg inject another
PROBE_RETRY_S = 1.0           # two retries, PROBE_RETRY_S apart
EXIT_LEASE_LOST = 70
CLAIM_POLL_S = 1.0            # claim scan; covers a lost run_events NOTIFY and a dead holder's freed lock
DRIVE_POLL_S = 5.0            # a driver re-reads its rows at least this often (TRD Events: 5 s safety poll)
SLOT_POLL_S = 0.5             # a slot wait retries this often, or at once when this process frees a slot
STOP_GRACE_S = 100.0          # under compose's stop_grace_period 120 s
LEASE_STATEMENT_TIMEOUT = "5s"
CLAIMABLE = frozenset({"created", "planning", "running", "draining"})
CLAIMABLE_WITH_LIVE_ATTEMPT = frozenset({"paused", "paused_quota", "awaiting_gate"})
CANCEL_FAILURE = {"owner": "cancelled", "system": "cancelled", "run_failed": "cancelled",
                  "superseded": "superseded", "drained": "drained", "rejected": "rejected"}
```

`ReconcilerSubstrate.__init__` is unchanged (M1 §9.4). M2-4 adds, without changing what M1 froze:
- `claim(run_id, *, require_claimable: bool = False) -> int | None`. `None` is returned only when `require_claimable`
  is set and the run is not claimable.
- `attach(worker: Worker)`, which raises `ValueError` if a worker is already attached.
- `cancel_step` and `reconcile`.

### 6.2 The lease (ADR-0001 items 1, 10; M2b-D6, D7)

- **Session.** `claim` opens the run's dedicated lease session (`connect(..., autocommit=True,
  application_name=("dsa-lease:" + worker)[:63])`, with M1's libpq keepalives). It then runs `SET statement_timeout =
  '5s'; SET tcp_keepalives_idle = 10; SET tcp_keepalives_interval = 5; SET tcp_keepalives_count = 3`, and then
  `pg_try_advisory_lock(hashtextextended(run_id, 0))` (false raises `LeaseUnavailable`).
- **Claim transaction**, on the lease session:
  1. `BEGIN`;
  2. `SELECT status, driver_epoch, EXISTS(<live attempt>), EXISTS(<orchestrator outbox row in_flight past lease_until>) FROM core.runs WHERE id = $1 FOR NO KEY UPDATE` (the last from M3b-D36);
  3. with `require_claimable`, a run outside §6.6's rule: `ROLLBACK`, unlock, close, return `None`;
  4. `UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = $1 RETURNING driver_epoch`;
  5. `core.append_event(run.claimed, {epoch, worker, previous_epoch: epoch - 1})`;
  6. `COMMIT`.

  A `QueryCanceled` (the 5 s timeout behind a fenced transaction) closes the session, which drops the lock, and the run
  is retried at the next scan, with a warning in the log.
- **Probe.** One task probes every held session with `SELECT 1` every `PROBE_S`.
- **Loss (M2b-D6).** These all raise `LeaseLost` inside the worker: a failed statement on any lease session (probe,
  slot, unlock, claim), and a `psycopg.OperationalError` that escapes a fenced transaction of a drive. Then:
  1. cancel every step task of every held run, and await them;
  2. retry the failing session's probe twice, `PROBE_RETRY_S` apart;
  3. on success, the session and its locks are intact: bump each held run's epoch on its own session (the claim
     transaction without the lock) and re-drive it from rows. This is the prototype's tested behaviour;
  4. on failure, `die(EXIT_LEASE_LOST)`, where `die` defaults to `os._exit`.

  If the listener connection ends, the worker also calls `die(70)`. The fence makes a zombie's database writes
  harmless. The exit is what stops its provider calls in worker threads, and `os._exit` runs no `finally` block that
  could try to write.
- **Identity (item 10).** The drive identity is `f"{worker}:{epoch}"`. A drive span is logged at info when it starts and
  when it ends (`ds_agents.engine`, fields `run_id`, `drive`). `run.claimed` records it in the database.

### 6.3 Slots (ADR-0001 item 9 as amended, ADR-0008 §1.2, L-31; M2b-D5)

```sql
SELECT pg_try_advisory_lock(hashtext('dsa:slot:' || %(class)s), %(slot_no)s)   -- take, on the run's lease session
SELECT pg_advisory_unlock(hashtext('dsa:slot:' || %(class)s), %(slot_no)s)     -- release, on the same session
```

- **Taking a slot.** A step task takes its slot after `start_step` and before its body runs. It tries `slot_no` 0
  upward and skips any `(class, slot_no)` its session already holds. That set is kept per session in memory, because a
  session lock is re-entrant: two attempts of one run would otherwise share a slot number.
- **Got one.** It opens a fenced transaction (`at = "slot"`). If the attempt's latest slot event (§4) is a
  `step.queued`, it appends `step.slot_acquired`. If the fence refuses, it unlocks the slot (a session lock outlives a
  rollback) and raises `Fenced`.
- **None free.** It opens a fenced transaction (`at = "slot"`). If the latest slot event is not a `step.queued`, it
  appends one with `reason = "global_slot"` (once per wait, even across a crash). It then waits `SLOT_POLL_S` or until
  this process frees a slot of the class. Each round of the wait does three things:
  - it reads the attempt's status in its fenced transaction: `cancelled` raises `StepCancelled`;
  - it reads `drain_requested`: under a drain, a **new start** cancels its own attempt with reason `drained` (§6.4)
    and raises `StepCancelled`, while a **re-driven** attempt goes on waiting (L-31);
  - under `paused` it goes on waiting.
- **Release.** A slot is held only while its attempt is `running`. It is released when the task ends, whatever
  ended it. M2b has no `waiting_gate` attempts; their release and re-take on a gate return are M3-7's. A failed unlock
  is `LeaseLost`.
- **Scope.** The run's own `Capacity` (`per_class`, `max_parallel_steps`) and the reasons `per_class` and
  `max_parallel_steps` are M3-7's (L-31). M2-4 enforces only `SLOT_CAPACITY`, globally.
- **Not verified in this session (no network), measured by M2-4's `pg` tests instead:** that the two-`int4` key space
  and the one-`bigint` key space of advisory locks never conflict (PostgreSQL's `pg_locks` shows `objsubid` 2 and 1),
  and that the four `hashtext('dsa:slot:<class>')` values are distinct.

### 6.4 `cancel_step(substrate_ref, reason)` (M2b-D2, D22; M2a §15; M3a §12)

1. Parse `substrate_ref` as `<run>:<rev>:<step>:<attempt>`. A malformed ref, or a reason not in `CANCEL_FAILURE`,
   raises `ValueError` before any I/O.
2. **This instance holds the run** (it has an epoch for it). One fenced transaction (`at = "step_status"`):
   1. `SELECT status, resource, started_at FROM core.step_attempts WHERE … FOR UPDATE`;
   2. if the attempt is `running` or `waiting_gate`: `UPDATE … SET status = 'cancelled', finished_at = now(), error =
      AttemptError(failure=CANCEL_FAILURE[reason], message=f"cancelled: {reason}")`; append `step.cancelled`
      (`StepEnded`); `PgLedger.release_calls(conn, call_keys=<the attempt's journal keys>)`; then
      `lifecycle.settle_drain(conn, run_id, actor="service:orchestrator")`. Any other status writes nothing, so a
      repeat is a no-op.

   After the commit it wakes the run's driver. The task stops at its next boundary: `durable_call` (a) or (c), a slot
   round, or the M2-5 runner's own checks. A call in flight finishes and is recorded and charged (M2a-D12).
3. **This instance does not hold the run.** It writes nothing:
   - reason `owner` or `system`, on a run that is `draining` and whose latest `run.draining` has `data.mode = 'now'`
     (one `SELECT`): this is the pump's case. It kicks this process's worker loop for the run and returns. The holder
     acts on the rows: the pump's own transaction appended `run.draining`, whose `run_events` NOTIFY wakes the holder,
     and each driver tick sweeps (§6.7 step 3). If nothing holds the run, the next claimant's first tick does it;
   - any other case raises `Fenced(run_id, None, current_epoch)`.

Why not an unfenced UPDATE from the pump's process:
- ADR-0001 item 2 fences every step-status transaction, and a second writer of an attempt's status is what "two
  workers never drive one run" forbids;
- the attempt's end must also append `step.cancelled`, release its reservations (M1-D29) and settle a drain in the same
  transaction;
- the task and its slot belong to the holder, which must be woken anyway.

The pump's 5 s sweep (M2a §4.4 step 4) stays as it is. On a non-holder each call is one cheap `SELECT` and a wake, and
on the holder it is idempotent. **Contract case 9** changes its reason from `"owner cancelled"` to `"owner"` (M2-4 owns
the file). `FakeSubstrate` keeps accepting any reason (§14 item 6).

### 6.5 `reconcile(run_id)` (M2b-D3)

- It validates `run_id` against `RUN_ID` (`ValueError`).
- With a worker attached, it calls `worker.kick(run_id)`, which wakes the run's driver if this process holds the run,
  or else schedules an immediate claim attempt. It returns at once. Without a worker it does nothing, logged at debug.
- No database write, no NOTIFY, no claim and no scheduling run in the caller's task.
- Across processes: every command that nudges `reconcile` committed an event (`run.created`, `run.resumed`) whose
  `run_events` NOTIFY reaches every worker. The one exception is `continue` on a run that is already live, which
  appends nothing and is covered by the claim scan within `CLAIM_POLL_S`.
- Contract case 11 drops its strict xfail. On the reconciler it asserts that `reconcile` returns `None` and that an
  attached worker saw the kick.

### 6.6 The worker loop (`class Worker`)

```python
class Worker:
    def __init__(self, substrate: ReconcilerSubstrate, program: RunProgram, *, ledger: PgLedger,
                 claim_poll_s: float = CLAIM_POLL_S, drive_poll_s: float = DRIVE_POLL_S, probe_s: float = PROBE_S,
                 retry_s: float = PROBE_RETRY_S, die: Callable[[int], NoReturn] = os._exit) -> None: ...
    async def run(self) -> None: ...                 # until cancelled or stop(); die(70) per §6.2
    async def stop(self, grace_s: float = STOP_GRACE_S) -> None: ...   # §6.8
    def kick(self, run_id: str, seq: int | None = None) -> None: ...
    @property
    def held(self) -> frozenset[str]: ...
    def counters(self) -> dict[str, int]: ...         # {"runs_held", "attempts_running", "slots_held"}
```

1. **Listen first.** One connection runs `LISTEN run_events`. Only after that command returns does the first claim
   scan run (L-22, the TRD note). A payload `<run_id>:<seq>` calls `kick(run_id, seq)`. A driver ignores a `seq` at or
   below the `last_seq` of the rows it last read, so its own events do not loop it.
2. **Claim scan**, at start, on every kick of a run it does not hold, and every `claim_poll_s`:
   ```sql
   SELECT r.id FROM core.runs r
    WHERE r.status = ANY(%(claimable)s)
       OR (r.status = ANY(%(with_live)s) AND EXISTS (SELECT 1 FROM core.step_attempts a
                                                       WHERE a.run_id = r.id AND a.status IN ('running', 'waiting_gate')))
       OR r.id IN (SELECT o.run_id FROM core.outbox o WHERE o.consumer = 'orchestrator' AND o.status = 'in_flight'
                      AND o.lease_until <= now())   -- M3b-D36
    ORDER BY r.created_at, r.id
   ```
   For each run it does not hold, it calls `claim(run_id, require_claimable=True)`. `LeaseUnavailable` means another
   session drives that run, and the run is skipped. A claimed run gets a driver task at that epoch.
3. **Release (M2b-D8).** When a driver returns (the run is terminal, or not claimable and has no step task left), the
   worker calls `release(run_id)` once all that run's step tasks have ended, because closing the session drops its
   slots (item 9). A failed unlock is `LeaseLost`.
4. **Two workers never drive one run.** The session lock makes the claim exclusive, and the epoch fence makes every
   write of a deposed driver fail. Nothing else is relied on.

### 6.7 The driver (one task per held run and epoch; ADR-0001 item 3)

Each tick runs these steps, then waits:

1. **Reap.** Collect the step tasks that ended. `Fenced` and `LeaseLost` from a task end the drive (D10, §6.2).
2. **Load.** One read transaction builds the `RunSnapshot` (§7). If `driver_epoch` is not ours, it appends `run.fenced`
   `at = "load"`, starts nothing more and **does not cancel its step tasks** (D10). It waits for them, then returns.
3. **Act on the status.**

   | Status | Action |
   |---|---|
   | terminal | return once no task is left |
   | `created` | no approved revision: `await program.bootstrap(snapshot, blobs)` outside any transaction, then one fenced transaction (`run_status`): insert `core.plan_revisions` (revision 1, `parent_revision` NULL, `digest = plan_digest(rev)`, `ir = rev.model_dump(mode="json")`, `reason = rev.reason`, `status = 'approved'`, `approved_by = 'auto:intake'`) `ON CONFLICT (run_id, revision) DO NOTHING`; set `core.runs.engines_snapshot` and `current_revision = 1`; append `run.planned`; `set_status(created → running)` with `run.started` reason `intake`. With an approved revision (a resumed run): `set_status(created → running)`, reason `resumed` (D12) |
   | `draining` | if the latest `run.draining` has mode `now`: `cancel_step(ref, "owner")` for every live attempt, through the holder path (the driver's own sweep). Otherwise (mode `drain`): apply only the program's `StartStep(resume=True)` actions, so a live attempt with no task is re-attached and finishes; a re-driven attempt waits on for its slot (§6.3) (M2b-D26). If no attempt is live: `settle_drain` (fenced, `run_status`) |
   | `planning`, `running` with `drain_requested` false | `actions = program.schedule(snapshot)`, applied in order (below) |
   | `paused`, `paused_quota`, `awaiting_gate` | apply only the program's `StartStep(resume=True)` actions (re-attach a live attempt; nothing new starts). Return only by D8's rule: no task is left and no attempt is live, so the run is not claimable (released, §6.6 step 3) (M2b-D26) |

4. **Wait** for a kick with a newer seq, a task ending, `reconcile`, or `drive_poll_s`.

**Applying actions.**
- `StartStep`: `start_step(run_id, revision, step_id, attempt, resource, step_key)`. A step of kind `gate` raises
  `NotImplementedError("M3-7: gate-kind steps")`. On success, if no task runs that ref, it launches the attempt task.
  `resume=True` also calls `start_step`, which returns the existing ref and appends nothing. `RunNotStartable` drops
  the action until the next wake (M3a-D47). `StepAlreadyLive` is a program bug: D16.
- `CompleteRun(status="completed")`: a fenced transaction (`run_status`) that runs `set_status(running → completed)`,
  conditional on `revision == core.runs.current_revision`.
- `FailRun`: likewise to `failed`, with `RunStatusData(status="failed", reason=…)`. The reason is
  `cut_chars(f"{action.reason}: {message}", 500)`, where `message` is the failing attempt's `error.message`, which the
  journal already scrubbed, never `str(exc)` (M2a §15). When `request.reply_to` is set, the same transaction enqueues
  `problem_card(chat_id, run_view, kind="failed", detail=message or action.reason, console_url=None)` with dedupe key
  `<run_id>:problem:<seq of run.failed>`.
- `CompleteRun(status="cancelled")` and every other kind: `NotImplementedError("M3-7: <kind>")`. Drains are settled by
  step 3.

**The attempt task.** It holds a slot (§6.3), runs `result = await program.run_step(ctx)` (§7), then finishes in one
fenced transaction (`step_status`):
1. lock the attempt row. If it is no longer `running` (it was cancelled meanwhile), write nothing;
2. otherwise set `status`, `finished_at = now()`, `outputs` (OutputEntry dicts) and `error`;
3. append `step.completed` or `step.failed` (`StepEnded`, `duration_ms` from the database clock);
4. `release_calls` for the attempt's journal keys;
5. `await result.finish(conn, seq)` with the seq of that event (M2b-D14);
6. `settle_drain`.

What ended the task decides what is written:
- `StepCancelled` writes nothing more, because `cancel_step` already ended the attempt;
- `Fenced`, `LeaseLost`, `WorkerStopping` and `CancelledError` write nothing: the attempt stays as it is, to be
  re-driven;
- any other exception finishes the attempt `failed` with `AttemptError(failure="budget")` for `BudgetExceeded`, and
  `failure="error"` otherwise, its message from `_failure(exc)`.

**Unexpected errors (M2b-D16).** Any other exception escaping a tick is logged at critical with the run id. The driver
then applies `FailRun(revision, reason=f"internal_error:{type(exc).__name__}")` with the scrubbed message (§5) and
returns. The same fenced transaction first ends the run's live attempts (M2b-D27): the attempt whose task raised the
exception `failed`, with `AttemptError(failure="error", message=cut_chars(f"internal_error:<Type>: <message>", 500))`,
and every other live attempt `cancelled` with reason `run_failed`; each appends its `step.<end>` and releases its
reservations (`release_calls`), as `cancel_step` does. If even that fails, the drive ends, and the next claim retries it.

### 6.8 Stopping (M2b-D17)

`stop(grace_s)` runs four steps:
1. stop the claim scan and the listener's kicks;
2. set a flag that makes `durable_call` phase (a) and each slot round raise `WorkerStopping` before any write;
3. wait up to `grace_s` for every step task to end. Calls in flight finish and commit;
4. cancel what is left, whose rows stay `issued` (the next driver re-issues them with the event), then release every
   lease.

An attempt cut by `WorkerStopping` keeps its `running` row, and a later claim re-drives it as a resume.

### 6.9 What stays for M3-7

- `schedule()` replaces `program.schedule` (§7), with `RunState` built as M3a §6.5 says;
- every other `Action` kind;
- gate-kind attempts (`status="waiting_gate"`), and the slot release and re-take around a gate wait;
- the run's own `Capacity` counts, and the `step.queued` reasons `per_class` and `max_parallel_steps`;
- `wait_gate` and `signal_gate`;
- the L3+ outbox claim (item 6), replan carry-over and the claim rule for `awaiting_gate` before a plan gate.

M3-7 takes `substrate_reconciler.py` and the four test files of §12's M2-4 row under rule 6.

## 7. The program seam (Frozen; `engine/program.py`, transcribed by W0)

Types only, with no logic. M2-4 implements `StepContext`, and M2-5 implements the T0 `RunProgram`.

```python
@dataclass(frozen=True)
class AttemptRow:
    revision: int
    step_id: str
    attempt: int
    status: Literal["ready", "running", "waiting_gate", "succeeded", "degraded", "failed", "skipped", "cancelled"]
    step_key: str
    resource: ResourceClass
    substrate_ref: str
    outputs: tuple[OutputEntry, ...]
    error: AttemptError | None
    started_at: datetime | None
    finished_at: datetime | None

@dataclass(frozen=True)
class RunSnapshot:                       # one read transaction; database clock
    run_id: str
    project_id: str
    tier: str
    title: str
    status: str                          # core.runs.status
    drain_requested: bool
    draining_mode: Literal["drain", "now"] | None   # latest run.draining's mode while draining, else None
    data_policy: Literal["cloud_ok", "redacted", "local_only"]
    engines_profile: str
    engines_snapshot: str | None         # art://<project>/sha256/<hex>
    request: dict[str, Json]             # core.runs.request (RunRequest)
    last_seq: int
    driver_epoch: int
    now: datetime
    revision: PlanRevision | None        # the approved revision, parsed from ir; None before the bootstrap
    attempts: tuple[AttemptRow, ...]     # every attempt, ordered by (revision, step_id, attempt)
    attached: frozenset[str]             # substrate refs this driver runs a task for

@dataclass(frozen=True)
class Bootstrap:
    revision: PlanRevision               # revision 1
    engines_snapshot: str                # art://<project>/sha256/<hex>, already stored in the CAS

@dataclass(frozen=True)
class StepResult:
    status: Literal["succeeded", "failed", "cancelled"]
    outputs: tuple[OutputEntry, ...] = ()            # succeeded only
    error: AttemptError | None = None                # failed and cancelled only
    finish: Callable[[AsyncConnection, int], Awaitable[None]] | None = None
        # runs inside the driver's fenced finish transaction, after step.<end> was appended (its seq is the int)

class StepContext(Protocol):
    run: RunSnapshot                     # as loaded when the task started
    plan: PlanRevision                   # the attempt's own revision
    step: Step
    attempt: int
    substrate_ref: str
    step_key: str
    drive: str                           # worker@host:pid:epoch
    blobs: BlobStore
    ledger: PgLedger
    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json: ...       # the substrate's, plus §6.8's check
    async def pause_quota(self, detail: str) -> None: ...   # fenced: running -> paused_quota + problem card (M2b-D15)
    async def resume_quota(self) -> None: ...               # fenced: paused_quota -> running, run.resumed "quota_returned"
    async def wait_run(self, timeout_s: float) -> str: ...  # the run's status at the next re-read after a change, or at timeout

class RunProgram(Protocol):
    async def bootstrap(self, run: RunSnapshot, blobs: BlobStore) -> Bootstrap: ...
    def schedule(self, run: RunSnapshot) -> tuple[Action, ...]: ...         # pure; Action from engine/actions.py (M3a)
    async def run_step(self, ctx: StepContext) -> StepResult: ...
```

A `StepResult(status="cancelled")` is finished like `cancel_step`, with `step.cancelled` and its error. Only §8.3's
drain case uses it.

## 8. The T0 path (Frozen; `agents/intake.py`, M2-5)

### 8.1 The intake revision (`IntakeProgram.bootstrap`)

- The engines snapshot is `await registry.resolve_snapshot(registry.current_config(), run.engines_profile)`. Its JSON,
  minus `resolved_at` with `exclude_defaults=True`, is stored with `blobs.put_bytes`. `Pins.engines_snapshot` is that
  digest (M3a §4.7's `engines_pin` formula), and the `Bootstrap.engines_snapshot` ref is `art://<project>/sha256/<hex>`.
- `PlanRevision(run_id, project, revision=1, parent_revision=None, reason="intake", tier=run.tier,
  goal=request.text, success_criteria=(), data_policy=run.data_policy, pins=Pins(engines_snapshot=…, cookbooks=(),
  skills=(), tables=(), images=(), seed_root=M3a §4.7's formula over goal, no inputs, no criteria), params={},
  inputs=(), budgets=Budget(usd=0.03, tokens=8000, wall_s=30, tool_calls=0), policy=GatePolicy(auto_approve_max_usd=0.03),
  preregistration=None, steps=(INTAKE_STEP,))`.
- `INTAKE_STEP = Step(id="intake.t0", title="Classify and answer", kind="agent_task", agent="intake", resource="interactive",
  budget=Budget(usd=0.03, tokens=8000, wall_s=30, tool_calls=0), retry=RetryPolicy(max_attempts=1), on_exhausted="abort",
  outputs=(ArtifactContract(name="classification", kind="spec.json", schema_id="classification.v1"),
  ArtifactContract(name="answer", kind="report.md", deliverable=True)), side_effect_max="L2")`.
- The same run gives the same digest. A test computes it twice, with the snapshot's `resolved_at` changed in between.

### 8.2 `IntakeProgram.schedule` (pure)

| Rows (step `intake`, latest attempt `a`) | Actions |
|---|---|
| no approved revision | `()` |
| no attempt | `StartStep(step_id="intake.t0", revision=1, attempt=1, resource="interactive", step_key=step_key(plan=rev, step_id="intake.t0", inputs={}, image=None), inputs=(), image=None)` |
| `a` live, ref not in `attached` | `StartStep(resume=True, …)` with `a`'s own fields |
| `a` live, attached | `()` |
| `a` succeeded | `CompleteRun(revision=1, status="completed", reason="answered")` |
| `a` failed | `FailRun(revision=1, reason=f"abort:intake.t0:{a.error.failure}", step_id="intake.t0")` |
| `a` cancelled and the run not draining (resumed after a cancel) | `StartStep(attempt=a.attempt + 1, …)`: new call keys, so a completed call is never re-issued (M1 §9.2) |

### 8.3 The step (`IntakeProgram.run_step`)

Calls are `CallSpec(kind="llm", side_effect="L2", retryable=(QuotaExhausted,))`, with `call_seq` 1 for
`intake.classify` and 2 for `chat.answer`. The request is `{"role", "messages", "profile", "data_policy"}`. The thunk
is `acomplete(role, messages, engines=<the run's snapshot, read from the CAS>, data_policy=run.data_policy,
run_id=…, step_id="intake.t0", observer=collector)`. The hooks are `LedgerEventHooks(ctx.ledger, collector, ctx.blobs,
estimate={"llm_usd": EST[role], "llm_calls": 1})`, with `EST = {"intake.classify": 0.01, "chat.answer": 0.02}` (D23).
`IntakeProgram(*, acomplete=llm.acomplete)` takes the facade as a parameter for tests.

1. **Classify.**
   - With `request.tier_forced`: `Classification(tier=forced, confidence=1.0, forced=True, signals=features(text))`, and
     no call.
   - Otherwise, the `intake.classify` JSON reply is validated into `Classification`, with `signals` = the rules'
     features plus the model's. `EngineDegraded` (its policy is `rules_classification`) becomes `rules_classification`
     with `degraded=True` (§8.4).
2. **Above T0 (D13).** Return `StepResult("failed", error=AttemptError(failure="error",
   message=f"tier_unavailable:{tier}: this request needs a {tier} run, which is not built yet; /ask <question> answers
   it directly"))`. Its `finish` appends `run.classified`.
3. **Answer.** `chat.answer` with the request text, plus a one-line banner request when the classification is degraded.
   `EngineError` fails the attempt. The route label comes from `LLMResult.grounding`:
   - `ok`: `📚 From your vault (Noetrix, {count} excerpts)`;
   - `empty`: `🧠 Model knowledge: your vault had nothing on this`;
   - `unavailable`: `🧠 Model knowledge: the vault (Noetrix) was unavailable`, plus `service.degraded {service:
     "noetrix", reason}`;
   - no grounding binding: `🧠 Model knowledge ({profile} has no vault grounding)`;
   - a degraded classification appends ` · classified by rules`.

   The label is always present (M2a §8.5).
4. **Quota (D15, L-41).** On `QuotaExhausted`:
   1. `await ctx.pause_quota(detail)`, once per pause;
   2. loop on `ctx.wait_run(120)`:
      - `running` (the owner pressed `/continue`): retry the call;
      - timeout: retry the call. It is a silent re-issue, because the row is `retryable`, and its success calls
        `resume_quota`;
      - `draining`: return `StepResult("cancelled", error=AttemptError("drained", "drained while paused for quota"))`.
5. **Success.** `StepResult("succeeded", outputs=(classification, answer))`. Both outputs are put in the CAS before the
   result is returned. The `answer` blob is the answer text plus `\n\n— {route_label}`. `finish(conn, seq)` then does
   these writes, all in the driver's transaction:
   - `registry.register` for both aliases, `art://<project>/<run>/intake.t0/<name>` (M2b-D24), revision 1 and the attempt;
   - `run.classified` (`Classification`), and `UPDATE core.runs SET tier = <tier>`;
   - `service.degraded` when the vault was unavailable;
   - if `request.reply_to` is set, `enqueue_tg(result_t0_card(chat_id, run_view, answer=…, route_label=…,
     console_url=None, reply_to_message_id=reply_to.message_id), dedupe_key=f"{run_id}:result:{seq}", run_id=…)`.

### 8.4 Vocabularies and `rules_classification` (M2b-D21; M3a §3)

```python
ROUTE_HINTS = ("empirical", "method", "procedure", "definition", "current_fact", "literature", "owner_context",
               "derivation", "tooling")                       # CONSENSUS D9's question kinds
RISK_FLAGS = ("srm", "leakage", "pii", "external_write", "destructive")   # D8 (SRM, leakage gate at any tier), D17 L3/L4
def features(text: str, attachments: int = 0) -> dict[str, Json]: ...    # chars, lines, attachments, question, matched
def rules_classification(text: str, attachments: int = 0) -> Classification: ...
```

`rules_classification` is deterministic. It returns T1 when there is an attachment or a T1 keyword matches, T2 when a T2
keyword matches, and T0 otherwise. It never returns T3 (D8). Its confidence is 0.5, `degraded` is True, and its
`route_hints` and `risk_flags` come from keyword lists (module constants). The model's `route_hints` and `risk_flags` are
filtered to the vocabularies; an unknown value is dropped and listed in `signals["dropped"]`. M5 may add members.

### 8.5 The card (Frozen; `gateway/cards.py`, the fold row only)

`_STEP_KINDS` gains `"step.slot_acquired": "running"` (ADR-0008 §1.2). `step.queued` keeps `queued`, whatever its
`reason`. `contracts/golden/progress_card.v1.json` gains one case, a step that is queued, then running, then succeeded.
Existing cases are not edited.

## 9. The orchestrator process (Frozen; `engine/orchestrator.py`, `cli_serve.py`, M2-8)

```python
@dataclass(frozen=True)
class OrchestratorConfig:
    conninfo: str                 # conninfo_from_env("DSA_DB_URL"); "" when PGHOST is set (M1 §5.1)
    cas_root: Path                # paths().cas (container view)
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OrchestratorConfig: ...
async def serve(config: OrchestratorConfig, *, program: RunProgram | None = None, blobs: BlobStore | None = None,
                die: Callable[[int], NoReturn] = os._exit) -> None: ...      # program defaults to IntakeProgram()
```

`dsa serve orchestrator` runs on the selector loop on win32 (M1 §3.2). It does these things in order:
1. `setup_logging("orchestrator")`, then the config. A config error exits 2.
2. `registry.load_config()`, then `ReconcilerSubstrate(conninfo, blobs=LocalCas(cas_root))` and `launch()`.
   `SchemaNotReady` exits 2.
3. A pool, `PgLedger`, `Worker(substrate, program, ledger=…)`, and `CommandPump(PumpContext(conninfo, substrate,
   engines_profile=lambda: registry.current_config().active_profile))`.
4. Four tasks:
   - the worker;
   - the pump, which on `PumpLockUnavailable` closes and retries after `poll_s` (standby, D18). `PumpLockLost` exits 70;
   - the probes, which run M2a §10.5's `probe_noetrix`, `probe_argus` and `probe_provider` with `asyncio.to_thread`
     every `INTERVAL_S` and keep the latest results;
   - the `Heartbeater("orchestrator")`, whose detail is `HeartbeatDetail(version, pid, started_at, probes=<latest>,
     counters={**worker.counters(), "pump_active": 0 | 1})`.
5. SIGTERM, SIGINT or Ctrl-C call `worker.stop(STOP_GRACE_S)`, stop the pump, close everything and exit 0.

A task that dies stops the process. A `psycopg.OperationalError` is a lost database and exits 70; anything else exits 1
and is logged at critical. `cli_serve.py`'s `choices` become `["gateway", "orchestrator"]`. Exit codes: 0 clean, 2
config or schema, 70 lost lease, pump lock, listener or database, 1 any other.

## 10. Compose, secrets, logins, healthcheck (Frozen; M2-7)

### 10.1 Services (`compose.yaml`; SCHEDULE rule 4: M2b edits it first)

- **`gateway`** (`dsa/core:${DSA_VERSION:-dev}`, `pull_policy: build`, `command: ["dsa", "serve", "gateway"]`,
  `restart: unless-stopped`, network `dsa_core`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`).
  - `environment`: `DS_AGENTS_HOME=/srv/dsa`, `DSA_PATHS_VIEW=container`, `DSA_LOG_FORMAT=json`, `PGHOST=postgres`,
    `PGPORT=5432`, `PGDATABASE=dsa`, `PGUSER=dsa_gateway`, `PGPASSWORD=${DSA_DB_GATEWAY_PASSWORD:?}`,
    `PGAPPNAME=dsa-gateway`, `DSA_TELEGRAM_BOT_TOKEN=${DSA_TELEGRAM_BOT_TOKEN:?}`,
    `DSA_TELEGRAM_ALLOWED_USER_ID=${DSA_TELEGRAM_ALLOWED_USER_ID:-}`, and (M2a §16 Revision 1, GW-W1)
    `DSA_TELEGRAM_WIDGETS=${DSA_TELEGRAM_WIDGETS:-}` (empty is off);
  - the volume `${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/workspace/inbox:/srv/dsa/workspace/inbox` (read-write: M2a §15);
  - `depends_on: postgres: service_healthy`.
- **`orchestrator`**: the same image settings, plus:
  - `command: ["dsa", "serve", "orchestrator"]`, `stop_grace_period: 120s`, and `env_file: [.env.orchestrator]`
    (§10.2). There is no `environment` secret: its `PG*` variables come from the env file;
  - non-secret `environment`: `DS_AGENTS_HOME`, `DSA_PATHS_VIEW`, `DSA_LOG_FORMAT`,
    `DS_AGENTS_ENGINES_FILE=/srv/dsa/config/ds_agents_engines.json`, `ARGUS_API_URL=http://host.docker.internal:8787`, and (M2b-D28) `FREELLMAPI_BASE_URL=http://host.docker.internal:3001/v1` and `NOETRIX_BASE_URL=http://host.docker.internal:8051`;
  - read-only volumes: `app/ds_agents_engines.json` → `/srv/dsa/config/ds_agents_engines.json`, plus `app/cookbooks`,
    `app/skills` and `app/contracts` under `/srv/dsa` (M3a §12; the image does not copy them);
  - read-write: `dsa_cas:/srv/dsa/cas`;
  - `extra_hosts: ["host.docker.internal:host-gateway"]` (ADR-0004).
- Both have `healthcheck: {test: ["CMD", "dsa", "healthcheck", "<service>"], interval: 30s, timeout: 10s, retries: 3,
  start_period: 60s}`. `postgres` and `migrate` are unchanged (M1-8's static tests keep passing). The volume `dsa_cas`
  is added.

### 10.2 `dsa secrets` (`cli_secrets.py`)

- **`dsa secrets split [--env PATH] [--out PATH]`** reads `.env` (default `DS_AGENTS_HOME/app/.env`). It writes
  `.env.orchestrator` atomically (a temp file, then `os.replace`), and with mode 0600 where the OS supports it. The file
  holds exactly these:
  - `PGHOST=postgres`, `PGPORT=5432`, `PGDATABASE=dsa`, `PGUSER=dsa_orchestrator`, and `PGPASSWORD` taken from
    `DSA_DB_ORCHESTRATOR_PASSWORD`;
  - each `api_key_env` that `ds_agents_engines.json` names (providers and the Noetrix provider), when it is set in
    `.env`;
  - `RAG_API_TOKEN` and `ARGUS_LINK_TOKEN` when set.
  - `DSA_TAG_KEY` when set, with a warning naming it when missing, as for `DSA_SANDBOXD_TOKEN` (M7 §8.4, §16.31).

  It prints the variable names it wrote, never a value. A missing `DSA_DB_ORCHESTRATOR_PASSWORD` exits 2 with its name.
  The Telegram token never goes into this file.
- **`dsa secrets tag-key [--env PATH] [--rotate]`** writes `DSA_TAG_KEY=<64 lowercase hex>` into `.env` atomically,
  keeping every other line and the file's mode; an existing well-formed key is left unchanged unless `--rotate`; a
  malformed value, a missing file or an unwritable file exits 2; it prints the name, never a value (M7 §8.4, §16.31).
- **`dsa secrets logins`** reads `DSA_DB_ADMIN_URL` (`conninfo_from_env`), `DSA_DB_GATEWAY_PASSWORD` and
  `DSA_DB_ORCHESTRATOR_PASSWORD`. For each service role it runs `ALTER ROLE <role> WITH LOGIN PASSWORD <verifier>`.
  The verifier is computed client-side with `conn.pgconn.encrypt_password(pw, role, b"scram-sha-256")`, so neither the
  statement nor a server log line ever holds a password (L-14's concern). It is idempotent. It prints `<role>: login
  set`, and on failure the SQLSTATE and `describe()`. `dsa_api` waits for M7.
- New `.env` names go to `var/env.example.proposed`, names only (SCHEDULE rule 4): `DSA_DB_GATEWAY_PASSWORD` and
  `DSA_DB_ORCHESTRATOR_PASSWORD`. The owner copies them.

### 10.3 `dsa healthcheck <service>` (`cli_health.py`)

It reads `PG*`, then runs `SELECT extract(epoch FROM now() - beat_at) FROM core.heartbeats WHERE service = $1 AND
instance LIKE $2 || ':%' ORDER BY beat_at DESC LIMIT 1`, with `$2` the container's hostname. It exits 0 when the age is
at most `STALE_AFTER_S`, and 1 otherwise or on any error. It prints one line without secrets. The gateway already has
`SELECT` on heartbeats (M1 §5.7).

## 11. Tests (Frozen rules)

- Hermetic by default. The `pg` tests run on M1's throwaway databases, never on `dsa`. The LLM is faked through
  `IntakeProgram(acomplete=…)`, and nothing reaches the network.
- **Crash tests** follow M2a §12's pattern. `tests/engine/substrate_child.py` runs a real `Worker` with a test program,
  and parents restart children and check rows by the database clock.
  - The test program: one `batch` step of five durable calls, each `--call-s` long, ending with one L1 outbox
    enqueue, which is the "effect", deduplicated by key.
  - Kill points: `os._exit(137)` after call *n* returns and before its commit.
- **Lease-kill** (ADR-0001's two legs, ported from `proto_reconciler/criteria.py` `_lease_kill`): a 20 s call, then
  `pg_terminate_backend` on the sessions named `dsa-lease:<A's worker>`.
  - Fence leg: A's `probe_s` is 3600, so A's next write is `Fenced` with `run.fenced at = "commit"`. A `run.fenced` with
    `at = "load"` (its driver's re-read) is exempt (M2b-D25).
  - Probe leg: `probe_s` 5, so A attempts no fenced write: its only `run.fenced`, if any, has `at = "load"` (M2b-D25).
  - Each leg passes only if all of these hold:
    - A exits 70;
    - A records no call, ledger row, artifact or effect after the cut;
    - B claims (`run.claimed`, `previous_epoch` A's) and re-issues only the `issued` call, with
      `call.reissued_uncommitted`;
    - the run completes, with 0 double ledger charges and exactly 1 effect;
    - for every run, no write by epoch *e* is dated after the `run.claimed` of *e + 1*, other than `run.fenced`.
- Every hermetic version of c3, c6, c11 and the lease-kill legs runs on every change to `substrate_reconciler.py`
  (ADR-0001 Consequences).

## 12. Work packages (Frozen)

Order:
1. **W0**, the lead, after the build gate: transcribe §3's migration, §4 (`events/models.py` additions,
   `kinds.d/M2b.json`, the `VALID` entries in `tests/events/test_models.py`, the regenerated schemas) and §7
   (`engine/program.py`); commit.
2. **M2-4** and **M2-5** in parallel. Under L-46 they may also run one after the other.
3. **M2-8**.
4. **M2-7**.

A package edits only its owned paths. One commit per package after review. No multi-agent workflow and no Docker
before §13.

| WP | Kind | Owns | Depends on | Acceptance tests |
|---|---|---|---|---|
| W0 | — | `src/ds_agents/db/migrations/0015_kinds_m2b.sql`; `src/ds_agents/events/kinds.d/M2b.json`; `src/ds_agents/events/models.py` (§4 additions only); `tests/events/test_models.py` (`VALID` additions only); `contracts/schemas/event_{step_queued,step_slot_acquired,run_claimed,step_completed,step_failed,step_cancelled,run_planned,run_classified,service_degraded,run_fenced}.v1.json`; `src/ds_agents/engine/program.py` | build gate | the existing suite green; schemas byte-equal; kinds file equals `core.event_kinds` |
| M2-4 Substrate | backend (Opus) | `src/ds_agents/engine/substrate_reconciler.py`; `tests/engine/test_substrate_runs.py`, `test_substrate_crash.py`, `substrate_child.py`; handed over from M1-7 (rule 6): `tests/engine/test_substrate_contract.py`, `support.py`, `conftest.py`, `test_substrate_reconciler.py` | W0 | contract cases 9 and 11 lose their strict xfails and pass on both implementations; `test_cancel_reconcile_and_gates_are_left_to_m2_4_and_m3_7` keeps only the M3-7 half. **Lease:** `LISTEN` before the first claim; `run.claimed` data; `require_claimable`; the session's `SHOW statement_timeout` and `tcp_keepalives_*`; a `QueryCanceled` claim retried. **Probe:** a failure cancels every held run's tasks and retries twice, 1 s apart; a recovery re-claims under a new epoch; a failure calls `die(70)`; a lost listener calls `die(70)`. **Slots:** four `batch` attempts over two runs run at most three bodies at once; one `step.queued` (`global_slot`) per wait; `step.slot_acquired` after a wait and for a re-driven attempt whose last slot event was `step.queued`; two attempts of one run never share a slot number; a fenced taker unlocks; the slot and run-lock key spaces do not collide; the four class keys are distinct; drain ends a new start's wait `drained`, while a re-drive waits on. **`cancel_step`:** the holder path (status, `AttemptError` per reason, `step.cancelled`, `release_calls`, `settle_drain`, idempotent); an unmapped reason gives `ValueError` with no I/O; non-holder with draining-now gives a kick and no write, any other non-holder case `Fenced`; across processes (pump on instance A, worker on B), `/cancel now` cancels within 1 s of the commit, and the call in flight ends `ok` and charged while the next one raises `StepCancelled`. **`reconcile`:** a kick, no write. **Driver:** the bootstrap; a resumed `created` run → `running`; `RunNotStartable` dropped; `CompleteRun`; `FailRun` with the scrubbed attempt message and a problem card only with `reply_to`; `settle_drain`; `NotImplementedError` → `internal_error`; with notifications dropped, a claim within `CLAIM_POLL_S` and a re-read within `DRIVE_POLL_S`; a deposed driver woken by `run.claimed` with its call in flight is fenced at `commit`, the row stays `issued`, and `die(70)` follows its failed release. **Stop:** `WorkerStopping` at (a); the in-flight call commits; the attempt is re-driven by another worker without `call.reissued_uncommitted`. **§11:** kill -9 (c3), two child workers on three runs (c6), takeover after kill -9 (c11), both lease-kill legs |
| M2-5 T0 path | backend | `src/ds_agents/agents/__init__.py`, `agents/intake.py`, `agents/charters/intake.md`; `src/ds_agents/gateway/cards.py` (§8.5 row only); `contracts/golden/progress_card.v1.json` (one case added); `tests/agents/__init__.py`, `tests/agents/test_intake.py`; `tests/gateway/test_cards.py` (the new row's case) | W0 | bootstrap digest stable across `resolved_at`; `schedule` per §8.2's table; forced T0 makes one call; a degraded classify falls back to rules with `degraded` and the label suffix; the route label for `ok`, `empty`, `unavailable` and no grounding; T1+ → `tier_unavailable` with the problem card; quota → `paused_quota`, then retry and `resume_quota`, `/continue`, and drain → `drained`; `data_policy` passed through; the finish transaction writes outputs, `run.classified`, the tier and one card (`<run>:result:<seq>`), and no card without `reply_to`; a re-drive after a crash in `finish` writes one card; vocabularies filtered; `rules_classification` never T3; on `pg` with M2-4's `Worker`, a `start_run` row ends `completed` with one result card |
| M2-8 Orchestrator | backend | `src/ds_agents/engine/orchestrator.py`; `src/ds_agents/cli_serve.py`; `tests/engine/test_orchestrator.py` | M2-4, M2-5 | config errors exit 2 and name the variable; `SchemaNotReady` exits 2; pump standby takes over when the first pump stops; `PumpLockLost` exits 70; a heartbeat with probes and counters within `INTERVAL_S`, and a probe never delays a beat; SIGTERM → `stop` → exit 0 within the grace; end to end on `pg` with a fake facade: a text-message `start_run` becomes a completed run, an outbox result card and a progress event stream |
| M2-7 Compose | infra | `compose.yaml`; `src/ds_agents/cli_secrets.py`, `src/ds_agents/cli_health.py`; `tests/test_secrets_split.py`, `tests/test_cli_health.py`; `tests/infra/test_compose_static.py` (cases added; M1's unchanged, under rule 6); `var/env.example.proposed` (names appended) | M2-8 | `split` writes exactly the allow-listed names, atomically, prints no value, and refuses a missing password (exit 2); `logins` sends verifiers, never passwords (the statement text is checked); the static compose checks of §10.1 (each service's env holds only its own secrets, the orchestrator has no Telegram token, the mounts, the healthchecks, `-p` scoping); `healthcheck` exit codes |

## 13. Live acceptance

The rules are M2a §14's:
- every command uses `-p dsa-m2b-check` and the tag `dsa/core:m2b-check`;
- each check runs as one invocation, with a `trap` teardown;
- no session touches the owner's `dsagents` project or `dsa/core:dev`;
- only the lead's helper polls the real bot.

🖐 marks a step that needs the owner's hands.

| # | Check | Who | How | Pass |
|---|---|---|---|---|
| S1 | Full suite | session | `uv run pytest -q` (the `pg` tests on `dsa-test-pg`) | all pass |
| S2 | Lint | session | `uv run ruff check src tests prototypes scripts` | clean |
| S3 | Substrate regression | session | `uv run pytest -q tests/engine/test_substrate_crash.py tests/engine/test_substrate_contract.py` | c3, c6, c11 and both lease-kill legs pass (SCHEDULE A5) |
| L1 | Stack up, isolated | lead | build `m2b-check`; `up -d --wait postgres`; `run --rm migrate`; `dsa secrets logins`; `dsa secrets split`; `up -d --wait gateway orchestrator` | both healthy; `/status` shows the orchestrator up, with probes |
| L2 | Secrets matrix | lead | `docker inspect` each container; count each other service's secret values without printing them | 0 occurrences |
| L3 | 🖐 T0 in Telegram | lead with the owner | 10 questions through the isolated stack | every answer carries a route label; p90 ≤ 30 s from the message to the result card |
| L4 | 🖐 Kill mid-T0 | lead with the owner | `docker kill -s KILL` the orchestrator during a T0 answer; compose restarts it | the answer still arrives, once; the journal shows `ok` calls served from it, and any re-issue has `call.reissued_uncommitted` |
| L5 | 🖐 Cancel and continue a long step | lead with the owner | a host-side `substrate_child.py` (test program, `--call-s 60`) on the isolated database beside the real gateway; `/cancel`, `/cancel <ref> now`, `/continue` | the notices of M2a §4.5; the call in flight is recorded; resume completes |
| L6 | Two orchestrators | lead | `up -d --scale orchestrator=2` with three test-program runs | per run, `run.claimed` epochs strictly increase, and no write of epoch *e* follows the claim of *e + 1* |
| L7 | 🖐 Sleep | owner | the PC sleeps 10 minutes during L5's run | the run resumes and completes; at most one "down" announcement |

## 14. Open items for the lead (not settled here)

1. **Build gate.** Merge `claude/m3a-wave1` (or M3a's close) into `milestone/M0` before W0. If M2b should not wait,
   say so, and the architect replaces §7's `Action` with local types. That costs a second set of types that M3-7 then
   removes.
2. **Plan and schedule text.**
   - `IMPLEMENTATION_PLAN.md` §M2 needs an M2-8 row, and M2-4's owned paths as in §12.
   - Its "Frozen contracts (`docs/contracts/M2.md`)" line and ADR-0001 Follow-up 5 should point to M2a and M2b.
   - SCHEDULE rule 6's freeze unit stays `substrate_reconciler.py`, which D4 makes complete. Mark Follow-up 5 done at
     M2b's close.
3. **T1+ requests in M2b (D13).** They end `failed` with guidance. The alternative is a T0 answer with a banner. That is
   owner-facing behaviour; confirm it at a slot.
4. **A quota-paused T0 keeps the `interactive` slot (D15),** so every other T0 queues behind it, visibly
   (`step.queued`). Releasing the slot during a quota wait would change how ADR-0001 item 9 is read ("only while
   `running`"), so it is left as it is. M8 also needs a decision on whether quota waits count as wait time: ADR-0008
   §1.2's list omits them.
5. **Unverified platform facts.** M2-4's `pg` tests measure them, and a failure comes back to the architect for §6.2 or
   §6.3:
   - that the advisory-lock key spaces are separate;
   - that the four `hashtext` class keys are distinct;
   - that `tcp_keepalives_*` can be set by `dsa_orchestrator`;
   - that `docker compose --scale` works with these healthchecks.
6. **`FakeSubstrate.cancel_step`** accepts any reason. The M3b piece that takes `substrate_fake.py` (L-38) should move
   `CANCEL_FAILURE` into `substrate.py` and make both implementations check it.
7. **Docs sync.** These are outside M2's sections, so they are the lead's:
   - TRD Run substrate (the "As built" note resolved by §6), the NOTIFY channels table (the orchestrator also listens
     on `run_events`), the Events table (§4), and Services (§10.1);
   - the TRD's `DSA_DB_*_URL` compose sketch, replaced by `PG*` (D19).
8. **Owner actions.** Add `DSA_DB_GATEWAY_PASSWORD` and `DSA_DB_ORCHESTRATOR_PASSWORD` to `.env`; run
   `dsa secrets logins` once on the owner's stack.

## 15. ADR proposals

None. No CONSENSUS decision changes:
- D2 and D6 follow ADR-0001 items 1-2. D5 follows item 9, and D8 extends item 1's "selects `running` runs" without
  weakening it;
- D13 and D15 are interim M2b behaviour inside D8 and L-41.

If the owner wants §14 item 4's slot release, that needs a short ADR-0001 amendment through `adr-panel`.

## 16. Verified in this session (grep and read, on `milestone/M0` at 3e50492 unless stated)

- **Migrations.** The highest is `0012_chat_project.sql`, and A3 gives M2b 0015-0019. `core.runs.driver_epoch`; the
  journal statuses `issued | ok | error | retryable` and their CHECKs; the `step_attempts` FK to `plan_revisions`, and
  `step_one_live`.
- **NOTIFY.** `append_event` notifies `run_events` with `<run>:<seq>` (0002). The triggers notify `commands`,
  `outbox` and `gates` (0003). There is no `runs` channel. The roles are NOLOGIN (0004).
- **`substrate_reconciler.py`.** `claim` (per-run lease session, `application_name="dsa-lease"`), `release`, `_fenced`,
  `_FENCE_START`; `cancel_step` and `reconcile` raise `NotImplementedError("M2-4: …")`. `substrate.py`:
  `Fenced(run_id, epoch, current)`, `STARTABLE`, `_failure`. `FakeSubstrate.cancel_step` marks the attempt cancelled
  and keeps `reconciled`.
- **Engine tests.** The strict xfails in `test_substrate_contract.py` cases 9, 10 and 11. Case 9 uses reason `"owner
  cancelled"`. `test_substrate_reconciler.py::test_cancel_reconcile_and_gates_are_left_to_m2_4_and_m3_7`.
- **`commands.py`.** `PumpContext(conninfo, substrate, engines_profile)`, `PumpLockUnavailable`, `PumpLockLost`; the
  sweep calls `cancel_step(ref, "owner")`; `_reason` returns `"system"` for actor `system`.
- **`lifecycle.py`.** `set_status`, `settle_drain(conn, run_id, *, actor)`, `live_attempts`, `ALLOWED`
  (`created → running`, `paused_quota → draining`).
- **Events.** `kinds.d/M1.json` holds `run.fenced`, `call.reissued_uncommitted` and `step.queued`. `events/models.py`:
  `EVENT_MODELS`, and `RunFenced.at` with its four members. `tests/events/test_models.py` asserts `set(EVENT_MODELS) ==
  set(VALID)` and has the family-file rule. No `event_step_queued.v1.json` exists.
- **M2a modules.** `cards.py`: `problem_card`, `result_t0_card`, `_STEP_KINDS`. `outbox.enqueue_tg`.
  `health/heartbeats.Heartbeater`, `INTERVAL_S` 15, `SERVICES` with `orchestrator`. `probes.py`: the three probes.
  `cli_serve.py`: `choices=["gateway"]`.
- **IR and keys.** `PlanRevision`, `Pins` (`engines_snapshot`, `seed_root`), `Budget`, `Step`, `RetryPolicy`,
  `ArtifactContract`, the `ArtifactKind` members `spec.json` and `report.md`. `canonical.step_key(*, plan, step_id,
  inputs, image)`, `plan_digest`, `substrate_ref`.
- **Facade and engines.** `llm.complete` has a `data_policy` parameter; `QuotaExhausted` subclasses `EngineError`;
  `EngineDegraded.degradation`. Roles: `intake.classify` degrades to `rules_classification`, and `chat.answer` must
  raise. The grounding statuses are `ok`, `empty` and `unavailable`. `registry.resolve_snapshot`, `load_config`,
  `current_config`, `DS_AGENTS_ENGINES_FILE`; the profile `hybrid+noetrix` exists in `ds_agents_engines.json`.
- **Other M1 modules.** `PgLedger.release_calls(conn, *, call_keys)`. `LocalCas(root)`; `paths().cas` exists only in
  the container view.
- **Repository.** The image copies only `src`, `pyproject.toml`, `uv.lock` and `README.md`, so the engines file must be
  mounted. `compose.yaml` has only `postgres` and `migrate`. `.gitignore` covers `.env.*`.
- **psycopg 3.3.6.** `notifies(*, timeout, stop_after)` and `PGconn.encrypt_password`.
- **On `claude/m3a-wave1` (25c7917).** `selection.Classification` (`risk_flags` and `route_hints` left to M2b);
  `engine/actions.py`, `state.py`, `schedule.py`; M3a §6.2's `StartStep`, `CompleteRun`, `FailRun`; §6.5; §12's M2b
  row.
- **The prototype.** `SLOTS`, `EXIT_LEASE_LOST = 70`, `Slots` on one lease session with `hashtext(...)`;
  `Worker._recover` (two retries, re-claim or exit 70); claim-before-`LISTEN` is the defect fixed by D10.
- **Not verified** (no network allowed): PostgreSQL's documentation on advisory-lock key spaces and on
  `tcp_keepalives_*` contexts (§14 item 5).
