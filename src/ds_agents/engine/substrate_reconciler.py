"""ReconcilerSubstrate: the skeleton of ADR-0001's in-house reconciler (docs/contracts/M1.md §9.4), which M2-4 and M3-7 complete.

Contract:
- `launch()` opens the pool and requires migrations 0001-0005 in core.schema_migrations (`SchemaNotReady` otherwise).
- `claim(run_id) -> int` (not in the protocol; M2-4's worker loop calls it) is ADR-0001 item 1 without the probe loop: a
  dedicated lease connection (keepalives, §5.1) takes `pg_try_advisory_lock(hashtextextended(run_id, 0))` (false ->
  `LeaseUnavailable`), then bumps `core.runs.driver_epoch`, which is kept per run. `release(run_id)` unlocks and forgets it. A run
  this instance never claimed, or released, is fenced (`Fenced` with `epoch=None`).
- The fence (§5.6, M1-D12) opens every transaction here: `SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE`.
  An epoch that is not the caller's rolls the transaction back, appends `run.fenced` in a transaction of its own and raises
  `Fenced`. A call's phases use the epoch held when the call began, so a call issued under an earlier claim is fenced too.
- `start_step`: a `status` other than `running` and `waiting_gate` raises `ValueError` before the transaction. Then one
  transaction whose fence also reads the run's status and drain flag; an existing attempt is returned whatever the run's state
  and whatever `status` says; a new one needs a run status in `STARTABLE` and no drain (`RunNotStartable`), is inserted with the
  given `status` (M1-D35) under the targeted ON CONFLICT and appends `step.started`; a `step_one_live` violation raises
  `StepAlreadyLive`.
- `durable_call` is §9.2 in full: (a) a fenced transaction checks the attempt, looks the call up in core.journal and issues it;
  (b) the thunk runs with no transaction open and no connection held; (c) or (c') a fenced transaction records the outcome.
  Hooks run inside the phase's transaction on its connection. Bodies go to the blob store as `jcs(scrub(...))` (just before
  their phase; the store is idempotent) and error messages are scrubbed (§9.6). A call key in flight in this instance raises
  `CallInFlight`.
- `cancel_step` and `reconcile` raise NotImplementedError (M2-4); `wait_gate` and `signal_gate` too (M3-7).
- `close()` (not in the protocol) closes the lease connections and the pool.

Events go through `core.append_event` (M1-D24), actor `system`, with the data of §8.3; `run.fenced` carries `epoch: null` for a
run this instance does not hold. Timestamps come from the database clock.
"""
from __future__ import annotations

import json
import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect, make_pool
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
)
from ds_agents.plan.canonical import jcs, substrate_ref
from ds_agents.redact import scrub, scrub_text

if TYPE_CHECKING:
    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.plan.ir import GateDecision, Json, ResourceClass

REQUIRED_MIGRATIONS = (1, 2, 3, 4, 5)

_FENCE = "SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE"
_FENCE_START = "SELECT driver_epoch, status, drain_requested FROM core.runs WHERE id = %s FOR NO KEY UPDATE"
_VERSIONS = "SELECT version FROM core.schema_migrations"
_TRY_LOCK = "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))"
_UNLOCK = "SELECT pg_advisory_unlock(hashtextextended(%s, 0))"
_CLAIM = "UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s RETURNING driver_epoch"
_APPEND = ("SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => 'system', p_data => %s, p_step => %s, "
           "p_attempt => %s, p_call_seq => %s, p_level => %s)")
_ATTEMPT = ("SELECT substrate_ref, status FROM core.step_attempts "
            "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s")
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


class _NotOurs(Exception):
    """The fence failed: `current` is the run's driver_epoch (None when the run has no row)."""

    def __init__(self, current: int | None) -> None:
        self.current = current


class ReconcilerSubstrate:
    def __init__(self, conninfo: str, *, blobs: BlobStore, worker: str | None = None, pool_max: int = 5) -> None:
        self._conninfo = conninfo
        self._blobs = blobs
        self.worker = worker if worker is not None else f"worker@{socket.gethostname()}:{os.getpid()}"
        self._pool = make_pool(conninfo, name="dsa-substrate", max_size=pool_max)
        self._leases: dict[str, AsyncConnection] = {}
        self._epochs: dict[str, int] = {}
        self._in_flight: set[str] = set()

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

    async def claim(self, run_id: str) -> int:
        """Take the run lease and bump the driver epoch; -> the epoch this instance drives the run at."""
        lease = await connect(self._conninfo, autocommit=True, application_name="dsa-lease")
        try:
            if not (await (await lease.execute(_TRY_LOCK, (run_id,))).fetchone())[0]:
                raise LeaseUnavailable(run_id)
            row = await (await lease.execute(_CLAIM, (run_id,))).fetchone()
            if row is None:
                raise SubstrateError(f"run {run_id} does not exist")
        except BaseException:
            await lease.close()                         # ends the session, and with it a lock it took
            raise
        self._leases[run_id], self._epochs[run_id] = lease, row[0]
        return row[0]

    async def release(self, run_id: str) -> None:
        """Unlock the run lease and forget the epoch; this instance is fenced from the run afterwards."""
        self._epochs.pop(run_id, None)
        lease = self._leases.pop(run_id, None)
        if lease is not None:
            try:
                await lease.execute(_UNLOCK, (run_id,))
            finally:
                await lease.close()

    async def close(self) -> None:
        leases = list(self._leases.values())
        self._leases.clear()
        self._epochs.clear()
        for lease in leases:
            await lease.close()                         # the server releases a closed session's locks
        await self._pool.close()

    # --- the fence --------------------------------------------------------------------------------------------------------------

    @asynccontextmanager
    async def _fenced(self, run_id: str, epoch: int | None, *, at: str, step_id: str, attempt: int,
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
    async def _append(conn: AsyncConnection, run_id: str, kind: str, data: Mapping[str, Any], *, step_id: str, attempt: int,
                      call_seq: int | None = None, level: str = "info") -> None:
        await conn.execute(_APPEND, (run_id, kind, Jsonb(data), step_id, attempt, call_seq, level))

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
        raise NotImplementedError("M2-4: cancel_step marks the attempt cancelled and preempts it at its next call boundary")

    async def wait_gate(self, gate_id: str, timeout_s: int) -> GateDecision:
        raise NotImplementedError("M3-7: gates are rows with a deadline_at, awaited under NOTIFY gates")

    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None:
        raise NotImplementedError("M3-7: gates are rows with a deadline_at, awaited under NOTIFY gates")

    async def reconcile(self, run_id: str) -> None:
        raise NotImplementedError("M2-4: reconcile loads the run's rows, schedules and applies the actions")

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
            failure = {"type": type(exc).__name__, "message": scrub_text(str(exc))[:500]}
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
