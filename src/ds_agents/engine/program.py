"""The program seam between the reconciler's driver and what it runs (docs/contracts/M2b.md §7; M2b-D11).

Contract:
- Types only, no logic. The driver (`substrate_reconciler.py`, M2-4) loads a `RunSnapshot` in one read transaction (database
  clock), asks a `RunProgram` for the run's bootstrap revision (a `created` run with no approved revision), for the `Action`
  values to apply (M3a `engine/actions.py`; M2b applies `StartStep`, `CompleteRun` and `FailRun`), and runs each attempt with
  `run_step` over a `StepContext` that M2-4 implements.
- A `StepResult.finish` runs inside the driver's fenced finish transaction, after `step.<end>` was appended (its seq is the int):
  everything an attempt writes besides its calls goes there (M2b-D14). A `StepResult(status="cancelled")` is finished like
  `cancel_step`, with `step.cancelled` and its error.
- M2-5's T0 `IntakeProgram` (`agents/intake.py`) is the first program; M3-7 swaps it for `schedule()` over `RunState`.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.budget.pg_ledger import PgLedger
    from ds_agents.engine.actions import Action
    from ds_agents.engine.substrate import CallHooks, CallSpec
    from ds_agents.events.models import AttemptError, OutputEntry
    from ds_agents.plan.ir import Json, PlanRevision, ResourceClass, Step

__all__ = ["AttemptRow", "Bootstrap", "RunProgram", "RunSnapshot", "StepContext", "StepResult"]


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
