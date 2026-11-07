"""ReconcilerSubstrate: ADR-0001's in-house reconciler (docs/contracts/M1.md §9.4, completed by docs/contracts/M2b.md §6).

Contract (M1, unchanged):
- `launch()` opens the pool and requires `REQUIRED_MIGRATIONS` in core.schema_migrations (`SchemaNotReady` otherwise): M1's
  0001-0005 and every later one this file, `gates.py` or `questions.py` stands on (M3-7's decision).
- The fence (§5.6, M1-D12) opens every transaction here: `SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE`. An
  epoch that is not the caller's rolls the transaction back, appends `run.fenced` in a transaction of its own and raises `Fenced`.
  A call's phases use the epoch held when the call began, so a call issued under an earlier claim is fenced too.
- `start_step`: a `status` other than `running` and `waiting_gate` raises `ValueError` before the transaction. An existing attempt
  is returned whatever the run's state; a new one needs a run status in `STARTABLE` and no drain (`RunNotStartable`), is inserted
  with the given `status` (M1-D35) and appends `step.started`; a `step_one_live` violation raises `StepAlreadyLive`.
- `durable_call` is §9.2 in full: (a) a fenced transaction checks the attempt, looks the call up in core.journal and issues it;
  (b) the thunk runs with no transaction open and no connection held; (c) or (c') a fenced transaction records the outcome. While
  the attached worker stops, (a) raises `WorkerStopping` before it writes anything (M2b-D17).

Contract (M2b §6):
- `claim(run_id, *, require_claimable=False)` opens the run's own lease session (`dsa-lease:<worker>`, statement_timeout 5 s,
  server keepalives 10/5/3), takes `pg_try_advisory_lock(hashtextextended(run_id, 0))` (false: `LeaseUnavailable`) and, in one
  transaction on that session, bumps `driver_epoch` and appends `run.claimed`. With `require_claimable` a run outside §6.6's rule
  is unlocked and `None` returned. A failed statement on a lease session raises `LeaseLost`; a `QueryCanceled` (the 5 s timeout
  behind a fenced transaction) closes the session and propagates.
- Slots (§6.3) are session advisory locks `(hashtext('dsa:slot:' || class), slot_no)` on the run's own lease session; each session
  keeps the set it holds, because a session lock is re-entrant.
- `cancel_step` (M2b-D2, D22) writes only in the process that holds the run, in one fenced transaction; elsewhere it only wakes (a
  draining-now run) or raises `Fenced`. `reconcile` (D3) only kicks the attached worker.
- `Worker` is the per-process loop: `LISTEN run_events` first, then a claim scan every `claim_poll_s` and on kicks; one driver
  task per held run (§6.7) and one task per attempt; a probe of every lease session every `probe_s`; on a lost lease, cancel every
  step task, retry the probe twice and re-claim or `die(70)` (D6). `stop()` is §6.8.

Contract (M3b §4, §11; M3a §6.5; ADR-0001 items 3, 5, 6, 8, 9):
- `_apply` applies every `Action` kind, each idempotent on M3a §6.5's key. `end_attempt` cancels the attempt's own open gates and
  questions in its transaction, so a `CancelAttempt`, an owner's cancel and a finish all end them with it; `FailRun`, a
  `CompleteRun` that is not resumable and a failed or rejected replan cancel all the run's. `RequestReplan` goes to an injected
  `Replanner` in a task of its own, so no other branch waits for it, and the first tick after it ends applies its result; with
  none it is the run failure `replan_failed:<first step>` (M3b-D32). An unknown degradation is `degradation_unavailable:<name>`.
- A gate-kind attempt is created `waiting_gate` and never takes a slot. Any other attempt holds a slot only while `running`:
  `_Context.gate` and `.questions` are §4's five steps (open and park in one fenced transaction; release; wait on the row in
  fenced rounds; re-take the slot, then `waiting_gate -> running`; return). A round runs on a kick, or at `drive_poll_s`, or at
  the row's `deadline_at`, the only clock. A decided row returns at once, with no second event and no second card; a re-driven
  attempt whose row is `waiting_gate` takes no slot until step 4, and replaying an earlier decided ask while a later one is open
  stays parked.
- Every slot acquisition first keeps the run within its own `Capacity` (`program.capacity`, else `DEFAULT_CAPACITY`), counted in
  `_Driver.holders` with no await between the check and the increment (M3a-D31); `step.queued` names the reason.
- A `StartStep` while this driver still has a task for an earlier attempt of the step appends `step.queued` (`prior_task`) once
  and waits for that task's end (B-19, M3b-D30). A resume runs on the attempt's own revision, and `program.check_resume` checks
  its key.
- `external_write` (L3, L4; at most once): one fenced transaction checks the gate, inserts the row under `dedupe_key = call_key`
  and claims it `pending -> in_flight` with a lease; `Worker.effect` then runs outside any transaction, and a fenced transaction
  records `done` with its `result`. A re-drive returns that `result`; under a live lease it waits; once the lease has passed the
  row becomes `unknown` (`service.degraded`, service `outbox`) and `OutboxUnknown` ends the attempt, never a retry. A failed
  effect is `unknown` too. At most once holds per write, not per attempt. A write is its kind and level plus the row's `payload`:
  the given payload without the model's own `call_id`, the step key it was approved under, and which of this attempt's identical
  writes it is, counted in call order, so a re-drive and a retry each find theirs. A later slot of the same write takes the first
  row's outcome, and a `done` one is copied to the slot's own row (`attempts` 0) for a replay. A changed step key is a new write;
  a retry whose model rewords its args is one too.
  A `_tick` of any status, and a drive that fails (D16), make an `in_flight` past its lease `unknown` unless an effect of this
  drive is running it, and a run with such a row is claimable whatever its status (one claim, one event), so a write whose attempt
  never comes back ends named.
- A program may add `load_state(conn, run, ledger, blobs)` (`plan_program.py`), which the driver calls in its read transaction,
  and `check_resume`. With a `state` on the snapshot the driver also defaults due questions (M3b-D26) and hides what a new
  revision no longer derives (§8.8), in one fenced transaction, before it schedules.

Events go through `core.append_event` (M1-D24); the substrate's own are actor `system`, the driver's run-status kinds actor
`service:orchestrator`. Timestamps come from the database clock.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NoReturn, Protocol

import psycopg
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from ds_agents.artifacts import registry as artifacts
from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.db.pool import connect, make_pool
from ds_agents.engine import gates, lifecycle, questions
from ds_agents.engine.actions import (
    AskOwner,
    CancelAttempt,
    CompleteRun,
    ExpireGate,
    FailRun,
    LockPreregistration,
    MarkDegraded,
    MarkSkipped,
    MarkSucceeded,
    OpenGate,
    ReadyStep,
    RequestReplan,
    StartStep,
)
from ds_agents.engine.commands import CommandRow, PumpContext
from ds_agents.engine.degradations import UnknownDegradation, degradation
from ds_agents.engine.program import AttemptRow, RunSnapshot, StepResult
from ds_agents.engine.state import LOCK_REASON
from ds_agents.engine.substrate import (
    STARTABLE,
    CallHooks,
    CallInFlight,
    CallSpec,
    Fenced,
    JournalDivergence,
    LeaseUnavailable,
    RecordedCallError,
    RunNotStartable,
    SchemaNotReady,
    StepAlreadyLive,
    StepCancelled,
    SubstrateError,
    _failure,
)
from ds_agents.engines.ledger import BudgetExceeded
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.gateway.cards import RunView, problem_card
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import GateDecisionCommand, RunStatusData, cut_chars
from ds_agents.plan.canonical import jcs, plan_digest, substrate_ref
from ds_agents.plan.ir import DEFAULT_CAPACITY, RUN_ID, STEP_ID, GateDecision, PlanRevision
from ds_agents.redact import scrub

if TYPE_CHECKING:
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import ExternalWrite, GateRequest, QuestionAnswer, QuestionBatch, RunProgram
    from ds_agents.plan.ir import Json, ResourceClass

log = logging.getLogger("ds_agents.engine")

# M1's five; 15 (run.claimed, step.slot_acquired); 35 (gate.cancelled, question.cancelled, ...); 36 (owner_attempt and the
# setting questions.timeout_s); 37 (an expired confirm_l4 rejects). 10-12 are the gateway's. A later one joins when this file or
# gates.py needs it.
REQUIRED_MIGRATIONS = (1, 2, 3, 4, 5, 15, 35, 36, 37)

# --- §6.1 constants ------------------------------------------------------------------------------------------------------------
SLOT_CAPACITY = {"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}     # ADR-0001 item 9; global, not per run
PROBE_S = 5.0                 # lease probe interval (ADR-0001 item 1); tests and the fence leg inject another
PROBE_RETRY_S = 1.0           # two retries, PROBE_RETRY_S apart
EXIT_LEASE_LOST = 70
CLAIM_POLL_S = 1.0            # claim scan; covers a lost run_events NOTIFY and a dead holder's freed lock
DRIVE_POLL_S = 5.0            # a driver re-reads its rows at least this often (TRD Events: 5 s safety poll)
SLOT_POLL_S = 0.5             # a slot wait retries this often, or at once when this process frees a slot
STOP_GRACE_S = 100.0          # under compose's stop_grace_period 120 s
OUTBOX_LEASE_S = 300.0        # an in_flight row's lease: past it a re-drive makes the row unknown (TRD Journal; ADR-0001 item 6)
LEASE_STATEMENT_TIMEOUT = "5s"
CLAIMABLE = frozenset({"created", "planning", "running", "draining"})
CLAIMABLE_WITH_LIVE_ATTEMPT = frozenset({"paused", "paused_quota", "awaiting_gate"})
CANCEL_FAILURE = {"owner": "cancelled", "system": "cancelled", "run_failed": "cancelled",
                  "superseded": "superseded", "drained": "drained", "rejected": "rejected"}

ORCHESTRATOR = "service:orchestrator"

_FENCE = "SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE"
_FENCE_START = "SELECT driver_epoch, status, drain_requested FROM core.runs WHERE id = %s FOR NO KEY UPDATE"
_FENCE_RUN = "SELECT driver_epoch, status, current_revision FROM core.runs WHERE id = %s FOR NO KEY UPDATE"
_VERSIONS = "SELECT version FROM core.schema_migrations"
_TRY_LOCK = "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))"
_UNLOCK = "SELECT pg_advisory_unlock(hashtextextended(%s, 0))"
_TRY_SLOT = "SELECT pg_try_advisory_lock(hashtext('dsa:slot:' || %(class)s), %(slot_no)s)"
_UNLOCK_SLOT = "SELECT pg_advisory_unlock(hashtext('dsa:slot:' || %(class)s), %(slot_no)s)"
_LEASE_SETUP = (f"SET statement_timeout = '{LEASE_STATEMENT_TIMEOUT}'", "SET tcp_keepalives_idle = 10",
                "SET tcp_keepalives_interval = 5", "SET tcp_keepalives_count = 3")
_LIVE = "EXISTS (SELECT 1 FROM core.step_attempts a WHERE a.run_id = r.id AND a.status IN ('running', 'waiting_gate'))"
# ponytail: a scan of core.outbox at each claim scan, a partial index on in_flight if the table ever makes that slow
_OVERDUE = ("r.id IN (SELECT o.run_id FROM core.outbox o WHERE o.consumer = 'orchestrator' AND o.status = 'in_flight' "
            "AND o.lease_until <= now())")
_CLAIM_ROW = f"SELECT r.status, r.driver_epoch, {_LIVE}, {_OVERDUE} FROM core.runs r WHERE r.id = %s FOR NO KEY UPDATE"
_CLAIM = "UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s RETURNING driver_epoch"
_SCAN = (f"SELECT r.id FROM core.runs r WHERE r.status = ANY(%(claimable)s) OR (r.status = ANY(%(with_live)s) AND {_LIVE}) "
         f"OR {_OVERDUE} ORDER BY r.created_at, r.id")
_APPEND = ("SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => %s, p_data => %s, p_step => %s, "
           "p_attempt => %s, p_call_seq => %s, p_level => %s)")
_ATTEMPT = ("SELECT substrate_ref, status FROM core.step_attempts "
            "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s")
_ATTEMPT_LOCK = ("SELECT status, resource FROM core.step_attempts "
                 "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s FOR UPDATE")
_ATTEMPT_END = ("UPDATE core.step_attempts SET status = %s, finished_at = now(), outputs = %s, error = %s "
                "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s "
                "RETURNING (extract(epoch FROM finished_at - started_at) * 1000)::bigint")
_ATTEMPT_KEYS = ("SELECT call_key FROM core.journal WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s "
                 "ORDER BY call_seq")
_SLOT_EVENT = ("SELECT kind FROM core.events WHERE run_id = %s AND step_id = %s AND attempt = %s "
               "AND kind IN ('step.queued', 'step.slot_acquired') ORDER BY seq DESC LIMIT 1")
_LATEST_DRAINING = "SELECT data->>'mode' FROM core.events WHERE run_id = %s AND kind = 'run.draining' ORDER BY seq DESC LIMIT 1"
_START = ("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
          "started_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now()) "
          "ON CONFLICT (run_id, revision, step_id, attempt) DO NOTHING")
_JOURNAL_ROW = ("SELECT status, request_sha256, response_sha256, issue_count, epoch, error FROM core.journal "
                "WHERE call_key = %s FOR UPDATE")
_JOURNAL_ISSUE = ("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                  "request_sha256, status, epoch, issue_count) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'issued', %s, 1)")
# started_at moves with the issue: an outage or a quota wait between two issues is not call time (M3b-D13).
# ponytail: call_seconds counts a row's latest issue only, so a failed issue's own duration is dropped; keep a sum if that matters
_JOURNAL_REISSUE = ("UPDATE core.journal SET status = 'issued', issue_count = %s, epoch = %s, error = NULL, finished_at = NULL, "
                    "started_at = now() WHERE call_key = %s")
_JOURNAL_OK = "UPDATE core.journal SET status = 'ok', response_sha256 = %s, finished_at = now() WHERE call_key = %s"
_JOURNAL_FAILED = "UPDATE core.journal SET status = %s, error = %s, finished_at = now() WHERE call_key = %s"
_RUN_ROW = ("SELECT project_id, tier, title, status, drain_requested, data_policy, engines_profile, engines_snapshot, request, "
            "last_seq, driver_epoch, now() FROM core.runs WHERE id = %s")
_APPROVED = "SELECT ir FROM core.plan_revisions WHERE run_id = %s AND status = 'approved' ORDER BY revision DESC LIMIT 1"
_ATTEMPTS = ("SELECT revision, step_id, attempt, status, step_key, resource, substrate_ref, outputs, error, started_at, "
             "finished_at FROM core.step_attempts WHERE run_id = %s ORDER BY revision, step_id, attempt")
_INSERT_REVISION = ("INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status, "
                    "approved_by) VALUES (%s, 1, NULL, %s, %s, %s, 'approved', 'auto:intake') "
                    "ON CONFLICT (run_id, revision) DO NOTHING")
_SET_SNAPSHOT = "UPDATE core.runs SET engines_snapshot = %s, current_revision = 1, updated_at = now() WHERE id = %s"
_REVISION = "SELECT ir FROM core.plan_revisions WHERE run_id = %s AND revision = %s"
_MARK = ("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
         "outputs, degradation, started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now()) "
         "ON CONFLICT (run_id, revision, step_id, attempt) DO NOTHING")
_PARK = ("UPDATE core.step_attempts SET status = 'waiting_gate' WHERE run_id = %s AND revision = %s AND step_id = %s "
         "AND attempt = %s AND status = 'running'")
_UNPARK = ("UPDATE core.step_attempts SET status = 'running' WHERE run_id = %s AND revision = %s AND step_id = %s "
           "AND attempt = %s AND status = 'waiting_gate'")
_OWNS_OPEN = ("SELECT EXISTS (SELECT 1 FROM core.gates WHERE run_id = %(run)s AND step_id = %(step)s "
              "AND owner_attempt = %(attempt)s AND status = 'open') OR EXISTS (SELECT 1 FROM core.questions "
              "WHERE run_id = %(run)s AND step_id = %(step)s AND owner_attempt = %(attempt)s AND status = 'open')")
_GATE_OWNER = "SELECT run_id, step_id, owner_attempt FROM core.gates WHERE id = %s"
_GATE_LEFT = "SELECT status, extract(epoch FROM deadline_at - now())::float8 FROM core.gates WHERE id = %s"
_BATCH_LEFT = ("SELECT min(extract(epoch FROM deadline_at - now()))::float8 FROM core.questions WHERE batch_id = %s "
               "AND status = 'open' AND default_option IS NOT NULL")
_QUESTION_TIMEOUT = "SELECT value FROM core.settings WHERE key = 'questions.timeout_s'"
_CALL_SECONDS = ("SELECT coalesce(sum(extract(epoch FROM finished_at - started_at)), 0)::float8 FROM core.journal "
                 "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s AND call_seq < %s "
                 "AND finished_at IS NOT NULL")
_READY_DONE = ("SELECT 1 FROM core.events WHERE run_id = %s AND kind = 'step.ready' AND step_id = %s AND attempt = %s "
               "AND (data->>'revision')::int = %s LIMIT 1")
_REJECTED_PROPOSAL = ("SELECT 1 FROM core.plan_revisions WHERE run_id = %s AND parent_revision = %s AND status = 'rejected' "
                      "LIMIT 1")
_WRITE_GATE = "SELECT run_id, kind, status, decision FROM core.gates WHERE id = %s"
_OUTBOX_INSERT = ("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload) "
                  "VALUES (%s, %s, %s, 'orchestrator', %s, %s, %s) ON CONFLICT (dedupe_key) DO NOTHING")
_OUTBOX_ROW = ("SELECT status, result, extract(epoch FROM lease_until - now())::float8 FROM core.outbox WHERE dedupe_key = %s "
               "FOR UPDATE")
_OUTBOX_CLAIM = ("UPDATE core.outbox SET status = 'in_flight', attempts = attempts + 1, "
                 "lease_until = now() + make_interval(secs => %s::float8) WHERE dedupe_key = %s")
_OUTBOX_DONE = "UPDATE core.outbox SET status = 'done', result = %s, done_at = now(), lease_until = NULL WHERE dedupe_key = %s"
_OUTBOX_UNKNOWN = "UPDATE core.outbox SET status = 'unknown', lease_until = NULL WHERE dedupe_key = %s"
_OUTBOX_OVERDUE = ("SELECT o.dedupe_key, (SELECT g.step_id FROM core.gates g WHERE g.id = o.gate_id) FROM core.outbox o "
                   "WHERE o.run_id = %s AND o.consumer = 'orchestrator' AND o.status = 'in_flight' AND o.lease_until <= now()")
_OUTBOX_FIRST = ("SELECT dedupe_key FROM core.outbox WHERE run_id = %s AND consumer = 'orchestrator' AND kind = %s "
                 "AND side_effect = %s AND payload = %s ORDER BY id LIMIT 1")
_OUTBOX_COPY = ("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload, status, result, "
                "done_at) VALUES (%s, %s, %s, 'orchestrator', %s, %s, %s, 'done', %s, now()) ON CONFLICT (dedupe_key) DO NOTHING")
_REF = re.compile(r"^(run_[0-9A-HJKMNP-TV-Z]{26}):([1-9][0-9]*):([^:]+):([1-9][0-9]*)$")


class LeaseLost(SubstrateError):
    """`run_id` (None when no held run is concerned), `why`: a statement on a lease session failed (§6.2)."""

    def __init__(self, run_id: str | None, why: str) -> None:
        super().__init__(f"lease of run {run_id} lost: {why}" if run_id else f"lease lost: {why}")
        self.run_id, self.why = run_id, why


class WorkerStopping(SubstrateError):
    """The worker is stopping (§6.8); raised before any write."""

    def __init__(self) -> None:
        super().__init__("the worker is stopping")


class ExternalWriteRefused(SubstrateError):
    """An L3 or L4 write that cannot run: its gate is not a decided approval of this run, an L4 write's gate is not the owner's
    `confirm_l4`, or no effect is wired for writes."""


class OutboxUnknown(SubstrateError):
    """`call_key`: the write may have happened (an interrupted `in_flight`, or a failed effect). Never retried: reconciled by
    `dedupe_key` or put to the owner (TRD Journal)."""

    def __init__(self, call_key: str) -> None:
        super().__init__(f"external write {call_key[:12]} has an unknown outcome and is never retried")
        self.call_key = call_key


class Replanner(Protocol):                               # M3b-D32: M4b or M5 supplies one
    async def __call__(self, run: RunSnapshot, request: RequestReplan) -> PlanRevision | None: ...   # None: the repair failed


class _NotOurs(Exception):
    """The fence failed: `current` is the run's driver_epoch (None when the run has no row)."""

    def __init__(self, current: int | None) -> None:
        self.current = current


