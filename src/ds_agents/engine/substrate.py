"""The run substrate's protocol and types (docs/contracts/M1.md §9.1; M1-D17, M1-D27, M1-D32, M1-D35).

Contract:
- `CallSpec` is one durable call: who makes it (run, revision, step, attempt, the step's own deterministic `call_seq`, the step
  key), what it is (`kind`, `name`), its side-effect level and its request. Only L0-L2 validate: an `issued` call is re-issued
  after a crash, so L3 and L4 writes go through the outbox (M2), at most once (M1-D27). `call_key` is `canonical.call_key`
  (ADR-0011: the run id is part of it); a spec whose key cannot be made does not validate either.
- `RunSubstrate` is what the scheduler and the step runtime drive; every method is async. `durable_call` runs the phases of §9.2
  around an async thunk; `start_step` takes the step key the scheduler computed and inserts a new attempt only while the run's
  status is in `STARTABLE` and no drain is requested. Its keyword-only `status` (`running` or `waiting_gate`, default `running`)
  is the new attempt's, so a gate-kind step's attempt is inserted `waiting_gate` in one transaction (M1-D35). An existing attempt
  is returned unchanged whatever `status` says; any other value raises `ValueError` before anything is read.
- `CallHooks` run inside `durable_call`'s phase transactions, on the phase's connection (None in the fake); a hook that raises
  rolls its phase back and its error propagates.
- Every failure is a typed `SubstrateError` that carries the fields its docstring names.

Implementations: `substrate_fake.FakeSubstrate` (in memory) and `substrate_reconciler.ReconcilerSubstrate` (PostgreSQL)."""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, get_args

from ds_agents.plan.canonical import call_key as _call_key
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.plan.ir import GateDecision, Json, ResourceClass

CallKind = Literal["llm", "tool", "sandbox", "knowledge"]

STARTABLE = frozenset({"planning", "running"})  # run statuses in which start_step inserts a new attempt (M2a §5.3)

_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")  # jsonb refuses U+0000 and lone surrogates (M1-D41)


def _failure(exc: BaseException) -> dict[str, str]:
    """The failure (c') records: the type and the scrubbed message, each unstorable character as U+FFFD, cut to 500 (§9.2)."""
    return {"type": type(exc).__name__, "message": _UNSTORABLE.sub("�", scrub_text(str(exc)))[:500]}


@dataclass(frozen=True)
class CallSpec:
    run_id: str
    revision: int
    step_id: str
    attempt: int
    call_seq: int                              # >= 1: the step's own deterministic counter
    step_key: str                              # SHA256 (§2.5)
    kind: CallKind
    name: str                                  # role id (llm) or TOOL_NAME
    side_effect: Literal["L0", "L1", "L2"]     # never L3/L4: those go through the outbox (M2), at most once (M1-D27)
    request: Json                              # jcs(scrub(request)) goes to the CAS; its sha256 is core.journal.request_sha256
    retryable: tuple[type[Exception], ...] = ()   # failures after which the call may be issued again without the event

    def __post_init__(self) -> None:
        if self.side_effect not in ("L0", "L1", "L2"):
            raise ValueError(f"side effect {self.side_effect!r}: durable_call runs L0-L2 only; L3 and L4 writes go through the "
                             "outbox, at most once (M1-D27)")
        if self.kind not in get_args(CallKind):
            raise ValueError(f"call kind {self.kind!r} is not one of {get_args(CallKind)}")
        self.call_key  # noqa: B018 - raises ValueError for a bad run id, step key, attempt or call_seq

    @property
    def call_key(self) -> str:
        return _call_key(run_id=self.run_id, step_key=self.step_key, attempt=self.attempt, call_seq=self.call_seq)


class SubstrateError(RuntimeError):
    """Base of the substrate's errors."""


class Fenced(SubstrateError):
    """The run is driven at another epoch (ADR-0001 item 2): `run_id`, `epoch` (ours, or None if never claimed), `current`
    (the run's driver_epoch, None when the run has no row)."""

    def __init__(self, run_id: str, epoch: int | None, current: int | None) -> None:
        super().__init__(f"run {run_id} is driven at epoch {current}, not at ours ({epoch})")
        self.run_id, self.epoch, self.current = run_id, epoch, current


