"""The data of the event kinds M1 emits (docs/contracts/M1.md §8.3): one frozen pydantic model per kind, ``extra="forbid"``.

Contract:
- ``EVENT_MODELS`` maps a kind to its model. Each model's JSON Schema is
  ``contracts/schemas/event_<kind with "." as "_">.v1.json`` (ADR-0007; the test regenerates them and compares bytes). The
  other kinds get their models from the milestone that first emits them, which adds them here and to the map.
- The shapes are the ones the emitters write, and a test runs the emitters and validates what they appended:
  ``artifact.registered`` (M1-3), ``budget.reserved`` and ``budget.warning_80`` (M1-4; decimal quantities are fixed-point
  strings), ``step.started``, ``run.fenced`` and ``call.reissued_uncommitted`` (M1-7) and ``llm.call`` (``events.calls``).
- ``run.fenced``: ``epoch`` is null for a run the instance never claimed (§9.4), ``call_key`` for ``at == "start_step"``.
- ``llm.call`` is ``CallRecord.model_dump()`` plus ``call_key`` and ``issue``; a field the record has with a default has one here,
  so an event written before a field was added still validates. A test keeps the two field lists equal. An event whose data was
  offloaded (``{"$blob", "bytes", "keys"}``, §8.2) is validated after its blob is read back.
- M2b (docs/contracts/M2b.md §4) adds the kinds it first emits: ``step.queued``, ``step.slot_acquired``, ``run.claimed``,
  ``step.completed`` / ``step.failed`` / ``step.cancelled`` (one ``StepEnded``), ``run.planned``, ``run.classified`` (M3a's
  ``Classification``) and ``service.degraded``; ``RunFenced.at`` gains ``load``, ``slot``, ``step_status`` and ``run_status``.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import Field

from ds_agents.engine.state import Failure
from ds_agents.plan.ir import (
    ALIAS,
    ArtifactKind,
    Frozen,
    Json,
    NameStr,
    NonNegFloat,
    NonNegInt,
    PosInt,
    ResourceClass,
    Sha256Str,
)
from ds_agents.plan.selection import Classification

__all__ = [
    "EVENT_MODELS", "ArtifactRegistered", "AttemptError", "BudgetReserved", "BudgetWarning80", "CallReissuedUncommitted",
    "LlmCall", "OutputEntry", "RunClaimed", "RunFenced", "RunPlanned", "ServiceDegraded", "StepEnded", "StepQueued",
    "StepSlotAcquired", "StepStarted"]

AliasStr = Annotated[str, Field(pattern=ALIAS)]
DecimalStr = Annotated[str, Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")]          # a fixed-point quantity, never 1E-8
LedgerKindStr = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class ArtifactRegistered(Frozen):
    alias: AliasStr
    sha256: Sha256Str
    kind: ArtifactKind
    size: NonNegInt
    revision: NonNegInt
    attempt: NonNegInt
    previous_sha256: Sha256Str | None


class BudgetReserved(Frozen):
    call_key: Sha256Str
    issue: PosInt
    kind: LedgerKindStr
    qty: DecimalStr
    used: DecimalStr
    cap: DecimalStr


class BudgetWarning80(Frozen):
    kind: LedgerKindStr
    scope: Literal["step", "run", "day", "month"]
    used: DecimalStr
    cap: DecimalStr


class StepStarted(Frozen):
    revision: PosInt
    attempt: PosInt
    resource: ResourceClass


class RunFenced(Frozen):
    epoch: NonNegInt | None
    current_epoch: NonNegInt
    worker: Annotated[str, Field(min_length=1)]
    at: Literal["start_step", "issue", "commit", "error", "load", "slot", "step_status", "run_status"]   # M2b adds the last four
    call_key: Sha256Str | None


class CallReissuedUncommitted(Frozen):
    call_key: Sha256Str
    prior_epoch: NonNegInt
    prior_issue: PosInt
    issue: PosInt


class LlmCall(Frozen):
    role: str
    tier: str
    profile: str
    provider: str
    requested_model: str
    served_model: str
    routed_via: str
    attempt: PosInt = 1
    fallback_rank: NonNegInt = 0
    ok: bool = True
    error: str = ""
    latency_ms: NonNegInt = 0
    prompt_tokens: NonNegInt = 0
    completion_tokens: NonNegInt = 0
    reasoning_tokens: NonNegInt = 0
    cache_read_tokens: NonNegInt = 0
    cache_write_tokens: NonNegInt = 0
    usd: NonNegFloat = 0.0
    finish_reason: str = ""
    json_mode: bool = False
    retry_reason: str = ""
    item: str = ""
    run_id: str = ""
    step_id: str = ""
    started_at: str = ""
    extra: dict[str, Json] = Field(default_factory=dict)
    call_key: Sha256Str
    issue: PosInt


# --- M2b (docs/contracts/M2b.md §4) ---------------------------------------------------------------------------------------------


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


class OutputEntry(Frozen):           # also the shape of core.step_attempts.outputs (M1 DDL comment)
    name: NameStr
    alias: AliasStr
    sha256: Sha256Str


class StepEnded(Frozen):             # step.completed, step.failed, step.cancelled
    revision: PosInt
    attempt: PosInt
    resource: ResourceClass
    duration_ms: NonNegInt | None    # finished_at - started_at, database clock
    outputs: tuple[OutputEntry, ...] = ()   # step.completed only
    error: AttemptError | None = None       # step.failed and step.cancelled only


class RunPlanned(Frozen):            # run.planned
    revision: PosInt
    digest: Sha256Str
    diff_summary: str = ""
    reason: str


class ServiceDegraded(Frozen):       # service.degraded (a run event)
    service: NameStr                 # "noetrix" in M2b
    reason: Annotated[str, Field(max_length=300)]


EVENT_MODELS: Mapping[str, type[Frozen]] = {
    "artifact.registered": ArtifactRegistered,
    "budget.reserved": BudgetReserved,
    "budget.warning_80": BudgetWarning80,
    "step.started": StepStarted,
    "run.fenced": RunFenced,
    "call.reissued_uncommitted": CallReissuedUncommitted,
    "llm.call": LlmCall,
    "step.queued": StepQueued,
    "step.slot_acquired": StepSlotAcquired,
    "run.claimed": RunClaimed,
    "step.completed": StepEnded,
    "step.failed": StepEnded,
    "step.cancelled": StepEnded,
    "run.planned": RunPlanned,
    "run.classified": Classification,
    "service.degraded": ServiceDegraded,
}