def parse_ref(ref: str) -> tuple[str, int, str, int]:
    """`<run>:<rev>:<step>:<attempt>` -> its parts; `ValueError` for a malformed ref."""
    match = _REF.fullmatch(ref)
    if match is None or re.fullmatch(STEP_ID, match.group(3)) is None:
        raise ValueError(f"substrate ref {ref!r} is not <run>:<revision>:<step>:<attempt>")
    return match.group(1), int(match.group(2)), match.group(3), int(match.group(4))


def _claimable(status: str, live: bool, overdue: bool) -> bool:
    return status in CLAIMABLE or (status in CLAIMABLE_WITH_LIVE_ATTEMPT and live) or overdue


class ReconcilerSubstrate:
    def __init__(self, conninfo: str, *, blobs: BlobStore, worker: str | None = None, pool_max: int = 5) -> None:
        self._conninfo = conninfo
        self._blobs = blobs
        self.worker = worker if worker is not None else f"worker@{socket.gethostname()}:{os.getpid()}"
        self._pool = make_pool(conninfo, name="dsa-substrate", max_size=pool_max)
        self._leases: dict[str, AsyncConnection] = {}
        self._epochs: dict[str, int] = {}
        self._slots: dict[str, set[tuple[str, int]]] = {}          # per lease session (run id): the slots it holds
        self._broken: dict[str, AsyncConnection] = {}               # a released run's session whose unlock failed
        self._in_flight: set[str] = set()
        self._attached: Worker | None = None
        self.stopping = False                                       # set by Worker.stop (§6.8)

    # --- lifecycle and the run lease --------------------------------------------------------------------------------------------

    async def launch(self) -> None:
        await self._pool.open()
        async with self._pool.connection() as conn:
            try:
                async with conn.transaction():
                    versions = {version for (version,) in await (await conn.execute(_VERSIONS)).fetchall()}
            except errors.UndefinedTable:
                versions = set()
        missing = tuple(v for v in REQUIRED_MIGRATIONS if v not in versions)
        if missing:
            raise SchemaNotReady(missing)

    def attach(self, worker: Worker) -> None:
        if self._attached is not None:
            raise ValueError("a worker is already attached to this substrate")
        self._attached = worker

    async def claim(self, run_id: str, *, require_claimable: bool = False) -> int | None:
        """Take the run lease on a session of its own and bump the driver epoch (§6.2); the epoch, or None (require_claimable)."""
        try:
            lease = await connect(self._conninfo, autocommit=True, application_name=("dsa-lease:" + self.worker)[:63])
        except psycopg.OperationalError as error:
            raise LeaseLost(None, f"claim {run_id}: connect: {type(error).__name__}") from error
        try:
            for statement in _LEASE_SETUP:
                await lease.execute(statement)
            if not (await (await lease.execute(_TRY_LOCK, (run_id,))).fetchone())[0]:
                raise LeaseUnavailable(run_id)
            epoch = await self._bump(lease, run_id, require_claimable=require_claimable)
            if epoch is None:
                await lease.execute(_UNLOCK, (run_id,))
                await lease.close()
                return None
        except errors.QueryCanceled:
            await lease.close()                         # ends the session, and with it the lock
            log.warning("claim of %s timed out behind a fenced transaction; retried at the next scan", run_id,
                        extra={"run_id": run_id})
            raise
        except psycopg.OperationalError as error:
            await lease.close()
            raise LeaseLost(None, f"claim {run_id}: {type(error).__name__}") from error
        except BaseException:
            await lease.close()
            raise
        self._leases[run_id], self._epochs[run_id] = lease, epoch
        self._slots[run_id] = set()
        return epoch

    async def _bump(self, lease: AsyncConnection, run_id: str, *, require_claimable: bool) -> int | None:
        """The claim transaction on the lease session: bump driver_epoch and append run.claimed."""
        async with lease.transaction():
            row = await (await lease.execute(_CLAIM_ROW, (run_id,))).fetchone()
            if row is None:
                raise SubstrateError(f"run {run_id} does not exist")
            if require_claimable and not _claimable(row[0], row[2], row[3]):
                return None
            (epoch,) = await (await lease.execute(_CLAIM, (run_id,))).fetchone()
            await lease.execute(_APPEND, (run_id, "run.claimed", "system",
                                          Jsonb({"epoch": epoch, "worker": self.worker, "previous_epoch": epoch - 1}),
                                          None, None, None, "info"))
        return epoch

    async def reclaim(self, run_id: str) -> int:
        """A new epoch for a run whose session survived a probe failure (§6.2 step 3): the claim transaction without the lock."""
        try:
            epoch = await self._bump(self._leases[run_id], run_id, require_claimable=False)
        except psycopg.Error as error:
            raise LeaseLost(run_id, f"reclaim: {type(error).__name__}") from error
        self._epochs[run_id] = epoch
        return epoch

    async def probe(self, run_id: str | None) -> None:
        """`SELECT 1` on the run's lease session, the session whose release failed, or (None) a fresh one; `LeaseLost`."""
        lease = None if run_id is None else self._leases.get(run_id) or self._broken.get(run_id)
        try:
            if lease is None:
                async with await connect(self._conninfo, autocommit=True) as fresh:
                    await fresh.execute("SELECT 1")
                return
            await lease.execute("SELECT 1")
        except psycopg.Error as error:
            raise LeaseLost(run_id, f"probe: {type(error).__name__}") from error

    async def release(self, run_id: str) -> None:
        """Unlock the run lease and forget the epoch; this instance is fenced from the run afterwards. A failed unlock is
        `LeaseLost`, and the session is kept for the probe retries of §6.2."""
        self._epochs.pop(run_id, None)
        self._slots.pop(run_id, None)
        lease = self._leases.pop(run_id, None)
        if lease is None:
            return
        try:
            await lease.execute(_UNLOCK, (run_id,))
        except psycopg.Error as error:
            self._broken[run_id] = lease
            raise LeaseLost(run_id, f"unlock: {type(error).__name__}") from error
        await lease.close()

    async def forget(self, run_id: str) -> None:
        """Close the run's session without an unlock (the server drops its locks with it)."""
        self._epochs.pop(run_id, None)
        self._slots.pop(run_id, None)
        for lease in (self._leases.pop(run_id, None), self._broken.pop(run_id, None)):
            if lease is not None:
                with suppress(psycopg.Error):
                    await lease.close()

    async def close(self) -> None:
        leases = [*self._leases.values(), *self._broken.values()]
        self._leases.clear()
        self._broken.clear()
        self._epochs.clear()
        self._slots.clear()
        for lease in leases:
            with suppress(psycopg.Error):
                await lease.close()                     # the server releases a closed session's locks
        await self._pool.close()

    # --- slots (§6.3) -----------------------------------------------------------------------------------------------------------

    async def try_slot(self, run_id: str, resource: str) -> int | None:
        """The lowest free slot number of the class on the run's session, skipping the session's own; None if none is free."""
        lease, mine = self._leases.get(run_id), self._slots.get(run_id)
        if lease is None or mine is None:
            raise LeaseLost(run_id, "slot: the run's lease session is gone")
        for slot_no in range(SLOT_CAPACITY[resource]):
            if (resource, slot_no) in mine:
                continue
            try:
                got = (await (await lease.execute(_TRY_SLOT, {"class": resource, "slot_no": slot_no})).fetchone())[0]
            except psycopg.Error as error:
                raise LeaseLost(run_id, f"slot: {type(error).__name__}") from error
            if got:
                mine.add((resource, slot_no))
                return slot_no
        return None

    async def release_slot(self, run_id: str, resource: str, slot_no: int) -> None:
        mine, lease = self._slots.get(run_id), self._leases.get(run_id)
        if mine is not None:
            mine.discard((resource, slot_no))
        if lease is None:
            return                                      # released or forgotten: the session's locks went with it
        try:
            await lease.execute(_UNLOCK_SLOT, {"class": resource, "slot_no": slot_no})
        except psycopg.Error as error:
            raise LeaseLost(run_id, f"slot unlock: {type(error).__name__}") from error

    def slots_held(self) -> int:
        return sum(len(mine) for mine in self._slots.values())

    # --- the fence --------------------------------------------------------------------------------------------------------------

    @asynccontextmanager
    async def _fenced(self, run_id: str, epoch: int | None, *, at: str, step_id: str | None, attempt: int | None,
                      call_seq: int | None = None, call_key: str | None = None,
                      fence: str = _FENCE) -> AsyncIterator[tuple[AsyncConnection, tuple]]:
        """One transaction that begins with the fence; yields the connection and the fence's row."""
        async with self._pool.connection() as conn:
            try:
                async with conn.transaction():
                    row = await (await conn.execute(fence, (run_id,))).fetchone()
                    if row is None or epoch is None or row[0] != epoch:
                        raise _NotOurs(None if row is None else row[0])
                    yield conn, row
            except _NotOurs as nope:
                if nope.current is not None:            # a run without a row has no event stream
                    async with conn.transaction():
                        await self._append(conn, run_id, "run.fenced",
                                           {"epoch": epoch, "current_epoch": nope.current, "worker": self.worker, "at": at,
                                            "call_key": call_key},
                                           step_id=step_id, attempt=attempt, call_seq=call_seq, level="warn")
                raise Fenced(run_id, epoch, nope.current) from None

    @staticmethod
    async def _append(conn: AsyncConnection, run_id: str, kind: str, data: Mapping[str, Any], *, step_id: str | None,
                      attempt: int | None, call_seq: int | None = None, level: str = "info", actor: str = "system") -> int:
        cur = await conn.execute(_APPEND, (run_id, kind, actor, Jsonb(data), step_id, attempt, call_seq, level))
        return (await cur.fetchone())[0]

    # --- RunSubstrate -----------------------------------------------------------------------------------------------------------

    async def start_step(self, run_id: str, revision: int, step_id: str, attempt: int, resource: ResourceClass,
                         step_key: str, *, status: Literal["running", "waiting_gate"] = "running",
                         retry: Mapping[str, Any] | None = None) -> str:
        if status not in ("running", "waiting_gate"):
            raise ValueError(f"start_step status {status!r} is not one of ('running', 'waiting_gate')")
        ref = substrate_ref(run_id, revision, step_id, attempt)
        async with self._fenced(run_id, self._epochs.get(run_id), at="start_step", step_id=step_id, attempt=attempt,
                                fence=_FENCE_START) as (conn, (_, run_status, drain_requested)):
            existing = await (await conn.execute(_ATTEMPT, (run_id, revision, step_id, attempt))).fetchone()
            if existing is not None:                    # an attempt started before a cancel or a drain is still live
                return existing[0]
            if run_status not in STARTABLE or drain_requested:
                raise RunNotStartable(run_id, run_status)
            try:
                inserted = await conn.execute(_START, (run_id, revision, step_id, attempt, step_key, status, ref, resource))
            except errors.UniqueViolation as error:
                if error.diag.constraint_name == "step_one_live":
                    raise StepAlreadyLive(run_id, step_id) from error
                raise
            if inserted.rowcount:
                await self._append(conn, run_id, "step.started", {"revision": revision, "attempt": attempt, "resource": resource},
                                   step_id=step_id, attempt=attempt)
                if retry is not None:                   # M3a §6.5: a retry's two events commit with its row
                    await self._append(conn, run_id, "step.retry", retry, step_id=step_id, attempt=attempt)
        return ref

    async def cancel_step(self, substrate_ref: str, reason: str) -> None:
        """§6.4: the holder ends the attempt in one fenced transaction; any other process only wakes, or raises Fenced."""
        run_id, revision, step_id, attempt = parse_ref(substrate_ref)
        if reason not in CANCEL_FAILURE:
            raise ValueError(f"cancel reason {reason!r} is not one of {tuple(CANCEL_FAILURE)}")
        epoch = self._epochs.get(run_id)
        if epoch is None:
            async with self._pool.connection() as conn, conn.transaction():
                row = await (await conn.execute("SELECT status, driver_epoch FROM core.runs WHERE id = %s", (run_id,))).fetchone()
                mode = (await (await conn.execute(_LATEST_DRAINING, (run_id,))).fetchone() or (None,))[0]
            if row is not None and reason in ("owner", "system") and row[0] == "draining" and mode == "now":
                if self._attached is not None:
                    self._attached.kick(run_id)
                return
            raise Fenced(run_id, None, None if row is None else row[1])
        ledger = self._attached.ledger if self._attached is not None else PgLedger()
        error = AttemptError(failure=CANCEL_FAILURE[reason], message=f"cancelled: {reason}")
        async with self._fenced(run_id, epoch, at="step_status", step_id=step_id, attempt=attempt) as (conn, _):
            if await end_attempt(conn, ledger, run_id, revision, step_id, attempt, status="cancelled", error=error) is not None:
                await lifecycle.settle_drain(conn, run_id, actor=ORCHESTRATOR)
        if self._attached is not None:
            self._attached.kick(run_id)

    async def wait_gate(self, gate_id: str, timeout_s: int) -> GateDecision:
        """M3b §11.1: the row's `deadline_at` is the truth, and `timeout_s` is ignored. Rounds are fenced under this instance's
        epoch."""
        async with self._pool.connection() as conn, conn.transaction():
            found = await (await conn.execute(_GATE_OWNER, (gate_id,))).fetchone()
        if found is None:
            raise SubstrateError(f"gate {gate_id} does not exist")
        run_id, step_id, attempt = found
        while True:
            driver = self._attached._drivers.get(run_id) if self._attached is not None else None
            mark = None if driver is None else driver.changed
            async with self._fenced(run_id, self._epochs.get(run_id), at="gate", step_id=step_id, attempt=attempt) as (conn, _):
                decision, left = await _gate_round(conn, gate_id)
            if decision is not None:
                return decision
            await self.nap(mark, left)

    async def nap(self, mark: asyncio.Event | None, left: float | None) -> None:
        """Until `mark` is set (a kick; a wait with no driver just polls), the deadline `left` seconds away, or the safety
        poll."""
        poll = self._attached.drive_poll_s if self._attached is not None else SLOT_POLL_S
        seconds = poll if left is None else min(poll, max(left, 0.05))
        if mark is None:
            await asyncio.sleep(seconds)
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(mark.wait(), seconds)

    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None:
        """`handle_gate_decision`'s write, for contract case 10. Only the owner decides; a refusal raises `SubstrateError`."""
        if not decision.decided_by.startswith("owner:"):
            raise ValueError(f"signal_gate takes an owner's decision, not {decision.decided_by!r}")
        cmd = GateDecisionCommand(gate_id=gate_id, action=decision.action, payload_sha256=decision.payload_sha256,
                                  changes=decision.changes, feedback=decision.feedback, option=decision.option)
        actor = "telegram:" + decision.decided_by.removeprefix("owner:")
        row = CommandRow(0, "gate_decision", None, cmd.model_dump(mode="json"), actor, None, 0)
        async with self._pool.connection() as conn, conn.transaction():
            applied = await gates.handle_gate_decision(PumpContext(self._conninfo, self, lambda: ""), conn, row)
        if not applied.result.ok:
            raise SubstrateError(f"gate {gate_id}: {applied.result.code}: {applied.result.message}")
        for nudge in applied.nudges:
            await nudge(self)

    async def reconcile(self, run_id: str) -> None:
        """§6.5: only a wake; no write, no NOTIFY, no claim in the caller's task."""
        if re.fullmatch(RUN_ID, run_id) is None:
            raise ValueError(f"run id {run_id!r} is not run_<ULID>")
        if self._attached is None:
            log.debug("reconcile %s: no worker attached", run_id, extra={"run_id": run_id})
            return
        self._attached.kick(run_id)

    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json:
        key = spec.call_key
        if key in self._in_flight:
            raise CallInFlight(key)
        self._in_flight.add(key)
        try:
            return await self._call(spec, key, thunk, hooks)
        finally:
            self._in_flight.discard(key)

    async def _call(self, spec: CallSpec, key: str, thunk: Callable[[], Awaitable[Json]], hooks: CallHooks | None) -> Json:
        if self.stopping:                               # §6.8: before any write
            raise WorkerStopping()
        epoch = self._epochs.get(spec.run_id)
        ref = substrate_ref(spec.run_id, spec.revision, spec.step_id, spec.attempt)
        where = {"step_id": spec.step_id, "attempt": spec.attempt, "call_seq": spec.call_seq, "call_key": key}
        request_sha = await self._blobs.put_bytes(jcs(scrub(spec.request)))
        # (a) check the attempt, look the call up and issue it
        async with self._fenced(spec.run_id, epoch, at="issue", **where) as (conn, _):
            if await self._attempt_status(conn, spec, ref) == "cancelled":
                raise StepCancelled(ref)
            row = await (await conn.execute(_JOURNAL_ROW, (key,))).fetchone()
            if row is None:
                issue = 1
                await conn.execute(_JOURNAL_ISSUE, (key, spec.run_id, spec.revision, spec.step_id, spec.attempt, spec.call_seq,
                                                    spec.kind, spec.name, spec.side_effect, request_sha, epoch))
                if hooks is not None:
                    await hooks.on_issue(conn, spec, issue)
            else:
                recorded, recorded_sha, response_sha, prior_issue, prior_epoch, error = row
                if recorded_sha != request_sha:
                    raise JournalDivergence(key, recorded_sha, request_sha)
                if recorded in ("issued", "retryable"):   # issued: an earlier issue was lost; retryable: it failed, settled
                    issue = prior_issue + 1
                    if hooks is not None:
                        await hooks.on_reissue(conn, spec, prior_issue, recorded == "issued")
                    await conn.execute(_JOURNAL_REISSUE, (issue, epoch, key))
                    if recorded == "issued":
                        await self._append(conn, spec.run_id, "call.reissued_uncommitted",
                                           {"call_key": key, "prior_epoch": prior_epoch, "prior_issue": prior_issue,
                                            "issue": issue},
                                           step_id=spec.step_id, attempt=spec.attempt, call_seq=spec.call_seq, level="warn")
                    if hooks is not None:
                        await hooks.on_issue(conn, spec, issue)
        if row is not None and recorded == "ok":
            return json.loads(await self._blobs.get_bytes(response_sha))
        if row is not None and recorded == "error":
            raise RecordedCallError(key, error)
        # (b) the call, outside any transaction
        try:
            result = await thunk()
        except Exception as exc:
            # (c') record the failure, then re-raise it
            failure = _failure(exc)
            outcome = "retryable" if isinstance(exc, spec.retryable) else "error"
            async with self._fenced(spec.run_id, epoch, at="error", **where) as (conn, _):
                await conn.execute(_JOURNAL_FAILED, (outcome, Jsonb(failure), key))
                if hooks is not None:
                    await hooks.on_error(conn, spec, issue, exc)
            raise
        # (c) record the result; a result that is not Json raises CanonicalizationError and leaves the row issued
        body = jcs(scrub(result))
        response_sha = await self._blobs.put_bytes(body)
        async with self._fenced(spec.run_id, epoch, at="commit", **where) as (conn, _):
            await conn.execute(_JOURNAL_OK, (response_sha, key))
            if hooks is not None:
                await hooks.on_commit(conn, spec, issue, json.loads(body))
            cancelled = await self._attempt_status(conn, spec, ref) == "cancelled"
        if cancelled:                                   # the completed call stays recorded and charged
            raise StepCancelled(ref)
        return json.loads(body)

    @staticmethod
    async def _attempt_status(conn: AsyncConnection, spec: CallSpec, ref: str) -> str:
        row = await (await conn.execute(_ATTEMPT, (spec.run_id, spec.revision, spec.step_id, spec.attempt))).fetchone()
        if row is None:
            raise SubstrateError(f"attempt {ref} does not exist: start_step comes first")
        return row[1]