class LeaseUnavailable(SubstrateError):
    """`run_id`: another session holds the run lease."""

    def __init__(self, run_id: str) -> None:
        super().__init__(f"another session holds the lease of run {run_id}")
        self.run_id = run_id


class JournalDivergence(SubstrateError):
    """`call_key`: the journal recorded a request with sha256 `recorded`; the call now asks with `requested`."""

    def __init__(self, call_key: str, recorded: str, requested: str) -> None:
        super().__init__(f"call {call_key} was recorded with request {recorded}, not {requested}")
        self.call_key, self.recorded, self.requested = call_key, recorded, requested


class RecordedCallError(SubstrateError):
    """`call_key`, `error` {type, message}: the call's recorded outcome is a failure, so it is not issued again."""

    def __init__(self, call_key: str, error: Mapping[str, str]) -> None:
        super().__init__(f"call {call_key} is recorded as failed: {error['type']}: {error['message']}")
        self.call_key, self.error = call_key, dict(error)


class CallInFlight(SubstrateError):
    """`call_key`: already being issued in this process."""

    def __init__(self, call_key: str) -> None:
        super().__init__(f"call {call_key} is already being issued in this process")
        self.call_key = call_key


class StepCancelled(SubstrateError):
    """`substrate_ref`: the attempt was cancelled."""

    def __init__(self, substrate_ref: str) -> None:
        super().__init__(f"attempt {substrate_ref} is cancelled")
        self.substrate_ref = substrate_ref


class StepAlreadyLive(SubstrateError):
    """`run_id`, `step_id`: another attempt of the step is live (step_one_live)."""

    def __init__(self, run_id: str, step_id: str) -> None:
        super().__init__(f"another attempt of step {step_id} of run {run_id} is live")
        self.run_id, self.step_id = run_id, step_id


class RunNotStartable(SubstrateError):
    """`run_id`, `status`: a new attempt of a run whose status is not in STARTABLE, or that drains (§9.4)."""

    def __init__(self, run_id: str, status: str) -> None:
        super().__init__(f"run {run_id} cannot start a new attempt: it is {status!r} or draining")
        self.run_id, self.status = run_id, status


class SchemaNotReady(SubstrateError):
    """`missing`: the migration versions core.schema_migrations lacks."""

    def __init__(self, missing: tuple[int, ...]) -> None:
        super().__init__(f"the database lacks migrations {', '.join(f'{v:04d}' for v in missing)}: run `dsa db migrate`")
        self.missing = missing


class CallHooks(Protocol):                     # each runs inside the phase's fenced transaction, on its connection
    async def on_issue(self, conn: AsyncConnection | None, spec: CallSpec, issue: int) -> None: ...
    async def on_reissue(self, conn: AsyncConnection | None, spec: CallSpec, prior_issue: int, uncommitted: bool) -> None: ...
    async def on_commit(self, conn: AsyncConnection | None, spec: CallSpec, issue: int, result: Json) -> None: ...
    async def on_error(self, conn: AsyncConnection | None, spec: CallSpec, issue: int, exc: Exception) -> None: ...
    # conn is None in FakeSubstrate; a hook that raises rolls its phase back and the error propagates


class RunSubstrate(Protocol):
    async def launch(self) -> None: ...
    async def start_step(self, run_id: str, revision: int, step_id: str, attempt: int, resource: ResourceClass,
                         step_key: str, *, status: Literal["running", "waiting_gate"] = "running") -> str: ...
                                                     # -> substrate_ref (§2.5); status: a new attempt's (M1-D35)
    async def cancel_step(self, substrate_ref: str, reason: str) -> None: ...
    async def wait_gate(self, gate_id: str, timeout_s: int) -> GateDecision: ...
    async def signal_gate(self, gate_id: str, decision: GateDecision) -> None: ...
    async def reconcile(self, run_id: str) -> None: ...
    async def durable_call(self, spec: CallSpec, thunk: Callable[[], Awaitable[Json]], *,
                           hooks: CallHooks | None = None) -> Json: ...
