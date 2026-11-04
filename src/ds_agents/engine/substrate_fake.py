"""FakeSubstrate: the run substrate in memory, one process (docs/contracts/M1.md §9.3). M3's scheduler and step-runtime tests
run on it.

Contract:
- `durable_call` has the semantics of §9.2 without a database: the journal is a dict keyed by call key whose rows keep their CAS
  bodies (`jcs(scrub(...))`), errors are scrubbed, issues are counted, a different request diverges, `ok` and `error` are
  replayed, `retryable` is issued again silently and a lost `issued` one with `call.reissued_uncommitted`; hooks get
  `conn=None`. Each phase applies its changes only after its hooks returned, so a raising hook leaves nothing of its phase.
  There is no fence: one fake is one driver.
- `start_step` checks `status` first (`running` or `waiting_gate`; any other value raises `ValueError` before anything is read)
  and is idempotent per substrate ref: an existing attempt is returned whatever `status` says. A new attempt takes `status`
  (M1-D35) and needs the run (set with `set_run`; a run never set is `running` without a drain) in `STARTABLE` and not draining
  (`RunNotStartable`), and no other live (`running` or `waiting_gate`) attempt of the step (`StepAlreadyLive`, as `step_one_live`
  counts them); it appends `step.started`. `cancel_step` marks the attempt cancelled.
- `wait_gate` returns the decision given to `signal_gate`, or after `timeout_s` (the injectable `sleep`) the gate's default as a
  `GateDecision` with `decided_by="timeout"` (`choose_default` is `choose` with the default option); a gate is decided once.
  `reconcile` records the call.
- Test helpers, not part of the protocol: `set_run`, `open_gate`, `crash()` and the read-only views `journal`, `events` (a list
  of `(kind, data)`), `started` (substrate refs in start order) and `reconciled`. `crash()` loses every issue in flight: its task
  is cancelled, its row stays `issued`, and the next issue belongs to a new driver (the epoch, which starts at 1, goes up by
  one). Call it from another task, or from a thunk or hook of a call that runs in a task of its own (a step attempt's task):
  the cancelled task is that call's.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from ds_agents.engine.substrate import (
    STARTABLE,
    CallHooks,
    CallInFlight,
    CallSpec,
    JournalDivergence,
    RecordedCallError,
    RunNotStartable,
    StepAlreadyLive,
    StepCancelled,
    SubstrateError,
)
from ds_agents.plan.canonical import jcs, substrate_ref
from ds_agents.plan.ir import GateDecision
from ds_agents.redact import scrub, scrub_text

if TYPE_CHECKING:
    from ds_agents.plan.ir import GateKind, Json, ResourceClass


@dataclass(frozen=True)
class FakeJournalRow:
    """One core.journal row as the fake keeps it, with its CAS bodies."""

    status: Literal["issued", "ok", "error", "retryable"]
    request_sha256: str
    request: bytes                             # jcs(scrub(spec.request))
    issue_count: int
    epoch: int                                 # the fake's epoch at the latest issue
    response: bytes | None = None              # jcs(scrub(result)), once ok
    error: Mapping[str, str] | None = None     # {type, message} of the latest issue's failure


_LIVE = ("running", "waiting_gate")              # the statuses a new attempt may take; step_one_live counts them as live


@dataclass
class _Attempt:
    run_id: str
    step_id: str
    status: Literal["running", "waiting_gate", "cancelled"]


@dataclass
class _Gate:
    default_action: Literal["approve", "reject", "choose_default"]
    payload_sha256: str
    default_option: str | None
    kind: GateKind
    decision: GateDecision | None = None
    decided: asyncio.Event = field(default_factory=asyncio.Event)


class FakeSubstrate:
    def __init__(self, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self._sleep = sleep
        self._epoch = 1
        self._runs: dict[str, tuple[str, bool]] = {}
        self._attempts: dict[str, _Attempt] = {}
        self._journal: dict[str, FakeJournalRow] = {}
        self._events: list[tuple[str, dict]] = []
        self._gates: dict[str, _Gate] = {}
        self._in_flight: dict[str, asyncio.Task] = {}
        self._reconciled: list[str] = []

    # --- test helpers and views -------------------------------------------------------------------------------------------------

    def set_run(self, run_id: str, *, status: str, drain_requested: bool = False) -> None:
        self._runs[run_id] = (status, drain_requested)

    def open_gate(self, gate_id: str, *, kind: GateKind, default_action: Literal["approve", "reject", "choose_default"],
                  payload_sha256: str, default_option: str | None = None) -> None:
        self._gates[gate_id] = _Gate(default_action, payload_sha256, default_option, kind)

    def crash(self) -> None:
        for task in self._in_flight.values():
            task.cancel()
        self._in_flight.clear()
        self._epoch += 1

    @property
    def journal(self) -> Mapping[str, FakeJournalRow]:
        return MappingProxyType(self._journal)

    @property
    def events(self) -> list[tuple[str, dict]]:
        return [(kind, dict(data)) for kind, data in self._events]

    @property
    def started(self) -> tuple[str, ...]:
        return tuple(self._attempts)

    @property
    def reconciled(self) -> tuple[str, ...]:
        return tuple(self._reconciled)

    # --- RunSubstrate -----------------------------------------------------------------------------------------------------------

    async def launch(self) -> None:
        pass

    async def start_step(self, run_id: str, revision: int, step_id: str, attempt: int, resource: ResourceClass,
                         step_key: str, *, status: Literal["running", "waiting_gate"] = "running") -> str:
        if status not in _LIVE:
            raise ValueError(f"start_step status {status!r} is not one of {_LIVE}")
        ref = substrate_ref(run_id, revision, step_id, attempt)
        if ref in self._attempts:
            return ref
        run_status, drain_requested = self._runs.get(run_id, ("running", False))
        if run_status not in STARTABLE or drain_requested:
            raise RunNotStartable(run_id, run_status)
        if any(a.run_id == run_id and a.step_id == step_id and a.status in _LIVE for a in self._attempts.values()):
            raise StepAlreadyLive(run_id, step_id)
        self._attempts[ref] = _Attempt(run_id, step_id, status)
        self._events.append(("step.started", {"revision": revision, "attempt": attempt, "resource": resource}))
        return ref

    async def cancel_step(self, substrate_ref: str, reason: str) -> None:
        self._attempts[substrate_ref].status = "cancelled"

    async def wait_gate(self, gate_id: str, timeout_s: int) -> GateDecision:
        gate = self._gates[gate_id]
        if gate.decision is None:
            decided = asyncio.ensure_future(gate.decided.wait())
            timer = asyncio.ensure_future(self._sleep(timeout_s))
            try:
                await asyncio.wait((decided, timer), return_when=asyncio.FIRST_COMPLETED)
            finally:
                decided.cancel()
                timer.cancel()
            if gate.decision is None:
                action = "choose" if gate.default_action == "choose_default" else gate.default_action
                gate.decision = GateDecision(gate_id=gate_id, action=action, decided_by="timeout",
                                             payload_sha256=gate.payload_sha256,
                                             option=gate.default_option if action == "choose" else None)
                gate.decided.set()
        return gate.decision

    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None:
        gate = self._gates[gate_id]
        if gate.decision is not None:
            raise SubstrateError(f"gate {gate_id} is already decided")
        gate.decision = decision
        gate.decided.set()

    async def reconcile(self, run_id: str) -> None:
        self._reconciled.append(run_id)

    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json:
        key = spec.call_key
        if key in self._in_flight:
            raise CallInFlight(key)
        task = asyncio.current_task()
        self._in_flight[key] = task
        try:
            return await self._call(spec, key, thunk, hooks, self._epoch)
        finally:
            if self._in_flight.get(key) is task:      # after a crash() the key may already be a new driver's
                del self._in_flight[key]

    def _live(self, epoch: int) -> None:
        """An issue from before a crash() records nothing: crash() cancelled its task, but when crash() ran in that task (from
        its thunk or a hook) the cancellation arrives only at its next suspension, so it is raised here."""
        if epoch != self._epoch:
            raise asyncio.CancelledError

    async def _call(self, spec: CallSpec, key: str, thunk: Callable[[], Awaitable[Json]], hooks: CallHooks | None,
                    epoch: int) -> Json:
        request = jcs(scrub(spec.request))
        request_sha = hashlib.sha256(request).hexdigest()
        ref = substrate_ref(spec.run_id, spec.revision, spec.step_id, spec.attempt)
        attempt = self._attempts.get(ref)
        if attempt is None:
            raise SubstrateError(f"attempt {ref} does not exist: start_step comes first")
        if attempt.status == "cancelled":
            raise StepCancelled(ref)
        # (a) look the call up and issue it
        row, events = self._journal.get(key), []
        if row is None:
            issue = 1
            if hooks is not None:
                await hooks.on_issue(None, spec, issue)
            row = FakeJournalRow("issued", request_sha, request, issue, epoch)
        elif row.request_sha256 != request_sha:
            raise JournalDivergence(key, row.request_sha256, request_sha)
        elif row.status == "ok":
            return json.loads(row.response)
        elif row.status == "error":
            raise RecordedCallError(key, row.error)
        else:                                          # issued (an earlier issue was lost) or retryable (it failed, settled)
            issue, uncommitted = row.issue_count + 1, row.status == "issued"
            if hooks is not None:
                await hooks.on_reissue(None, spec, row.issue_count, uncommitted)
            self._live(epoch)                          # a crash() inside on_reissue drops the issue before on_issue(n+1)
            if uncommitted:
                events.append(("call.reissued_uncommitted",
                               {"call_key": key, "prior_epoch": row.epoch, "prior_issue": row.issue_count, "issue": issue}))
            if hooks is not None:
                await hooks.on_issue(None, spec, issue)
            row = dataclasses.replace(row, status="issued", issue_count=issue, epoch=epoch, error=None)
        self._live(epoch)
        self._journal[key] = row
        self._events.extend(events)
        # (b) the call itself
        try:
            result = await thunk()
        except Exception as exc:
            # (c') record the failure
            error = {"type": type(exc).__name__, "message": scrub_text(str(exc))[:500]}
            self._live(epoch)
            if hooks is not None:
                await hooks.on_error(None, spec, issue, exc)
            self._live(epoch)
            self._journal[key] = dataclasses.replace(row, status="retryable" if isinstance(exc, spec.retryable) else "error",
                                                     error=error)
            raise
        # (c) record the result
        body = jcs(scrub(result))
        self._live(epoch)
        if hooks is not None:
            await hooks.on_commit(None, spec, issue, json.loads(body))
        self._live(epoch)
        self._journal[key] = dataclasses.replace(row, status="ok", response=body)
        if attempt.status == "cancelled":
            raise StepCancelled(ref)
        return json.loads(body)