async def end_attempt(conn: AsyncConnection, ledger: PgLedger, run_id: str, revision: int, step_id: str, attempt: int, *,
                      status: Literal["succeeded", "failed", "cancelled"], outputs: tuple[OutputEntry, ...] = (),
                      error: AttemptError | None = None) -> int | None:
    """In the caller's fenced transaction: end a live attempt, append step.<end> and release its reservations (§6.4, §6.7).
    The event's seq, or None when the attempt was not live (nothing written, so a repeat is a no-op)."""
    row = await (await conn.execute(_ATTEMPT_LOCK, (run_id, revision, step_id, attempt))).fetchone()
    if row is None or row[0] not in lifecycle.LIVE_ATTEMPT:
        return None
    dumped = [o.model_dump(mode="json") for o in outputs]
    (duration_ms,) = await (await conn.execute(_ATTEMPT_END, (
        status, Jsonb(dumped), None if error is None else Jsonb(error.model_dump(mode="json")),
        run_id, revision, step_id, attempt))).fetchone()
    data: dict[str, Any] = {"revision": revision, "attempt": attempt, "resource": row[1],
                            "duration_ms": None if duration_ms is None else max(0, int(duration_ms))}
    if outputs:
        data["outputs"] = dumped
    if error is not None:
        data["error"] = error.model_dump(mode="json")
    kind = {"succeeded": "step.completed", "failed": "step.failed", "cancelled": "step.cancelled"}[status]
    seq = await ReconcilerSubstrate._append(conn, run_id, kind, data, step_id=step_id, attempt=attempt,
                                            level="warn" if status == "failed" else "info")
    keys = [k for (k,) in await (await conn.execute(_ATTEMPT_KEYS, (run_id, revision, step_id, attempt))).fetchall()]
    if keys:
        await ledger.release_calls(conn, call_keys=keys)
    await gates.cancel_owned(conn, run_id, step_id, attempt, f"attempt {status}" if error is None else error.message)   # M3a §6.5
    return seq


