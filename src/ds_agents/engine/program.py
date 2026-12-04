"""The program seam between the reconciler's driver and what it runs (docs/contracts/M2b.md §7; M2b-D11).

Contract:
- Types only, no logic. The driver (`substrate_reconciler.py`, M2-4) loads a `RunSnapshot` in one read transaction (database
  clock), asks a `RunProgram` for the run's bootstrap revision (a `created` run with no approved revision), for the `Action`
  values to apply (M3a `engine/actions.py`; M2b applies `StartStep`, `CompleteRun` and `FailRun`), and runs each attempt with
  `run_step` over a `StepContext` that M2-4 implements.
- A `StepResult.finish` runs inside the driver's fenced finish transaction, after `step.<end>` was appended (its seq is the int):
  everything an attempt writes besides its calls goes there (M2b-D14). A `StepResult(status="cancelled")` is finished like
  `cancel_step`, with `step.cancelled` and its error.
- M3b (docs/contracts/M3b.md section 4) adds the seam types `GateRequest`, `QuestionItem`, `QuestionBatch`, `QuestionAnswer`
  and `ExternalWrite`, and four `StepContext` methods: `gate`, `questions`, `external_write` and `call_seconds`.
- M2-5's T0 `IntakeProgram` (`agents/intake.py`) is the first program; M3-7 swaps it for `schedule()` over `RunState`.
- M7 Revision 14 §32.2 (ADR-0018 1.1): `QuestionItem.ask` records what a question asks, resolved once when it is created and
  stored in `core.questions.ask`: a `ParamAsk` (a cookbook parameter, copied from the catalogue as it was then), a
  `StepFailedAsk` (a step whose retries ran out), or None (any other ask, shown by its text as before). `QuestionAsk` is their
  union discriminated on `kind`; `contracts/schemas/question_ask.v1.json` is its JSON Schema. Display only: no answer, command
  or replay reads it.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import Field

from ds_agents.engine.state import Failure
from ds_agents.plan.ir import CookbookIdStr, Frozen, NameStr, SemverStr, Sha256Str, StepIdStr

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.budget.pg_ledger import PgLedger
    from ds_agents.engine.actions import Action
    from ds_agents.engine.gates import GatePayload
    from ds_agents.engine.substrate import CallHooks, CallSpec
    from ds_agents.events.models import AttemptError, OutputEntry
    from ds_agents.plan.ir import GateDecision, GateKind, Json, PlanRevision, ResourceClass, Step

__all__ = ["AttemptRow", "Bootstrap", "Explain", "ExternalWrite", "GateRequest", "ParamAsk", "QuestionAnswer", "QuestionAsk",
           "QuestionBatch", "QuestionItem", "RunProgram", "RunSnapshot", "StepContext", "StepFailedAsk", "StepResult"]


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


@dataclass(frozen=True)
class GateRequest:                      # an in-step gate, or a gate-kind step's ask
    gate_id: str                        # M3b section 8.1
    gate_kind: GateKind
    payload: GatePayload                # engine/gates.py
    default_action: Literal["approve", "reject", "choose_default"]
    timeout_s: int | None               # None: no deadline


class Explain(Frozen):                       # M5a Revision 21's ExplainSpec, copied as stored
    plain: Annotated[str, Field(min_length=1, max_length=400)]
    technical: Annotated[str, Field(min_length=1, max_length=600)]


class ParamAsk(Frozen):
    kind: Literal["param"] = "param"
    cookbook: CookbookIdStr                  # the cookbook as it was in the catalogue when the question was created
    version: SemverStr
    cookbook_digest: Sha256Str               # LoadedCookbook.digest
    param: NameStr
    type: str                                # the ParamSpec type, as written
    min: float | None = None
    max: float | None = None
    values: tuple[str, ...] = ()             # enum values in spec order; ("true", "false") for bool
    value_labels: dict[str, str] = {}        # enum: the spec's value_labels; bool: {"true": "Yes", "false": "No"}
    label: str | None = None                 # ParamSpec.label; None for a draft without one
    explain: Explain | None = None           # ParamSpec.explain; None for a draft without one


class StepFailedAsk(Frozen):
    kind: Literal["step_failed"] = "step_failed"
    step_id: StepIdStr
    step_title: str                          # plan Step.title
    failure: Failure                         # engine/state.py
    short_of: tuple[Literal["llm_usd", "tool_calls", "sandbox_seconds"], ...] = ()   # a budget left-out's kinds, else ()


QuestionAsk = Annotated[ParamAsk | StepFailedAsk, Field(discriminator="kind")]


@dataclass(frozen=True)
class QuestionItem:                          # M7 §32.2: `ask` added last, so every positional caller still works
    question_id: str
    text: str
    options: tuple[str, ...] = ()       # empty: free text, by a reply to the card
    default_option: str | None = None
    consequence: str = ""
    ask: ParamAsk | StepFailedAsk | None = None


@dataclass(frozen=True)
class QuestionBatch:
    batch_id: str
    items: tuple[QuestionItem, ...]     # 1 or more
    timeout_s: int                      # setting questions.timeout_s, or the ask's


@dataclass(frozen=True)
class QuestionAnswer:
    question_id: str
    status: Literal["answered", "defaulted"]
    option: str | None
    value: Json = None


@dataclass(frozen=True)
class ExternalWrite:                    # L3 or L4; never through durable_call
    call_key: str                       # the slot's CallSpec.call_key: the dedupe_key of the row it inserts, or of its copy
    kind: str                           # the outbox kind (publish, sql.write, ...)
    side_effect: Literal["L3", "L4"]
    gate_id: str                        # L3: the before-gate; L4: the in-step confirm_l4 (outbox_l3_needs_gate)
    payload: Json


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
    async def gate(self, request: GateRequest) -> GateDecision: ...                  # M3b section 4, steps 1-5
    async def questions(self, batch: QuestionBatch) -> tuple[QuestionAnswer, ...]: ...
    async def external_write(self, write: ExternalWrite) -> Json: ...                # L3/L4 through the outbox, at most once
    async def call_seconds(self, before_call_seq: int) -> float: ...   # journal time of earlier calls


class RunProgram(Protocol):
    async def bootstrap(self, run: RunSnapshot, blobs: BlobStore) -> Bootstrap: ...
    def schedule(self, run: RunSnapshot) -> tuple[Action, ...]: ...         # pure; Action from engine/actions.py (M3a)
    async def run_step(self, ctx: StepContext) -> StepResult: ...
