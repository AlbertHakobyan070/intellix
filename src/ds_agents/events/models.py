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
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import Field

from ds_agents.plan.ir import (
    ALIAS,
    ArtifactKind,
    Frozen,
    Json,
    NonNegFloat,
    NonNegInt,
    PosInt,
    ResourceClass,
    Sha256Str,
)

__all__ = [
    "EVENT_MODELS", "ArtifactRegistered", "BudgetReserved", "BudgetWarning80", "CallReissuedUncommitted", "LlmCall", "RunFenced",
    "StepStarted"]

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
    at: Literal["start_step", "issue", "commit", "error"]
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


EVENT_MODELS: Mapping[str, type[Frozen]] = {
    "artifact.registered": ArtifactRegistered,
    "budget.reserved": BudgetReserved,
    "budget.warning_80": BudgetWarning80,
    "step.started": StepStarted,
    "run.fenced": RunFenced,
    "call.reissued_uncommitted": CallReissuedUncommitted,
    "llm.call": LlmCall,
}