async def _gate_round(conn: AsyncConnection, gate_id: str) -> tuple[GateDecision | None, float | None]:
    """One fenced look at a gate: its deadline applied if due, then its decision, or the seconds left. A gate cancelled under a
    live waiter is an error: only the end of the attempt or the run cancels one, and those end the waiter first."""
    decision = await gates.expire(conn, gate_id) or await gates.decision_of(conn, gate_id)
    if decision is not None:
        return decision, None
    status, left = await (await conn.execute(_GATE_LEFT, (gate_id,))).fetchone()
    if status != "open":
        raise SubstrateError(f"gate {gate_id} was cancelled while its attempt lives")
    return None, left


# --- the driver and the worker loop (§6.6, §6.7) -------------------------------------------------------------------------------


class _Context:
    """`StepContext` (engine/program.py) of one attempt task."""

    def __init__(self, driver: _Driver, run: RunSnapshot, plan: PlanRevision, action: StartStep, ref: str) -> None:
        self._driver = driver
        self.run, self.plan, self.attempt, self.substrate_ref = run, plan, action.attempt, ref
        self.step = next(s for s in plan.steps if s.id == action.step_id)
        self.step_key = action.step_key
        self.drive = driver.drive
        self.blobs = driver.sub._blobs
        self.ledger = driver.worker.ledger
        self.action = action                            # a fresh start's inputs, image, profile; a resume's are empty
        self._key = (self.run.run_id, plan.revision, self.step.id, self.attempt)
        self._slot_no: int | None = None
        self._writes: dict[bytes, list[str]] = {}       # by a write's content: the slots of this attempt that wrote it, in order

    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json:
        return await self._driver.sub.durable_call(spec, thunk, hooks=hooks)

    async def pause_quota(self, detail: str) -> None:
        await self._driver.run_status("paused_quota", "run.paused_quota", reason=cut_chars(detail, 500),
                                      only_from=("running",), card_detail=detail)

    async def resume_quota(self) -> None:
        await self._driver.run_status("running", "run.resumed", reason="quota_returned", only_from=("paused_quota",))

    async def wait_run(self, timeout_s: float) -> str:
        return await self._driver.wait_status(timeout_s)

    # --- the attempt's slot (ADR-0001 item 9) -----------------------------------------------------------------------------------

    async def take_slot(self, *, fresh: bool) -> None:
        """A new start or a re-drive of a `running` row; a gate-kind attempt and a re-drive of a `waiting_gate` row take none."""
        parked = any(a.step_id == self.step.id and a.attempt == self.attempt and a.status == "waiting_gate"
                     for a in self.run.attempts)
        if self.step.kind != "gate" and not parked:
            self._slot_no = await self._driver._slot(self.action, self.substrate_ref, fresh=fresh)

    async def free_slot(self) -> None:
        slot, self._slot_no = self._slot_no, None
        if slot is not None:
            await self._driver._free(self.action.resource, slot)

    @asynccontextmanager
    async def _tx(self, at: str, *, call_key: str | None = None) -> AsyncIterator[tuple[AsyncConnection, str]]:
        """A fenced transaction with the attempt's row locked, in `start_step`'s order: run row, then attempt row. An attempt that
        is no longer live raises `StepCancelled` (ADR-0001 item 8)."""
        driver = self._driver
        async with driver.sub._fenced(self.run.run_id, driver.epoch, at=at, step_id=self.step.id, attempt=self.attempt,
                                      call_key=call_key) as (conn, _):
            row = await (await conn.execute(_ATTEMPT_LOCK, self._key)).fetchone()
            if row is None or row[0] not in lifecycle.LIVE_ATTEMPT:
                raise StepCancelled(self.substrate_ref)
            yield conn, row[0]

    # --- §4: gate and questions -------------------------------------------------------------------------------------------------

    async def _ask(self, at: str, open_rows: Callable, settled: Callable) -> Any:
        """§4's five steps over a row of `open_rows`; `settled(conn)` is `(the answer or None, seconds left or None)`."""
        driver = self._driver
        if driver.sub.stopping:
            raise WorkerStopping()
        async with self._tx(at) as (conn, status):      # step 1
            await open_rows(conn)
            answer, left = await settled(conn)
            if answer is None and status == "running":
                await conn.execute(_PARK, self._key)
            # a replayed earlier ask stays parked for the later one still open (§4's invariant: no slot until its step 4)
            back = answer is not None and status == "waiting_gate" and not await self._owns_open(conn)
        if answer is None:
            await self.free_slot()                      # step 2, once waiting_gate committed
            back = True
        while answer is None:                           # step 3: a mark taken before the round misses no kick
            mark = driver.changed
            async with self._tx(at) as (conn, _):
                answer, left = await settled(conn)
            if answer is None:
                await driver.sub.nap(mark, left)
                if driver.sub.stopping:
                    raise WorkerStopping()
        if back and self.step.kind != "gate":           # step 4
            self._slot_no = await driver._slot(self.action, self.substrate_ref, fresh=False)
            async with self._tx(at) as (conn, _):
                await conn.execute(_UNPARK, self._key)
        return answer                                   # step 5

    async def _owns_open(self, conn: AsyncConnection) -> bool:
        params = {"run": self._key[0], "step": self.step.id, "attempt": self.attempt}
        return (await (await conn.execute(_OWNS_OPEN, params)).fetchone())[0]

    async def gate(self, request: GateRequest) -> GateDecision:
        async def open_rows(conn: AsyncConnection) -> None:
            await gates.open_gate(conn, run_id=self.run.run_id, gate_id=request.gate_id, gate_kind=request.gate_kind,
                                  step_id=self.step.id, revision=self.plan.revision, owner_attempt=self.attempt,
                                  payload=request.payload, default_action=request.default_action, timeout_s=request.timeout_s)

        return await self._ask("gate", open_rows, lambda conn: _gate_round(conn, request.gate_id))

    async def questions(self, batch: QuestionBatch) -> tuple[QuestionAnswer, ...]:
        if not batch.items:
            raise ValueError("a batch has one item or more")

        async def open_rows(conn: AsyncConnection) -> None:
            await questions.open_batch(conn, run_id=self.run.run_id, batch=batch, step_id=self.step.id,
                                       owner_attempt=self.attempt)

        async def settled(conn: AsyncConnection) -> tuple[tuple[QuestionAnswer, ...] | None, float | None]:
            await questions.expire_due(conn, self.run.run_id)
            done = await questions.answers_of(conn, batch.batch_id)
            if done is None:
                return None, (await (await conn.execute(_BATCH_LEFT, (batch.batch_id,))).fetchone())[0]
            if any(item.question_id not in done for item in batch.items):
                raise SubstrateError(f"batch {batch.batch_id} was cancelled while its attempt lives")
            return tuple(done[item.question_id] for item in batch.items), None

        return await self._ask("question", open_rows, settled)

    async def call_seconds(self, before_call_seq: int) -> float:
        async with self._driver.sub._pool.connection() as conn, conn.transaction():
            return (await (await conn.execute(_CALL_SECONDS, (*self._key, before_call_seq))).fetchone())[0]

    # --- §11.1: the L3+ outbox --------------------------------------------------------------------------------------------------

    def _identity(self, write: ExternalWrite) -> Jsonb:
        """The row's `payload`, which says which write this is (module docstring). The count is in memory because the runtime
        calls `external_write` for every slot on a re-drive, in the journal's order, and a retry's fresh context starts from 0."""
        body = scrub(write.payload)
        if isinstance(body, dict):
            body = {name: value for name, value in body.items() if name != "call_id"}
        slots = self._writes.setdefault(jcs([write.kind, write.side_effect, body]), [])
        if write.call_key not in slots:
            slots.append(write.call_key)
        return Jsonb({"write": body, "step_key": self.step_key, "occurrence": slots.index(write.call_key)})

    async def external_write(self, write: ExternalWrite) -> Json:
        driver, key = self._driver, write.call_key
        if driver.sub.stopping:
            raise WorkerStopping()
        payload = self._identity(write)
        while True:
            mark = driver.changed
            async with self._tx("outbox", call_key=key) as (conn, _):
                await self._check_write(conn, write)
                first = await (await conn.execute(_OUTBOX_FIRST, (self.run.run_id, write.kind, write.side_effect,
                                                                  payload))).fetchone()
                target = key if first is None else first[0]     # an earlier attempt's row of this write, or this slot's
                await conn.execute(_OUTBOX_INSERT, (target, write.kind, write.side_effect, self.run.run_id, write.gate_id,
                                                    payload))
                status, result, left = await (await conn.execute(_OUTBOX_ROW, (target,))).fetchone()
                if status == "pending":
                    if driver.worker.effect is None:    # refused before anything is claimed, and rolled back
                        raise ExternalWriteRefused(f"external write {key[:12]}: no effect is wired for {write.kind}")
                    await conn.execute(_OUTBOX_CLAIM, (OUTBOX_LEASE_S, target))
                elif status == "in_flight" and (left is None or left <= 0):
                    status = await driver.outbox_unknown(conn, target, self.step.id, self.attempt)
                elif status == "done" and target != key:   # §11.3: a replay reads each slot's own row
                    await conn.execute(_OUTBOX_COPY, (key, write.kind, write.side_effect, self.run.run_id, write.gate_id, payload,
                                                      Jsonb(result)))
            if status == "done":
                return result
            if status not in ("pending", "in_flight"):
                raise OutboxUnknown(target)
            if status == "pending":
                break
            await driver.sub.nap(mark, left)            # another drive's claim, its lease alive: it may yet finish
            if driver.sub.stopping:
                raise WorkerStopping()
        driver.writing.add(target)
        try:
            try:
                done = await driver.worker.effect(write)
                body = jcs(scrub(done))
            except Exception:
                async with driver.sub._fenced(self.run.run_id, driver.epoch, at="outbox", step_id=self.step.id,
                                              attempt=self.attempt, call_key=key) as (conn, _):
                    await driver.outbox_unknown(conn, target, self.step.id, self.attempt)
                raise
            async with driver.sub._fenced(self.run.run_id, driver.epoch, at="outbox", step_id=self.step.id, attempt=self.attempt,
                                          call_key=key) as (conn, _):
                await conn.execute(_OUTBOX_DONE, (Jsonb(json.loads(body)), target))
                row = await (await conn.execute(_ATTEMPT, self._key)).fetchone()
        finally:
            driver.writing.discard(target)
        if row[1] not in lifecycle.LIVE_ATTEMPT:        # it happened and stays recorded, as a completed call does
            raise StepCancelled(self.substrate_ref)
        return json.loads(body)

    async def _check_write(self, conn: AsyncConnection, write: ExternalWrite) -> None:
        row = await (await conn.execute(_WRITE_GATE, (write.gate_id,))).fetchone()
        decision = None if row is None or row[3] is None else GateDecision.model_validate(row[3])
        if row is None or row[0] != self.run.run_id or decision is None or decision.action not in ("approve", "choose"):
            raise ExternalWriteRefused(f"external write {write.call_key[:12]}: gate {write.gate_id} is not a decided approval of "
                                       "this run (outbox_l3_needs_gate)")
        if write.side_effect == "L3" and row[1] != "approve_l3":
            raise ExternalWriteRefused(f"external write {write.call_key[:12]}: an L3 write needs an approve_l3 gate, not a "
                                       f"{row[1]} gate")
        if write.side_effect == "L4" and (row[1] != "confirm_l4" or row[2] != "approved"):
            raise ExternalWriteRefused(f"external write {write.call_key[:12]}: an L4 write needs the owner's confirm_l4, not a "
                                       f"{row[1]} gate")


