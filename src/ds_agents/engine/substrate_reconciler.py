"""ReconcilerSubstrate: ADR-0001's in-house reconciler (docs/contracts/M1.md §9.4, completed by docs/contracts/M2b.md §6).

Contract (M1, unchanged):
- `launch()` opens the pool and requires migrations 0001-0005 in core.schema_migrations (`SchemaNotReady` otherwise).
- The fence (§5.6, M1-D12) opens every transaction here: `SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE`.
  An epoch that is not the caller's rolls the transaction back, appends `run.fenced` in a transaction of its own and raises
  `Fenced`. A call's phases use the epoch held when the call began, so a call issued under an earlier claim is fenced too.
- `start_step`: a `status` other than `running` and `waiting_gate` raises `ValueError` before the transaction. An existing
  attempt is returned whatever the run's state; a new one needs a run status in `STARTABLE` and no drain (`RunNotStartable`),
  is inserted with the given `status` (M1-D35) and appends `step.started`; a `step_one_live` violation raises `StepAlreadyLive`.
- `durable_call` is §9.2 in full: (a) a fenced transaction checks the attempt, looks the call up in core.journal and issues it;
  (b) the thunk runs with no transaction open and no connection held; (c) or (c') a fenced transaction records the outcome.
  While the attached worker stops, (a) raises `WorkerStopping` before it writes anything (M2b-D17).

Contract (M2b §6):
- `claim(run_id, *, require_claimable=False)` opens the run's own lease session (`dsa-lease:<worker>`, statement_timeout 5 s,
  server keepalives 10/5/3), takes `pg_try_advisory_lock(hashtextextended(run_id, 0))` (false: `LeaseUnavailable`) and, in one
  transaction on that session, bumps `driver_epoch` and appends `run.claimed`. With `require_claimable` a run outside §6.6's
  rule is unlocked and `None` returned. A failed statement on a lease session raises `LeaseLost`; a `QueryCanceled` (the 5 s
  timeout behind a fenced transaction) closes the session and propagates.
- Slots (§6.3) are session advisory locks `(hashtext('dsa:slot:' || class), slot_no)` on the run's own lease session; each
  session keeps the set it holds, because a session lock is re-entrant.
- `cancel_step` (M2b-D2, D22) writes only in the process that holds the run, in one fenced transaction; elsewhere it only wakes
  (a draining-now run) or raises `Fenced`. `reconcile` (D3) only kicks the attached worker.
- `Worker` is the per-process loop: `LISTEN run_events` first, then a claim scan every `claim_poll_s` and on kicks; one driver
  task per held run (§6.7) and one task per attempt; a probe of every lease session every `probe_s`; on a lost lease, cancel
  every step task, retry the probe twice and re-claim or `die(70)` (D6). `stop()` is §6.8.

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
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import psycopg
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.db.pool import connect, make_pool
from ds_agents.engine import lifecycle
from ds_agents.engine.actions import CompleteRun, FailRun, StartStep
from ds_agents.engine.program import AttemptRow, RunSnapshot, StepResult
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
from ds_agents.payloads import RunStatusData, cut_chars
from ds_agents.plan.canonical import jcs, plan_digest, substrate_ref
from ds_agents.plan.ir import RUN_ID, STEP_ID, PlanRevision
from ds_agents.redact import scrub

if TYPE_CHECKING:
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.engine.program import RunProgram
    from ds_agents.plan.ir import GateDecision, Json, ResourceClass

log = logging.getLogger("ds_agents.engine")

REQUIRED_MIGRATIONS = (1, 2, 3, 4, 5)

# --- §6.1 constants ------------------------------------------------------------------------------------------------------------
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
_CLAIM_ROW = f"SELECT r.status, r.driver_epoch, {_LIVE} FROM core.runs r WHERE r.id = %s FOR NO KEY UPDATE"
_CLAIM = "UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s RETURNING driver_epoch"
_SCAN = (f"SELECT r.id FROM core.runs r WHERE r.status = ANY(%(claimable)s) OR (r.status = ANY(%(with_live)s) AND {_LIVE}) "
         "ORDER BY r.created_at, r.id")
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
_JOURNAL_REISSUE = ("UPDATE core.journal SET status = 'issued', issue_count = %s, epoch = %s, error = NULL, finished_at = NULL "
                    "WHERE call_key = %s")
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


def _claimable(status: str, live: bool) -> bool:
    return status in CLAIMABLE or (status in CLAIMABLE_WITH_LIVE_ATTEMPT and live)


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
            if require_claimable and not _claimable(row[0], row[2]):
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
                         step_key: str, *, status: Literal["running", "waiting_gate"] = "running") -> str:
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
        raise NotImplementedError("M3-7: gates are rows with a deadline_at, awaited under NOTIFY gates")

    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None:
        raise NotImplementedError("M3-7: gates are rows with a deadline_at, awaited under NOTIFY gates")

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
    return seq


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

    @property
    def drive(self) -> str:
        return f"{self.sub.worker}:{self.epoch}"

    @property
    def sub(self) -> ReconcilerSubstrate:
        return self.worker.substrate

    def poke(self, seq: int | None = None) -> None:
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
                    await self._drain_tasks()
                    return
                if done:
                    return
                await self._wait()
        except Fenced:
            await self._drain_tasks()                   # D10: its tasks are not cancelled; each is fenced at its next write
        finally:
            for task in self.tasks.values():
                task.cancel()
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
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
                await self._reattach(snap)
            if not live:
                async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None) as (conn, _):
                    await lifecycle.settle_drain(conn, self.run_id, actor=ORCHESTRATOR)
        elif status in ("planning", "running"):
            if not snap.drain_requested:
                for action in self.worker.program.schedule(snap):
                    await self._apply(snap, action)
        else:                                           # paused, paused_quota, awaiting_gate: M2b-D26, re-attach only
            await self._reattach(snap)
            # D8: release only when not claimable with no task left; a live attempt keeps the run claimable (no re-claim loop)
            return not self.tasks and not any(a.status in lifecycle.LIVE_ATTEMPT for a in snap.attempts)
        return False

    async def _reattach(self, snap: RunSnapshot) -> None:
        """M2b-D26: apply only the program's `StartStep(resume=True)` actions; nothing new starts."""
        for action in self.worker.program.schedule(snap):
            if isinstance(action, StartStep) and action.resume:
                await self._apply(snap, action)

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
        snap = RunSnapshot(
            run_id=self.run_id, project_id=project, tier=tier, title=title, status=status, drain_requested=drain,
            draining_mode=mode, data_policy=policy, engines_profile=profile, engines_snapshot=engines, request=request,
            last_seq=last_seq, driver_epoch=epoch, now=now,
            revision=None if ir is None else PlanRevision.model_validate(ir[0]),
            attempts=tuple(AttemptRow(rev, step, n, st, key, res, ref, tuple(OutputEntry.model_validate(o) for o in outs),
                                      None if err is None else AttemptError.model_validate(err), started, finished)
                           for (rev, step, n, st, key, res, ref, outs, err, started, finished) in attempts),
            attached=frozenset(self.tasks))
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

    async def _apply(self, snap: RunSnapshot, action: Any) -> None:
        if isinstance(action, StartStep):
            await self._start(snap, action)
        elif isinstance(action, CompleteRun) and action.status == "completed":
            async with self.sub._fenced(self.run_id, self.epoch, at="run_status", step_id=None, attempt=None,
                                        fence=_FENCE_RUN) as (conn, (_, status, current)):
                if action.revision == current and status in ("planning", "running"):
                    await lifecycle.set_status(conn, self.run_id, "completed", kind="run.completed", actor=ORCHESTRATOR,
                                               data=RunStatusData(status="completed", reason=action.reason))
        elif isinstance(action, FailRun):
            ends = [a for a in snap.attempts if a.step_id == action.step_id and a.error is not None]
            await self.fail(action.reason, ends[-1].error.message if ends else "", revision=action.revision)
        else:
            raise NotImplementedError(f"M3-7: {getattr(action, 'kind', type(action).__name__)}")

    async def _start(self, snap: RunSnapshot, action: StartStep) -> None:
        plan = snap.revision
        if plan is None or plan.revision != action.revision:
            raise NotImplementedError("M3-7: attempts of another revision")    # B-5
        if next(s for s in plan.steps if s.id == action.step_id).kind == "gate":
            raise NotImplementedError("M3-7: gate-kind steps")
        try:
            ref = await self.sub.start_step(self.run_id, action.revision, action.step_id, action.attempt, action.resource,
                                            action.step_key)
        except RunNotStartable:
            return                                      # dropped until the next wake (M3a-D47)
        if ref not in self.tasks:
            task = asyncio.create_task(self._attempt(snap, plan, action, ref), name=f"attempt {ref}")
            task.add_done_callback(lambda _: self.wake.set())
            self.tasks[ref] = task

    async def _attempt(self, snap: RunSnapshot, plan: PlanRevision, action: StartStep, ref: str) -> None:
        """The attempt task (§6.7): a slot, the program's step, the fenced finish."""
        try:
            slot = await self._slot(action, ref, fresh=not action.resume)
            try:
                try:
                    result = await self.worker.program.run_step(_Context(self, snap, plan, action, ref))
                except (StepCancelled, Fenced, LeaseLost, WorkerStopping, psycopg.OperationalError):
                    raise
                except Exception as exc:
                    failure = "budget" if isinstance(exc, BudgetExceeded) else "error"
                    result = StepResult("failed", error=AttemptError(failure=failure, message=_failure(exc)["message"]))
                await self._finish(action, result)
            finally:
                await self.sub.release_slot(self.run_id, action.resource, slot)
                self.worker.slot_freed(action.resource)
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
        """§6.3: a slot of the attempt's class on the run's session; step.queued (global_slot) once per wait."""
        where = {"step_id": action.step_id, "attempt": action.attempt}
        data = {"revision": action.revision, "attempt": action.attempt, "resource": action.resource}
        while True:
            if self.sub.stopping:
                raise WorkerStopping()
            slot = await self.sub.try_slot(self.run_id, action.resource)
            if slot is not None:
                try:
                    async with self.sub._fenced(self.run_id, self.epoch, at="slot", **where) as (conn, _):
                        if await self._slot_event(conn, action) == "step.queued":
                            await self.sub._append(conn, self.run_id, "step.slot_acquired", data, **where)
                except BaseException:
                    await self.sub.release_slot(self.run_id, action.resource, slot)   # a session lock outlives a rollback
                    raise
                return slot
            async with self.sub._fenced(self.run_id, self.epoch, at="slot", fence=_FENCE_START,
                                        **where) as (conn, (_, _status, drain_requested)):
                row = await (await conn.execute(_ATTEMPT, (self.run_id, action.revision, action.step_id,
                                                           action.attempt))).fetchone()
                if row is None or row[1] == "cancelled":
                    raise StepCancelled(ref)
                if await self._slot_event(conn, action) != "step.queued":
                    await self.sub._append(conn, self.run_id, "step.queued", {**data, "reason": "global_slot"}, **where)
            if drain_requested and fresh:               # L-31: a new start under a drain ends drained; a re-drive waits on
                await self.sub.cancel_step(ref, "drained")
                raise StepCancelled(ref)
            await self.worker.wait_slot(action.resource)

    async def _slot_event(self, conn: AsyncConnection, action: StartStep) -> str | None:
        row = await (await conn.execute(_SLOT_EVENT, (self.run_id, action.step_id, action.attempt))).fetchone()
        return None if row is None else row[0]


class Worker:
    """One per process (§6.6): listens, claims, drives, probes; see the module docstring."""

    def __init__(self, substrate: ReconcilerSubstrate, program: RunProgram, *, ledger: PgLedger,
                 claim_poll_s: float = CLAIM_POLL_S, drive_poll_s: float = DRIVE_POLL_S, probe_s: float = PROBE_S,
                 retry_s: float = PROBE_RETRY_S, die: Callable[[int], NoReturn] = os._exit) -> None:
        self.substrate, self.program, self.ledger = substrate, program, ledger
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
