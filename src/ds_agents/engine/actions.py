"""The scheduler's actions (docs/contracts/M3a.md section 6.2; M3a-D28).

Contract:
- `Action` is the union `schedule()` returns, discriminated by `kind`; every member is `Frozen`. Section 6.5 says how M3-7 (with
  M3-6 for gates and questions) applies each one and which event it appends; `state.apply_action` is the reference bookkeeping.
- `MarkSucceeded`, `MarkSkipped` and `MarkDegraded` always carry `attempt=next(S)`: each is a new row. A resume `StartStep`
  re-attaches a task to an existing live attempt of any revision and adds no row: its revision, attempt, resource and step key
  are the attempt's own, with `inputs=()` and `image=None`.
- `AskOwner` carries what its question's `StepFailedAsk` needs (M7 Revision 14 §32.2): the plan step's `step_title` and, for a
  budget left-out, the budget kinds it is `short_of`. Its `prompt` stays the stored question text.
- `action.v1.json` is `TypeAdapter(Action).json_schema()`. M3b names its step-runtime protocol types `Act`, `Submit` and
  `TurnAction`, never `Action`.

Pure: models only."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ds_agents.plan.ir import Frozen, GateKind, ResourceClass

from .state import Failure, OutputRef


class StartStep(Frozen):
    kind: Literal["start_step"] = "start_step"
    step_id: str
    revision: int
    attempt: int
    resource: ResourceClass
    step_key: str                      # canonical.step_key(plan=, step_id=, inputs=, image=)
    inputs: tuple[tuple[str, str], ...]   # (input name, sha256) the key covers, sorted by name; () when resume
    image: str | None                  # IMAGE_DIGEST (step_image); None when resume
    resume: bool = False               # re-attach a task to an existing live attempt of any revision; no new row
    fresh_context: bool = True
    larger_profile: bool = False       # an "oom" retry with larger_profile_on_oom


class CancelAttempt(Frozen):
    kind: Literal["cancel_attempt"] = "cancel_attempt"
    step_id: str
    revision: int
    attempt: int
    reason: Literal["superseded", "drained", "run_failed"]


class OpenGate(Frozen):
    kind: Literal["open_gate"] = "open_gate"
    gate_id: str                       # gate_id(run_id, slot)
    gate_kind: GateKind                # the GateSpec kind, or "report"
    step_id: str | None                # None for the report gate
    revision: int
    attempt: int | None                # after-gates only
    when: Literal["before", "after", "run"]
    default_action: Literal["approve", "reject"]
    timeout_s: int | None              # None: never expires
    prompt: str


class ExpireGate(Frozen):
    kind: Literal["expire_gate"] = "expire_gate"
    gate_id: str
    action: Literal["approve", "reject"]


class MarkSucceeded(Frozen):          # memo carry-over: a replan or a fork reuse
    kind: Literal["mark_succeeded"] = "mark_succeeded"
    step_id: str
    revision: int
    attempt: int
    resource: ResourceClass
    step_key: str
    source_ref: str
    outputs: tuple[OutputRef, ...]


class MarkSkipped(Frozen):
    kind: Literal["mark_skipped"] = "mark_skipped"
    step_id: str
    revision: int
    attempt: int
    resource: ResourceClass
    step_key: str                      # skip_key(run_id, revision, step_id)
    reason: str                        # "when_false" | "upstream_skipped:<step>" | "exhausted:<failure>" | "owner:skip"


class MarkDegraded(Frozen):
    kind: Literal["mark_degraded"] = "mark_degraded"
    step_id: str
    revision: int
    attempt: int
    resource: ResourceClass
    step_key: str
    failed_attempt: int | None         # None when the step never started (budget)
    degradation: str                   # NAME from on_exhausted "degrade:<name>"


class ReplanFailure(Frozen):
    step_id: str
    attempt: int                       # the failed one, or next(S) for a budget left-out
    failure: Failure


class RequestReplan(Frozen):
    kind: Literal["request_replan"] = "request_replan"
    revision: int
    failures: Annotated[tuple[ReplanFailure, ...], Field(min_length=1)]   # sorted by (plan order, attempt)


class AskOwner(Frozen):
    kind: Literal["ask_owner"] = "ask_owner"
    question_id: str                   # question_id(run_id, slot)
    step_id: str
    revision: int
    attempt: int                       # the failed attempt, or next(S) for a budget left-out
    failure: Failure
    prompt: str                        # f"Step {step_id} failed ({failure}). Retry, skip or abort?"; a budget left-out (M5b R15):
    # f"Step {step_id} failed ({latest failure}), and a retry needs more {kinds} than the run has left. Retry, skip or abort?",
    # or f"Step {step_id} cannot start: it needs more {kinds} than the run has left. Retry, skip or abort?"
    options: tuple[Literal["retry", "skip", "abort"], ...] = ("retry", "skip", "abort")
    default: Literal["abort"] = "abort"
    step_title: str                    # the plan's Step.title (M7 §32.2)
    short_of: tuple[str, ...] = ()     # a budget left-out's kinds, in BUDGET_KINDS order; else ()


class LockPreregistration(Frozen):
    kind: Literal["lock_preregistration"] = "lock_preregistration"
    revision: int
    step_id: str                       # the lock step


class ReadyStep(Frozen):              # ready but held back by capacity or budget: the source of step.ready
    kind: Literal["ready_step"] = "ready_step"
    step_id: str
    revision: int
    attempt: int


class CompleteRun(Frozen):
    kind: Literal["complete_run"] = "complete_run"
    revision: int
    status: Literal["completed", "cancelled"]
    resumable: bool = False
    reason: str


class FailRun(Frozen):
    kind: Literal["fail_run"] = "fail_run"
    revision: int
    reason: str                        # "abort:<S>:<failure>" | "owner_abort:<S>" | "missing_output:<D>.<o>" |
                                       # "lock_failed:<S>:<detail>" | "lock_deviation:<S>" | "no_capacity:<class>" |
                                       # "stalled:<steps>"
    step_id: str | None = None


Action = Annotated[StartStep | CancelAttempt | OpenGate | ExpireGate | MarkSucceeded | MarkSkipped | MarkDegraded
                   | RequestReplan | AskOwner | LockPreregistration | ReadyStep | CompleteRun | FailRun,
                   Field(discriminator="kind")]