@dataclass
class _Driver:
    """One task per held run and epoch (ADR-0001 item 3)."""
    worker: Worker
    run_id: str
    epoch: int
    tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    last_seq: int = 0
    snapshot: RunSnapshot | None = None
    waiters: list[tuple[str, asyncio.Future]] = field(default_factory=list)
    known: str = ""                                     # the run status as last read, or as this drive last wrote it
    raised: str | None = None                           # the ref of the attempt task whose exception went to D16
    holders: Counter = field(default_factory=Counter)   # slots this run holds, by class (M3a-D31); only this driver counts
    changed: asyncio.Event = field(default_factory=asyncio.Event)   # replaced at each kick: set wakes every gate and outbox wait
    hidden: int | None = None                           # the revision §8.8's hiding last ran for
    readied: set[tuple[int, str, int]] = field(default_factory=set)  # the step.ready events this drive knows are written
    writing: set[str] = field(default_factory=set)      # the outbox rows an effect of this drive is running: not interrupted
    overdue: set[str] = field(default_factory=set)      # the run's in_flight rows past their lease, as last read
    replanning: tuple[int, asyncio.Task] | None = None  # the revision a Replanner works on, and its task (M3b-D32)

    @property
    def drive(self) -> str:
        return f"{self.sub.worker}:{self.epoch}"

    @property
    def sub(self) -> ReconcilerSubstrate:
        return self.worker.substrate

    def poke(self, seq: int | None = None) -> None:
        mark, self.changed = self.changed, asyncio.Event()
        mark.set()                                      # a waiter re-reads its row: it may be what this seq reports
        if seq is None or seq > self.last_seq:          # its own events do not loop it
            self.wake.set()

    async def wait_status(self, timeout_s: float) -> str:
        """The run's status at the next re-read that changes it, or the latest one read at the timeout."""
        baseline = self.known
        entry = (baseline, asyncio.get_running_loop().create_future())
        self.waiters.append(entry)
        try:
            return await asyncio.wait_for(asyncio.shield(entry[1]), timeout_s)
        except TimeoutError:
            return self.known
        finally:
            with suppress(ValueError):
                self.waiters.remove(entry)

    async def run(self) -> None:
        """Drive until the run is terminal, or not claimable with no task left, or this drive is deposed (D10). Raises
        `LeaseLost`."""
        log.info("drive started", extra={"run_id": self.run_id, "drive": self.drive})
        try:
            while True:
                self.wake.clear()
                try:
                    self._reap()
                    done = await self._tick()
                except (Fenced, LeaseLost):
                    raise
                except psycopg.OperationalError as error:
                    raise LeaseLost(self.run_id, f"drive: {type(error).__name__}") from error
                except Exception as error:                # M2b-D16
                    log.critical("drive of %s failed: %s", self.run_id, type(error).__name__,
                                 extra={"run_id": self.run_id, "drive": self.drive}, exc_info=True)
                    reason, message = f"internal_error:{type(error).__name__}", _failure(error)["message"]
                    with suppress(Exception):
                        await self.fail(reason, message, revision=None,
                                        end_live=(self.raised, cut_chars(f"{reason}: {message}" if message else reason, 500)))
                    try:                                  # a load that keeps raising never reaches _tick's sweep, and the row
                        await self._sweep_outbox()        # would keep this run claimable, so every release would re-claim it
                    except Exception as swept:
                        log.critical("outbox sweep of %s failed: %s", self.run_id, type(swept).__name__,
                                     extra={"run_id": self.run_id, "drive": self.drive}, exc_info=True)
                    await self._drain_tasks()
                    return
                if done:
                    return
                await self._wait()
        except Fenced:
            await self._drain_tasks()                   # D10: its tasks are not cancelled; each is fenced at its next write
        finally:
            tasks = list(self.tasks.values())
            if self.replanning is not None:
                tasks.append(self.replanning[1])
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            log.info("drive ended", extra={"run_id": self.run_id, "drive": self.drive})

    def _reap(self) -> None:
        """§6.7 step 1. A task's `Fenced` or `LeaseLost` ends the drive; any other exception goes to D16 (the run fails), so
        an attempt whose finish keeps raising is never re-driven in a loop."""
        for ref, task in list(self.tasks.items()):
            if task.done():
                del self.tasks[ref]
                if not task.cancelled() and task.exception() is not None:
                    if not isinstance(task.exception(), Fenced | LeaseLost):
                        self.raised = ref                   # M2b-D27: D16 ends this attempt failed
                    raise task.exception()

    async def _drain_tasks(self) -> None:
        """Wait for every step task once the drive is deposed (D10) or has failed the run (D16). `LeaseLost` is re-raised (D6);
        `Fenced` is what D10 expects of a deposed task; any other exception is logged at critical, since the drive can no
        longer act on it, but it is never dropped unseen."""
        while self.tasks:
            await asyncio.wait(list(self.tasks.values()))
            for ref, task in list(self.tasks.items()):
                if task.done():
                    del self.tasks[ref]
                    error = None if task.cancelled() else task.exception()
                    if isinstance(error, LeaseLost):
                        raise error
                    if error is not None and not isinstance(error, Fenced):
                        log.critical("attempt %s of %s failed: %s", ref, self.run_id, type(error).__name__,
                                     extra={"run_id": self.run_id, "drive": self.drive}, exc_info=error)

    async def _wait(self) -> None:
        waiter = asyncio.ensure_future(self.wake.wait())
        try:
            await asyncio.wait({waiter, *self.tasks.values()}, timeout=self.worker.drive_poll_s,
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()

    async def _tick(self) -> bool:
        """§6.7 steps 2 and 3; True when the drive is done."""
        snap = await self.load()
        if snap.driver_epoch != self.epoch:
            async with self.sub._pool.connection() as conn, conn.transaction():
                await self.sub._append(conn, self.run_id, "run.fenced",
                                       {"epoch": self.epoch, "current_epoch": snap.driver_epoch, "worker": self.sub.worker,
                                        "at": "load", "call_key": None}, step_id=None, attempt=None, level="warn")
            raise Fenced(self.run_id, self.epoch, snap.driver_epoch)
        if self.worker.stopping:
            return False
        if self.overdue - self.writing:
            await self._sweep_outbox()
        status = snap.status
        if status in lifecycle.TERMINAL:
            return not self.tasks
        if status == "created":
            await self._bootstrap(snap)
        elif status == "draining":
            live = [a for a in snap.attempts if a.status in lifecycle.LIVE_ATTEMPT]
            if snap.draining_mode == "now":
                for attempt in live:
                    await self.sub.cancel_step(attempt.substrate_ref, "owner")
            else:                                       # M2b-D26: a drain lets a live attempt finish, so re-attach it
                await self._reattach(snap, cancels=True)    # M3a-D29: and ends a waiting one
            if not live:
                async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None) as (conn, _):
                    await lifecycle.settle_drain(conn, self.run_id, actor=ORCHESTRATOR)
        elif status in ("planning", "running"):
            if not snap.drain_requested:
                await self._tend(snap)
                for action in self.worker.program.schedule(snap):
                    await self._apply(snap, action)
        else:                                           # paused, paused_quota, awaiting_gate: M2b-D26, re-attach only
            await self._reattach(snap)
            # D8: release only when not claimable with no task left; a live attempt keeps the run claimable (no re-claim loop)
            return not self.tasks and not any(a.status in lifecycle.LIVE_ATTEMPT for a in snap.attempts)
        return False

    async def _sweep_outbox(self) -> None:
        """§11.1, ADR-0001 item 6: an `in_flight` past its lease that no effect of this drive is running was interrupted. It
        becomes `unknown` here, since its attempt may never reach the write again (cancelled, superseded or drained)."""
        async with self.sub._fenced(self.run_id, self.epoch, at="outbox", step_id=None, attempt=None) as (conn, _):
            for key, step_id in await (await conn.execute(_OUTBOX_OVERDUE, (self.run_id,))).fetchall():
                if key not in self.writing:
                    await self.outbox_unknown(conn, key, step_id, None)

    async def outbox_unknown(self, conn: AsyncConnection, key: str, step_id: str | None, attempt: int | None) -> str:
        await conn.execute(_OUTBOX_UNKNOWN, (key,))
        await self.sub._append(conn, self.run_id, "service.degraded",
                               {"service": "outbox", "reason": f"outbox_unknown:{key[:12]}"},
                               step_id=step_id, attempt=attempt, level="warn")
        return "unknown"

    async def _reattach(self, snap: RunSnapshot, *, cancels: bool = False) -> None:
        """M2b-D26: apply only the program's `StartStep(resume=True)` actions; nothing new starts. Under a drain, also its
        `CancelAttempt`s (M3a-D29: a waiting attempt ends at once, a running one finishes)."""
        for action in self.worker.program.schedule(snap):
            if (isinstance(action, StartStep) and action.resume) or (cancels and isinstance(action, CancelAttempt)):
                await self._apply(snap, action)

    async def _tend(self, snap: RunSnapshot) -> None:
        """For a program that keeps a `RunState`: default the questions past their deadline (M3b-D26) and hide what a new revision
        no longer derives (§8.8), in one fenced transaction, only when there is something to do."""
        state = getattr(snap, "state", None)
        if state is None or not (snap.questions_due or self.hidden != state.revision):
            return
        async with self.sub._fenced(self.run_id, self.epoch, at="plan", step_id=None, attempt=None) as (conn, _):
            if snap.questions_due:
                await questions.expire_due(conn, self.run_id)
            if self.hidden != state.revision:
                await gates.hide_underived(conn, snap.revision, state, self.worker.capacity)
        self.hidden = state.revision

    async def load(self) -> RunSnapshot:
        """One read transaction (repeatable read) builds the snapshot; it also answers wait_status."""
        async with self.sub._pool.connection() as conn:
            async with conn.transaction():
                await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                row = await (await conn.execute(_RUN_ROW, (self.run_id,))).fetchone()
                if row is None:
                    raise SubstrateError(f"run {self.run_id} does not exist")
                (project, tier, title, status, drain, policy, profile, engines, request, last_seq, epoch, now) = row
                mode = None
                if status == "draining":
                    mode = (await (await conn.execute(_LATEST_DRAINING, (self.run_id,))).fetchone() or (None,))[0]
                ir = await (await conn.execute(_APPROVED, (self.run_id,))).fetchone()
                attempts = await (await conn.execute(_ATTEMPTS, (self.run_id,))).fetchall()
                self.overdue = {key for (key, _) in await (await conn.execute(_OUTBOX_OVERDUE, (self.run_id,))).fetchall()}
                snap = RunSnapshot(
                    run_id=self.run_id, project_id=project, tier=tier, title=title, status=status, drain_requested=drain,
                    draining_mode=mode, data_policy=policy, engines_profile=profile, engines_snapshot=engines, request=request,
                    last_seq=last_seq, driver_epoch=epoch, now=now,
                    revision=None if ir is None else PlanRevision.model_validate(ir[0]),
                    attempts=tuple(AttemptRow(rev, step, n, st, key, res, ref, tuple(OutputEntry.model_validate(o) for o in outs),
                                              None if err is None else AttemptError.model_validate(err), started, finished)
                                   for (rev, step, n, st, key, res, ref, outs, err, started, finished) in attempts),
                    attached=frozenset(self.tasks))
                load_state = getattr(self.worker.program, "load_state", None)
                if load_state is not None and epoch == self.epoch:
                    snap = await load_state(conn, snap, self.worker.ledger, self.sub._blobs)
        self.snapshot, self.last_seq, self.known = snap, last_seq, snap.status
        for baseline, future in list(self.waiters):
            if snap.status != baseline and not future.done():
                future.set_result(snap.status)
        return snap

    async def _bootstrap(self, snap: RunSnapshot) -> None:
        """A created run: insert the program's intake revision (D12), or go straight to running when one is approved."""
        boot = await self.worker.program.bootstrap(snap, self.sub._blobs) if snap.revision is None else None
        async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, status, _current)):
            if status != "created":
                return
            reason = "resumed"
            if boot is not None:
                rev, reason = boot.revision, "intake"
                digest = plan_digest(rev)
                await conn.execute(_INSERT_REVISION, (self.run_id, digest, Jsonb(rev.model_dump(mode="json")), rev.reason))
                await conn.execute(_SET_SNAPSHOT, (boot.engines_snapshot, self.run_id))
                await self.sub._append(conn, self.run_id, "run.planned", {"revision": 1, "digest": digest, "reason": rev.reason},
                                       step_id=None, attempt=None, actor=ORCHESTRATOR)
            await lifecycle.set_status(conn, self.run_id, "running", kind="run.started", actor=ORCHESTRATOR,
                                       data=RunStatusData(status="running", reason=reason))

    async def run_status(self, to: lifecycle.RunStatus, kind: str, *, reason: str, only_from: tuple[str, ...],
                         card_detail: str | None = None) -> None:
        """A fenced status change (run_status) when the run is in `only_from`; with `card_detail`, a paused_quota card."""
        async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, status, _current)):
            if status not in only_from:
                return
            row = await lifecycle.set_status(conn, self.run_id, to, kind=kind, actor=ORCHESTRATOR,
                                             data=RunStatusData(status=to, reason=reason))
            if card_detail is not None:
                await self._card(conn, row, "paused_quota", card_detail)
        self.known = to                                 # wait_status waits for a change from here, not from the stale read
        self.wake.set()

    async def _card(self, conn: AsyncConnection, row: lifecycle.RunRow, kind: Literal["failed", "paused_quota"],
                    detail: str) -> None:
        reply_to = (row.request or {}).get("reply_to")
        if not reply_to:
            return
        card = problem_card(reply_to["chat_id"], RunView(id=row.id, title=row.title, tier=row.tier, status=row.status),
                            kind=kind, detail=detail, console_url=None)
        await enqueue_tg(conn, card, dedupe_key=f"{self.run_id}:problem:{row.last_seq}", run_id=self.run_id)

    async def fail(self, reason: str, message: str, *, revision: int | None,
                   end_live: tuple[str | None, str] | None = None) -> None:
        """FailRun (§6.7): to failed with `cut_chars(f"{reason}: {message}", 500)` and, with reply_to, a problem card. With
        `end_live = (ref, message)` (D16, M2b-D27) the same transaction first ends the run's live attempts."""
        full = cut_chars(f"{reason}: {message}" if message else reason, 500)
        async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, status, current)):
            if "failed" not in lifecycle.ALLOWED[status] or (revision is not None and revision != current):
                return
            if end_live is not None:
                await self._end_live(conn, *end_live)
            await gates.cancel_all(conn, self.run_id, full)      # M3a §6.5
            row = await lifecycle.set_status(conn, self.run_id, "failed", kind="run.failed", actor=ORCHESTRATOR,
                                             data=RunStatusData(status="failed", reason=full))
            await self._card(conn, row, "failed", message or reason)

    async def _end_live(self, conn: AsyncConnection, raised: str | None, message: str) -> None:
        """M2b-D27, in D16's fenced transaction: the attempt whose task raised ends `failed` (`failure="error"`, the frozen
        `Failure` has no `internal_error`; the message carries it), every other live attempt `cancelled` with reason
        `run_failed`; each appends its `step.<end>` and releases its reservations, as `cancel_step` does."""
        cancelled = AttemptError(failure=CANCEL_FAILURE["run_failed"], message="cancelled: run_failed")
        for ref in await lifecycle.live_attempts(conn, self.run_id):
            run_id, revision, step_id, attempt = parse_ref(ref)
            if ref == raised:
                await end_attempt(conn, self.worker.ledger, run_id, revision, step_id, attempt, status="failed",
                                  error=AttemptError(failure="error", message=message))
            else:
                await end_attempt(conn, self.worker.ledger, run_id, revision, step_id, attempt, status="cancelled",
                                  error=cancelled)

    # --- the appliers (M3a §6.5) ------------------------------------------------------------------------------------------------

    async def _apply(self, snap: RunSnapshot, action: Any) -> None:
        applier = _APPLIERS.get(type(action))
        if applier is None:
            raise NotImplementedError(f"no applier for an action of kind {getattr(action, 'kind', type(action).__name__)}")
        await applier(self, snap, action)

    async def _complete(self, snap: RunSnapshot, action: CompleteRun) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, status, current)):
            if action.revision != current or status not in ("planning", "running"):
                return
            if not action.resumable:                     # a drain's cancel keeps them: /continue resumes it (M3a §6.5)
                await gates.cancel_all(conn, self.run_id, action.reason)
            data = RunStatusData(status=action.status, reason=action.reason,
                                 resumable=action.resumable if action.status == "cancelled" else None)
            await lifecycle.set_status(conn, self.run_id, action.status, kind=f"run.{action.status}", actor=ORCHESTRATOR,
                                       data=data)

    async def _fail_run(self, snap: RunSnapshot, action: FailRun) -> None:
        ends = [a for a in snap.attempts if a.step_id == action.step_id and a.error is not None]
        await self.fail(action.reason, ends[-1].error.message if ends else "", revision=action.revision)

    async def _cancel_attempt(self, snap: RunSnapshot, action: CancelAttempt) -> None:
        await self.sub.cancel_step(substrate_ref(self.run_id, action.revision, action.step_id, action.attempt), action.reason)

    async def _open_gate(self, snap: RunSnapshot, action: OpenGate) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="gate", step_id=action.step_id, attempt=None) as (conn, _):
            await gates.open_gate(conn, run_id=self.run_id, gate_id=action.gate_id, gate_kind=action.gate_kind,
                                  step_id=action.step_id, revision=action.revision, owner_attempt=None,
                                  payload=gates.scheduler_payload(action, snap.revision), default_action=action.default_action,
                                  timeout_s=action.timeout_s)

    async def _expire_gate(self, snap: RunSnapshot, action: ExpireGate) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="gate", step_id=None, attempt=None) as (conn, _):
            await gates.expire(conn, action.gate_id)

    async def _ask_owner(self, snap: RunSnapshot, action: AskOwner) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="question", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            (timeout_s,) = await (await conn.execute(_QUESTION_TIMEOUT)).fetchone()
            await questions.open_batch(conn, run_id=self.run_id, batch=questions.questions_for(action, timeout_s),
                                       step_id=action.step_id, owner_attempt=None)

    async def _lock(self, snap: RunSnapshot, action: LockPreregistration) -> None:
        if snap.revision.revision != action.revision:    # applied before: the lock revision is the approved one now
            return
        async with self.sub._fenced(self.run_id, self.epoch, at="plan", step_id=action.step_id, attempt=None) as (conn, _):
            await gates.apply_lock_revision(conn, self.run_id, snap.revision, snap.state.facts, revision=action.revision + 1)

    async def _ready(self, snap: RunSnapshot, action: ReadyStep) -> None:
        key = (action.revision, action.step_id, action.attempt)
        if key in self.readied:
            return
        async with self.sub._fenced(self.run_id, self.epoch, at="step_status", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            cur = await conn.execute(_READY_DONE, (self.run_id, action.step_id, action.attempt, action.revision))
            if await cur.fetchone() is None:
                await self.sub._append(conn, self.run_id, "step.ready", {"revision": action.revision, "attempt": action.attempt},
                                       step_id=action.step_id, attempt=action.attempt)
        self.readied.add(key)

    async def _mark(self, conn: AsyncConnection, action: Any, status: str, outputs: tuple[OutputEntry, ...] = (),
                    degraded: str | None = None) -> bool:
        """A new row of a Mark action (always `next(S)`, M3a §6.2); False when a repeat finds it."""
        ref = substrate_ref(self.run_id, action.revision, action.step_id, action.attempt)
        cur = await conn.execute(_MARK, (self.run_id, action.revision, action.step_id, action.attempt, action.step_key, status,
                                         ref, action.resource, Jsonb([o.model_dump(mode="json") for o in outputs]), degraded))
        return bool(cur.rowcount)

    async def _mark_skipped(self, snap: RunSnapshot, action: MarkSkipped) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="step_status", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            if await self._mark(conn, action, "skipped"):
                await self.sub._append(conn, self.run_id, "step.skipped",
                                       {"revision": action.revision, "attempt": action.attempt, "reason": action.reason},
                                       step_id=action.step_id, attempt=action.attempt)

    def _entry(self, snap: RunSnapshot, step_id: str, name: str, sha256: str) -> OutputEntry:
        return OutputEntry(name=name, alias=f"art://{snap.project_id}/{self.run_id}/{step_id}/{name}", sha256=sha256)

    async def _mark_succeeded(self, snap: RunSnapshot, action: MarkSucceeded) -> None:
        """A memo hit: the outputs of `source_ref`, their aliases registered in this run from the identity's row."""
        entries = tuple(self._entry(snap, action.step_id, o.name, o.sha256) for o in action.outputs)
        async with self.sub._fenced(self.run_id, self.epoch, at="step_status", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            if not await self._mark(conn, action, "succeeded", entries):
                return
            await self.sub._append(conn, self.run_id, "step.completed",
                                   {"revision": action.revision, "attempt": action.attempt, "resource": action.resource,
                                    "duration_ms": 0, "outputs": [e.model_dump(mode="json") for e in entries]},
                                   step_id=action.step_id, attempt=action.attempt)
            for entry in entries:
                source = await artifacts.resolve(conn, artifacts.identity(snap.project_id, entry.sha256))
                await artifacts.register(conn, alias=entry.alias, sha256=entry.sha256, kind=source.kind,
                                         media_type=source.media_type, size_bytes=source.size_bytes, revision=action.revision,
                                         attempt=action.attempt, storage=source.storage, location=source.location,
                                         contract=source.contract, lineage={"memo_of": action.source_ref}, actor="system")

    async def _mark_degraded(self, snap: RunSnapshot, action: MarkDegraded) -> None:
        try:
            run = degradation(action.degradation)
        except UnknownDegradation:                       # M3b-D15; a run failure ends the live attempts too (M3a-D30)
            await self.fail(f"degradation_unavailable:{action.degradation}", "", revision=action.revision, end_live=(None, ""))
            return
        plan = snap.revision
        step = next(s for s in plan.steps if s.id == action.step_id)
        entries = await run(plan, step, self.sub._blobs)         # the marker bodies, outside any transaction
        kinds = {o.name: o.kind for o in step.outputs}
        sizes = {e.sha256: len(await self.sub._blobs.get_bytes(e.sha256)) for e in entries}
        async with self.sub._fenced(self.run_id, self.epoch, at="step_status", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            if not await self._mark(conn, action, "degraded", entries, action.degradation):
                return
            await self.sub._append(conn, self.run_id, "step.degraded",
                                   {"revision": action.revision, "attempt": action.attempt, "degradation": action.degradation,
                                    "outputs": [e.model_dump(mode="json") for e in entries]},
                                   step_id=action.step_id, attempt=action.attempt, level="warn")
            for e in entries:
                await artifacts.register(conn, alias=e.alias, sha256=e.sha256, kind=kinds[e.name], media_type="application/json",
                                         size_bytes=sizes[e.sha256], revision=action.revision, attempt=action.attempt,
                                         storage="cas", location=f"sha256/{e.sha256[:2]}/{e.sha256[2:4]}/{e.sha256}",
                                         actor="system")

    async def _request_replan(self, snap: RunSnapshot, action: RequestReplan) -> None:
        """M3a §6.5, M3b-D32. A proposal the owner rejected ends the run `cancelled`; no replanner, or a repair that fails, ends
        it `failed`; either way the live attempts and the open gates and questions end with it. Otherwise the proposal is gated,
        and its row is the record `replan_pending` reads. The replanner may be slow, so it runs in its own task, tracked on the
        driver: ticks go on, and the first one after it ends applies its result; a revision that moved on drops it."""
        first = action.failures[0].step_id
        running = self.replanning
        if running is not None and running[0] == action.revision and not running[1].done():
            return
        async with self.sub._fenced(self.run_id, self.epoch, at="plan", step_id=first, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, status, current)):
            if action.revision != current:
                return
            if await (await conn.execute(_REJECTED_PROPOSAL, (self.run_id, action.revision))).fetchone() is not None:
                reason = f"replan_rejected:{first}"
                if "cancelled" in lifecycle.ALLOWED[status]:
                    await self._end_live(conn, None, "")
                    await gates.cancel_all(conn, self.run_id, reason)
                    await lifecycle.set_status(conn, self.run_id, "cancelled", kind="run.cancelled", actor=ORCHESTRATOR,
                                               data=RunStatusData(status="cancelled", reason=reason, resumable=False))
                return
        replanner = self.worker.replanner
        if replanner is not None and (running is None or running[0] != action.revision):
            if running is not None:
                running[1].cancel()
            task = asyncio.create_task(replanner(snap, action), name=f"replan {self.run_id}:{action.revision}")
            task.add_done_callback(lambda _: self.wake.set())
            self.replanning = (action.revision, task)
            return
        self.replanning = None
        if replanner is not None and running[1].cancelled():               # not this driver's doing: named, not a stuck run
            await self.fail(f"replan_failed:{first}", "", revision=action.revision, end_live=(None, ""))
            return
        proposal = None if replanner is None else running[1].result()      # a replanner's exception goes to D16
        if proposal is None:
            await self.fail(f"replan_failed:{first}", "", revision=action.revision, end_live=(None, ""))
            return
        if proposal.run_id != self.run_id or proposal.parent_revision != action.revision or proposal.revision <= action.revision:
            raise SubstrateError(f"the replanner's revision {proposal.revision} does not follow revision {action.revision}")
        async with self.sub._fenced(self.run_id, self.epoch, at="plan", step_id=first, attempt=None,
                                    fence=_FENCE_RUN) as (conn, (_, _status, current)):
            if action.revision != current:
                return
            await self.sub._append(conn, self.run_id, "plan.revision_proposed",
                                   {"revision": proposal.revision, "digest": plan_digest(proposal),
                                    "parent_revision": action.revision, "reason": proposal.reason[:500]},
                                   step_id=None, attempt=None, actor=ORCHESTRATOR)
            await gates.open_plan_gate(conn, self.run_id, proposal, tier=snap.tier, parent=snap.revision)

    async def _start(self, snap: RunSnapshot, action: StartStep) -> None:
        plan = snap.revision
        if plan is None or plan.revision != action.revision:     # a kept attempt of an older revision (M3a §6.5)
            plan = await self._revision(action.revision)
        step = next(s for s in plan.steps if s.id == action.step_id)
        if self._prior_task(action):                    # B-19: the task's done-callback wakes the driver
            await self._queue_once(action, "prior_task")
            return
        check = getattr(self.worker.program, "check_resume", None)
        if action.resume and check is not None:
            check(snap, plan, action)
        try:
            ref = await self.sub.start_step(self.run_id, action.revision, action.step_id, action.attempt, action.resource,
                                            action.step_key, status="waiting_gate" if step.kind == "gate" else "running",
                                            retry=self._retry_data(snap, plan, action))
        except RunNotStartable:
            return                                      # dropped until the next wake (M3a-D47)
        if ref not in self.tasks:
            task = asyncio.create_task(self._attempt(snap, plan, action, ref), name=f"attempt {ref}")
            task.add_done_callback(lambda _: self.wake.set())
            self.tasks[ref] = task

    async def _revision(self, revision: int) -> PlanRevision:
        async with self.sub._pool.connection() as conn, conn.transaction():
            row = await (await conn.execute(_REVISION, (self.run_id, revision))).fetchone()
        if row is None:
            raise SubstrateError(f"run {self.run_id} has no revision {revision}")
        return PlanRevision.model_validate(row[0])

    def _prior_task(self, action: StartStep) -> bool:
        for ref, task in self.tasks.items():
            _, _, step_id, attempt = parse_ref(ref)
            if step_id == action.step_id and attempt < action.attempt and not task.done():
                return True
        return False

    async def _queue_once(self, action: StartStep, reason: str) -> None:
        """`step.queued`, once per wait: a fenced transaction appends it unless the attempt's latest slot event is one already."""
        where = {"step_id": action.step_id, "attempt": action.attempt}
        async with self.sub._fenced(self.run_id, self.epoch, at="slot", **where) as (conn, _):
            if await self._slot_event(conn, action) != "step.queued":
                await self.sub._append(conn, self.run_id, "step.queued", {
                    "revision": action.revision, "attempt": action.attempt, "resource": action.resource, "reason": reason},
                    **where)

    @staticmethod
    def _retry_data(snap: RunSnapshot, plan: PlanRevision, action: StartStep) -> dict[str, Any] | None:
        """M3a §6.3 item 6: a start is a retry when the newest attempt of revision R or base that was not drained failed."""
        if action.resume:
            return None
        base = plan.parent_revision if plan.reason == LOCK_REASON else plan.revision
        cur = sorted((a for a in snap.attempts if a.step_id == action.step_id and a.revision in (plan.revision, base)),
                     key=lambda a: a.attempt, reverse=True)
        prior = next((a for a in cur if not (a.status == "cancelled" and a.error is not None
                                             and a.error.failure == "drained")), None)
        if prior is None or prior.status != "failed":
            return None
        return {"revision": action.revision, "attempt": action.attempt, "previous_attempt": prior.attempt,
                "failure": prior.error.failure if prior.error is not None else "error"}

    async def _attempt(self, snap: RunSnapshot, plan: PlanRevision, action: StartStep, ref: str) -> None:
        """The attempt task (§6.7): a slot unless it waits or is a gate, the program's step, the fenced finish."""
        ctx = _Context(self, snap, plan, action, ref)
        try:
            try:
                await ctx.take_slot(fresh=not action.resume)
                try:
                    result = await self.worker.program.run_step(ctx)
                except (StepCancelled, Fenced, LeaseLost, WorkerStopping, psycopg.OperationalError):
                    raise
                except Exception as exc:
                    failure = "budget" if isinstance(exc, BudgetExceeded) else "error"
                    result = StepResult("failed", error=AttemptError(failure=failure, message=_failure(exc)["message"]))
                await self._finish(action, result)
            finally:
                await ctx.free_slot()
        except (StepCancelled, WorkerStopping):
            return
        except psycopg.OperationalError as error:
            raise LeaseLost(self.run_id, f"attempt {ref}: {type(error).__name__}") from error

    async def _finish(self, action: StartStep, result: StepResult) -> None:
        async with self.sub._fenced(self.run_id, self.epoch, at="step_status", step_id=action.step_id,
                                    attempt=action.attempt) as (conn, _):
            seq = await end_attempt(conn, self.worker.ledger, self.run_id, action.revision, action.step_id, action.attempt,
                                    status=result.status, outputs=result.outputs, error=result.error)
            if seq is None:
                return                                  # cancelled meanwhile: write nothing
            if result.finish is not None:
                await result.finish(conn, seq)
            await lifecycle.settle_drain(conn, self.run_id, actor=ORCHESTRATOR)

    async def _slot(self, action: StartStep, ref: str, *, fresh: bool) -> int:
        """§6.3 and M3a-D31: a slot of the attempt's class on the run's session, within the run's own counts; step.queued, with
        the reason, once per wait."""
        where = {"step_id": action.step_id, "attempt": action.attempt}
        data = {"revision": action.revision, "attempt": action.attempt, "resource": action.resource}
        while True:
            if self.sub.stopping:
                raise WorkerStopping()
            reason = self._count_in(action.resource)
            if reason is None:
                try:
                    slot = await self.sub.try_slot(self.run_id, action.resource)
                except BaseException:
                    self.holders[action.resource] -= 1
                    raise
                if slot is None:
                    self.holders[action.resource] -= 1
                    reason = "global_slot"
                else:
                    try:
                        async with self.sub._fenced(self.run_id, self.epoch, at="slot", **where) as (conn, _):
                            await self._raise_unless_live(conn, action, ref)
                            if await self._slot_event(conn, action) == "step.queued":
                                await self.sub._append(conn, self.run_id, "step.slot_acquired", data, **where)
                    except BaseException:
                        await self._free(action.resource, slot)   # a session lock outlives a rollback
                        raise
                    return slot
            async with self.sub._fenced(self.run_id, self.epoch, at="slot", fence=_FENCE_START,
                                        **where) as (conn, (_, _status, drain_requested)):
                await self._raise_unless_live(conn, action, ref)
                if await self._slot_event(conn, action) != "step.queued":
                    await self.sub._append(conn, self.run_id, "step.queued", {**data, "reason": reason}, **where)
            if drain_requested and fresh:               # L-31: a new start under a drain ends drained; a re-drive waits on
                await self.sub.cancel_step(ref, "drained")
                raise StepCancelled(ref)
            await self.worker.wait_slot(action.resource)

    async def _raise_unless_live(self, conn: AsyncConnection, action: StartStep, ref: str) -> None:
        """ADR-0001 item 8, before a fenced slot write."""
        row = await (await conn.execute(_ATTEMPT, (self.run_id, action.revision, action.step_id, action.attempt))).fetchone()
        if row is None or row[1] not in lifecycle.LIVE_ATTEMPT:
            raise StepCancelled(ref)

    def _count_in(self, resource: str) -> str | None:
        """M3a-D31: the run's own count, with no await between the check and the increment; the reason it must wait, else None."""
        capacity = self.worker.capacity
        if self.holders[resource] >= capacity.per_class[resource]:
            return "per_class"
        if self.holders.total() >= capacity.max_parallel_steps:
            return "max_parallel_steps"
        self.holders[resource] += 1
        return None

    async def _free(self, resource: str, slot: int) -> None:
        self.holders[resource] -= 1
        await self.sub.release_slot(self.run_id, resource, slot)
        self.worker.slot_freed(resource)

    async def _slot_event(self, conn: AsyncConnection, action: StartStep) -> str | None:
        row = await (await conn.execute(_SLOT_EVENT, (self.run_id, action.step_id, action.attempt))).fetchone()
        return None if row is None else row[0]


_APPLIERS: dict[type, Callable[..., Awaitable[None]]] = {
    StartStep: _Driver._start, CompleteRun: _Driver._complete, FailRun: _Driver._fail_run, CancelAttempt: _Driver._cancel_attempt,
    OpenGate: _Driver._open_gate, ExpireGate: _Driver._expire_gate, AskOwner: _Driver._ask_owner,
    LockPreregistration: _Driver._lock, ReadyStep: _Driver._ready, MarkSkipped: _Driver._mark_skipped,
    MarkSucceeded: _Driver._mark_succeeded, MarkDegraded: _Driver._mark_degraded, RequestReplan: _Driver._request_replan,
}


class Worker:
    """One per process (§6.6): listens, claims, drives, probes; see the module docstring."""

    def __init__(self, substrate: ReconcilerSubstrate, program: RunProgram, *, ledger: PgLedger,
                 claim_poll_s: float = CLAIM_POLL_S, drive_poll_s: float = DRIVE_POLL_S, probe_s: float = PROBE_S,
                 retry_s: float = PROBE_RETRY_S, die: Callable[[int], NoReturn] = os._exit,
                 replanner: Replanner | None = None, effect: Callable[[ExternalWrite], Awaitable[Json]] | None = None) -> None:
        self.substrate, self.program, self.ledger = substrate, program, ledger
        self.replanner, self.effect = replanner, effect  # M3b-D32; the L3+ write itself, none shipped in M3b
        self.capacity = getattr(program, "capacity", DEFAULT_CAPACITY)
        self.claim_poll_s, self.drive_poll_s, self.probe_s, self.retry_s = claim_poll_s, drive_poll_s, probe_s, retry_s
        self.die = die
        self._drivers: dict[str, _Driver] = {}
        self._drives: dict[str, asyncio.Task] = {}
        self._scan = asyncio.Event()
        self._freed: dict[str, asyncio.Event] = {}
        self._lost: LeaseLost | None = None
        self._stopped = asyncio.Event()
        self.stopping = False
        self.listening = asyncio.Event()
        self.kicks: list[tuple[str, int | None]] = []   # the latest kicks (at most 100), for tests
        substrate.attach(self)

    @property
    def held(self) -> frozenset[str]:
        return frozenset(self.substrate._epochs)

    def counters(self) -> dict[str, int]:
        running = sum(1 for d in self._drivers.values() for t in d.tasks.values() if not t.done())
        return {"runs_held": len(self.substrate._epochs), "attempts_running": running, "slots_held": self.substrate.slots_held()}

    def kick(self, run_id: str, seq: int | None = None) -> None:
        self.kicks = [*self.kicks[-99:], (run_id, seq)]
        driver = self._drivers.get(run_id)
        if driver is not None:
            driver.poke(seq)
        elif not self.stopping:
            self._scan.set()

    def slot_freed(self, resource: str) -> None:
        event = self._freed.get(resource)
        if event is not None:
            event.set()

    async def wait_slot(self, resource: str) -> None:
        event = self._freed.setdefault(resource, asyncio.Event())
        event.clear()
        with suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), SLOT_POLL_S)

    def _lose(self, error: LeaseLost) -> None:
        if self._lost is None:
            log.error("lease lost: %s", error.why, extra={"run_id": error.run_id})
            self._lost = error
        self._scan.set()

    async def run(self) -> None:
        """Until stop() or cancellation; die(70) per §6.2."""
        listener = asyncio.create_task(self._listen(), name="listener")
        ready = asyncio.ensure_future(self.listening.wait())
        await asyncio.wait({ready, listener}, return_when=asyncio.FIRST_COMPLETED)
        ready.cancel()
        probe = asyncio.create_task(self._probe(), name="probe")
        helpers = {listener, probe}
        try:
            while not self.stopping:
                if any(helper.done() for helper in helpers):     # a lost listener is a lost lease (§6.2)
                    log.error("the listener or the probe loop ended")
                    self.die(EXIT_LEASE_LOST)
                if self._lost is not None:
                    await self._recover()
                    continue
                self._scan.clear()
                await self._claim_scan()
                if self._lost is not None or self.stopping:
                    continue
                kick = asyncio.ensure_future(self._scan.wait())
                await asyncio.wait({kick, *helpers}, timeout=self.claim_poll_s, return_when=asyncio.FIRST_COMPLETED)
                kick.cancel()
            while not self._stopped.is_set():           # stop()'s grace: a lost lease still exits 70 (§6.2)
                self._scan.clear()                      # cleared before the check: _lose sets _lost, then _scan
                if self._lost is not None:
                    log.critical("lease lost while stopping; exiting %d", EXIT_LEASE_LOST)
                    self.die(EXIT_LEASE_LOST)
                    return
                stopped, kick = asyncio.ensure_future(self._stopped.wait()), asyncio.ensure_future(self._scan.wait())
                await asyncio.wait({stopped, kick}, return_when=asyncio.FIRST_COMPLETED)
                stopped.cancel()
                kick.cancel()
        finally:
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)

    async def _listen(self) -> None:
        conn = await connect(self.substrate._conninfo, autocommit=True,
                             application_name=("dsa-listen:" + self.substrate.worker)[:63])
        try:
            await conn.execute("LISTEN run_events")
            self.listening.set()                        # L-22: no claim before LISTEN is up
            async for note in conn.notifies():
                if not self.stopping:
                    run_id, _, seq = note.payload.partition(":")
                    self.kick(run_id, int(seq) if seq.isdigit() else None)
        finally:
            with suppress(psycopg.Error):
                await conn.close()

    async def _probe(self) -> None:
        while True:
            await asyncio.sleep(self.probe_s)
            if self._lost is not None:
                continue
            for run_id in list(self.substrate._leases):
                try:
                    await self.substrate.probe(run_id)
                except LeaseLost as error:
                    self._lose(error)
                    break

    async def _claim_scan(self) -> None:
        try:
            async with self.substrate._pool.connection() as conn:
                rows = await (await conn.execute(_SCAN, {"claimable": sorted(CLAIMABLE),
                                                         "with_live": sorted(CLAIMABLE_WITH_LIVE_ATTEMPT)})).fetchall()
        except psycopg.OperationalError as error:
            self._lose(LeaseLost(None, f"claim scan: {type(error).__name__}"))
            return
        for (run_id,) in rows:
            if self.stopping or self._lost is not None:
                return
            if run_id in self.substrate._epochs or run_id in self._drives:
                continue
            try:
                epoch = await self.substrate.claim(run_id, require_claimable=True)
            except (LeaseUnavailable, errors.QueryCanceled):
                continue                                # another session drives it; or retried at the next scan
            except LeaseLost as error:
                self._lose(error)
                return
            if epoch is not None:
                self._start_drive(run_id, epoch)

    def _start_drive(self, run_id: str, epoch: int) -> None:
        driver = self._drivers[run_id] = _Driver(self, run_id, epoch)
        self._drives[run_id] = asyncio.create_task(self._drive(driver), name=f"drive {run_id}")

    async def _drive(self, driver: _Driver) -> None:
        try:
            await driver.run()
        except LeaseLost as error:
            self._lose(error)
            return
        finally:
            if self._drivers.get(driver.run_id) is driver:
                del self._drivers[driver.run_id]
                self._drives.pop(driver.run_id, None)
        if self.stopping:
            return
        try:
            await self.substrate.release(driver.run_id)   # §6.6 step 3: the driver returned once its step tasks ended
        except LeaseLost as error:
            self._lose(error)
        self._scan.set()

    async def _recover(self) -> None:
        """§6.2 steps 1-4: cancel every step task of every held run, retry the failing session's probe twice, then re-claim
        each held run under a new epoch, or die(70)."""
        lost = self._lost
        drives = list(self._drives.values())
        for task in drives:
            task.cancel()
        await asyncio.gather(*drives, return_exceptions=True)
        self._drivers.clear()
        self._drives.clear()
        targets = [lost.run_id] if lost.run_id is not None else list(self.substrate._leases) or [None]   # B-6
        for attempt in (1, 2):
            await asyncio.sleep(self.retry_s)
            try:
                for run_id in targets:
                    await self.substrate.probe(run_id)
            except LeaseLost as error:
                log.error("probe retry %d failed: %s", attempt, error.why)
                continue
            break
        else:
            log.critical("lease lost; exiting %d", EXIT_LEASE_LOST)
            self.die(EXIT_LEASE_LOST)
            return
        log.warning("probe retry succeeded: the sessions and their locks are intact; re-driving from rows")
        self._lost = None
        for run_id in list(self.substrate._broken):
            await self.substrate.forget(run_id)
        for run_id in list(self.substrate._leases):
            try:
                epoch = await self.substrate.reclaim(run_id)
            except LeaseLost as error:
                self._lose(error)
                return
            self._start_drive(run_id, epoch)

    async def stop(self, grace_s: float = STOP_GRACE_S) -> None:
        """§6.8: stop claiming; durable_call (a) and slot rounds raise WorkerStopping; wait up to grace_s for the step tasks;
        cancel what is left and release every lease."""
        self.stopping = self.substrate.stopping = True
        self._scan.set()
        for driver in self._drivers.values():           # a gate wait ends now, not at its poll: its row stays for a re-drive
            driver.poke()
        tasks = [t for d in self._drivers.values() for t in d.tasks.values() if not t.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=grace_s)
        drives = list(self._drives.values())
        for task in drives:
            task.cancel()
        await asyncio.gather(*drives, return_exceptions=True)
        self._drivers.clear()
        self._drives.clear()
        for run_id in list(self.substrate._leases):
            try:
                await self.substrate.release(run_id)
            except LeaseLost:
                await self.substrate.forget(run_id)
        self._stopped.set()
