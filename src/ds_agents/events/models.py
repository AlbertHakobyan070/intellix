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
- M3b (docs/contracts/M3b.md §3) adds the gate, question, tool, check, budget, security, step and plan-revision kinds it first
  emits, wave 2's included; ``StepQueued.reason`` gains ``prior_task`` and ``RunFenced.at`` gains ``gate``, ``question``,
  ``outbox`` and ``plan``.
- M4b (docs/contracts/M4b.md §2) adds ``sandbox.queued``, ``.kernel_started``, ``.oom``, ``.timeout``, ``.measurement_invalid``
  and ``.cpu_unattributed``, ``step.progress`` and ``artifact.published``. ``Profile``, ``PrevExecute`` and the ``invalid``
  entries are sandboxd's (``sandboxd.contract``; its ``InvalidEntry`` is the contract's ``InvalidValue``).
- M4b Revision 28: ``service.degraded`` gains optional ``path`` (at most 300 chars, relative to the published folder), set by
  the publisher with ``publish_conflict`` only; emitters that dump the model now write ``path: null``.
- M7 Revision 14 (docs/contracts/M7.md section 32.9; UX-9) adds ``data.rows_viewed`` (``RowsViewed``), written only by the
  database function ``core.record_rows_viewed`` when the api's preview route serves rows.
- M6 (docs/contracts/M6.md §3.6, §9.1; Erratum 3, W0k-b2a): ``OutputEntry`` gains ``producer`` (``engine.state.Producer``,
  re-exported here), additive with a null default that is never serialised, so every recorded event, attempt row and golden is
  byte-equal. The knowledge kinds get their models: ``knowledge.route_decided`` (``RouteDecision`` plus ``bundle_id``),
  ``knowledge.evidence_added``, ``knowledge.conflict`` (one per conflict with the status the bundle holds, once more by the
  owner) and ``knowledge.argus_progress``. They carry ids, counts and codes, never a quote or a page's text; ``sub_question``
  is the sub-question's id.
- M8 (docs/contracts/M8.md §2.10; Revision 8 item 21.1.4): ``eta.updated`` is ``eta.models.EtaUpdated``.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, PositiveFloat, field_validator, model_validator

from ds_agents.engine.state import Failure, Producer
from ds_agents.eta.models import EtaUpdated
from ds_agents.knowledge.evidence import BUNDLE_ID, ITEM_ID, WarningCode
from ds_agents.knowledge.router import Route, RouteDecision
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import (
    ALIAS,
    DECIDED_BY,
    ArtifactKind,
    Frozen,
    GateIdStr,
    GateKind,
    Json,
    NameStr,
    NonNegFloat,
    NonNegInt,
    PosInt,
    ProjectIdStr,
    ResourceClass,
    Sha256Str,
    SideEffect,
    ToolNameStr,
    UnitFloat,
)
from ds_agents.plan.selection import Classification
from ds_agents.sandboxd.contract import InvalidEntry as InvalidValue
from ds_agents.sandboxd.contract import PrevExecute, Profile

__all__ = [
    "EVENT_MODELS", "ArtifactPublished", "ArtifactRegistered", "AttemptError", "BudgetExhausted", "BudgetReserved",
    "BudgetWarning80", "CallReissuedUncommitted", "CheckEvent", "GateCancelled", "GateDecided", "GateExpired", "GateOpened",
    "CriticVerdictEvent", "EtaUpdated", "InjectionSuspect", "KnowledgeArgusProgress", "KnowledgeConflict",
    "KnowledgeEvidenceAdded", "KnowledgeRouteDecided", "LlmCall", "OutputEntry", "PlanDeviationEvent", "PlanRevisionEvent",
    "Producer", "QuestionAsked", "QuestionSettled", "RowsViewed", "RunClaimed",
    "RunFenced", "RunPlanned", "SandboxCpuUnattributed", "SandboxKernelStarted", "SandboxMeasurementInvalid", "SandboxOOM",
    "SandboxQueued", "SandboxTimeout", "ServiceDegraded", "ServiceRecovered", "StepContinued", "StepDegraded", "StepEnded",
    "StepProgress", "StepQueued", "StepQuotaWait", "StepReadyEvent", "StepRetry", "StepSkipped", "StepSlotAcquired",
    "StepStarted", "ToolCalled", "ToolRefusedEvent", "ToolResulted"]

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
    at: Literal["start_step", "issue", "commit", "error", "load", "slot", "step_status", "run_status",
        "gate", "question", "outbox", "plan"]   # M2b adds load..run_status, M3b the last four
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
    reason: Literal["max_parallel_steps", "per_class", "global_slot", "prior_task"]   # M3b-D30 adds prior_task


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
    producer: Annotated[Producer | None, Field(exclude_if=lambda v: v is None)] = None   # M6 §3.6; not serialised when null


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
    detail: NameStr | None = None    # why, for a reason that has several causes (M4a Revision 17: redacted_small_data)
    # the skipped file's path under the run's published folder, never absolute; with publish_conflict only (M4b Revision 28)
    path: Annotated[str, Field(max_length=300)] | None = None


class ServiceRecovered(Frozen):      # service.recovered (a run event; M4a §2: a model for M1's kind, no M4 package emits it)
    service: NameStr
    reason: Annotated[str, Field(max_length=300)]   # the reason it recovers from (ADR-0008 row 31)


# --- M3b (docs/contracts/M3b.md §3) ---------------------------------------------------------------------------------------------


class GateOpened(Frozen):            # gate.opened
    gate_id: GateIdStr
    gate_kind: GateKind
    revision: PosInt
    owner_attempt: PosInt | None
    payload_sha256: Sha256Str
    default_action: Literal["approve", "reject", "choose_default"]
    deadline_at: AwareDatetime | None


class GateDecided(Frozen):           # gate.decided
    gate_id: GateIdStr
    gate_kind: GateKind
    action: Literal["approve", "edit", "reject", "choose"]
    decided_by: Annotated[str, Field(pattern=DECIDED_BY)]
    payload_sha256: Sha256Str
    option: str | None = None
    feedback: Annotated[str, Field(max_length=500)] | None = None


class GateExpired(Frozen):           # gate.expired; a gate.decided with decided_by "timeout" follows in the same transaction
    gate_id: GateIdStr
    gate_kind: GateKind
    action: Literal["approve", "reject", "choose"]


class GateCancelled(Frozen):         # gate.cancelled
    gate_id: GateIdStr
    gate_kind: GateKind
    reason: Annotated[str, Field(max_length=140)]


class QuestionAsked(Frozen):         # question.asked
    question_id: str
    batch_id: str
    owner_attempt: PosInt | None
    default_option: str | None
    deadline_at: AwareDatetime | None


class QuestionSettled(Frozen):       # question.answered, question.defaulted, question.cancelled
    question_id: str
    batch_id: str
    option: str | None = None
    answered_by: str | None = None   # answered only
    reason: Annotated[str, Field(max_length=140)] | None = None   # cancelled only


class ToolCalled(Frozen):            # tool.call, at issue 1
    revision: PosInt
    attempt: PosInt
    call_seq: PosInt
    tool: ToolNameStr
    level: SideEffect
    args_sha256: Sha256Str


class ToolResulted(Frozen):          # tool.result
    revision: PosInt
    attempt: PosInt
    call_seq: PosInt
    tool: ToolNameStr
    status: Literal["ok", "error"]
    output_sha256: Sha256Str | None  # the full output in the CAS
    digested: bool = False


class ToolRefusedEvent(Frozen):      # tool.refused, level warn
    revision: PosInt
    attempt: PosInt
    call_seq: PosInt
    tool: Annotated[str, Field(max_length=128)]   # as the model wrote it; it may not be a valid tool name
    code: Literal["unknown_tool", "not_implemented", "not_granted", "level_above_grant", "level_above_step",
                  "local_only", "bad_args", "egress_filter_missing"]
    message: Annotated[str, Field(max_length=300)]


class StepContinued(Frozen):         # step.continued; level warn for turn_not_replayable, else info
    revision: PosInt
    attempt: PosInt
    conversation: PosInt             # 2 for the first continuation
    reason: Literal["context_budget", "turn_not_replayable", "repair"]


class StepQuotaWait(Frozen):         # step.quota_wait, level warn
    revision: PosInt
    attempt: PosInt
    call_seq: PosInt
    role: str
    retry_in_s: PosInt


class BudgetExhausted(Frozen):       # budget.exhausted
    revision: PosInt
    attempt: PosInt
    kind: Literal["llm_usd", "tokens", "wall_s", "tool_calls", "sandbox_seconds", "llm_calls"]
    used: NonNegFloat
    cap: NonNegFloat


class CheckEvent(Frozen):            # check.pass, check.warn, check.fail
    revision: PosInt
    attempt: PosInt
    check_id: str
    detail: Annotated[str, Field(max_length=300)] = ""


class InjectionSuspect(Frozen):      # security.injection_suspect, level warn
    revision: PosInt
    attempt: PosInt
    call_seq: PosInt
    tool: ToolNameStr
    sha256: Sha256Str
    pattern: NameStr
    source: Annotated[str, Field(max_length=200)] | None = None    # M5a section 2: a DataPart.source, "check:<id>", "critic:<id>"


class StepReadyEvent(Frozen):        # step.ready
    revision: PosInt
    attempt: PosInt


class StepRetry(Frozen):             # step.retry
    revision: PosInt
    attempt: PosInt
    previous_attempt: PosInt
    failure: Failure


class StepSkipped(Frozen):           # step.skipped
    revision: PosInt
    attempt: PosInt
    reason: str


class StepDegraded(Frozen):          # step.degraded
    revision: PosInt
    attempt: PosInt
    degradation: NameStr
    outputs: tuple[OutputEntry, ...] = ()


class PlanRevisionEvent(Frozen):     # plan.revision_proposed, plan.revision_applied, plan.locked
    revision: PosInt
    digest: Sha256Str
    parent_revision: PosInt | None = None
    reason: str = ""


# --- M4b (docs/contracts/M4b.md section 2): sandbox, progress and publication ----------------------------------------------


class SandboxQueued(Frozen):            # sandbox.queued, level info
    kernel_id: str | None
    profile: Profile
    mem: NonNegInt                      # the profile's mem_bytes
    reason: Literal["sandbox_budget", "host_commit", "host_unknown", "gpu", "project_busy"]   # project_busy: M4a-D3
    host: str | None = None             # absent on the PC (the offload milestone sets it)


class SandboxKernelStarted(Frozen):     # sandbox.kernel_started
    kernel_id: str
    profile: Profile
    mem: NonNegInt
    host: str | None = None


class SandboxOOM(Frozen):               # sandbox.oom, level warn; in on_commit for status "oom"
    kernel_id: str
    profile: Profile
    mem: NonNegInt
    mem_peak: NonNegInt | None
    oom_cause: Literal["limit", "vm", "unknown"]
    next_profile: Profile | None
    host: str | None = None


class SandboxTimeout(Frozen):           # sandbox.timeout, level warn; in on_commit for status "timeout"
    kernel_id: str
    profile: Profile
    timeout_s_used: PosInt


class SandboxMeasurementInvalid(Frozen):   # sandbox.measurement_invalid, level warn
    kernel_id: str
    invalid: tuple[InvalidValue, ...]       # {field: str, value: str (ASCII, <= 64)}: sandboxd's InvalidEntry


class SandboxCpuUnattributed(Frozen):   # sandbox.cpu_unattributed, level info
    kernel_id: str
    cpu_s_between: PositiveFloat
    prev_execute: PrevExecute           # {run_id, step_id, attempt}


class StepProgress(Frozen):             # step.progress (M1 kind): a one-line note on the progress card
    revision: PosInt
    attempt: PosInt
    note: Annotated[str, Field(max_length=200)]


class ArtifactPublished(Frozen):        # artifact.published (M1 kind)
    alias: str
    sha256: Sha256Str
    published_path: str                 # relative to the workspace, "/"-separated


# --- M5a (docs/contracts/M5a.md section 2): the critic's verdict and an owner-acknowledged deviation -------------------------


class CriticVerdictEvent(Frozen):       # critic.verdict; level info when status is "pass", else warn
    revision: PosInt
    attempt: PosInt
    stage: Literal["plan", "results", "grounding"]
    status: Literal["pass", "revise", "fail", "attention", "unreviewed"]
    score: UnitFloat | None             # None for grounding and for unreviewed
    rubric: Annotated[str, Field(max_length=128)] | None
    flags: Annotated[tuple[NameStr, ...], Field(max_length=50)] = ()            # finding ids, blocking first
    cut_numbers: Annotated[tuple[Annotated[str, Field(max_length=64)], ...], Field(max_length=50)] = ()   # grounding only
    verdict_sha256: Sha256Str           # the verdict artifact in the CAS


class PlanDeviationEvent(Frozen):       # plan.deviation; level warn
    gate_id: GateIdStr
    revision: PosInt
    field: Annotated[str, Field(min_length=1, max_length=200)]    # a Preregistration path, "locked.<key>", or "*"
    locked: Json
    proposed: Json                      # null for a scheduler gate: the diff is in `reason`
    reason: Annotated[str, Field(max_length=500)]
    acknowledged_by: Annotated[str, Field(pattern=r"^owner:[0-9]+$")]    # owner:<id> only (M5a Revision 9): a timeout rejects

    @field_validator("proposed")
    @classmethod
    def _proposed_is_small(cls, value: Json) -> Json:
        if len(jcs(value)) > 500:
            raise ValueError("proposed: at most 500 bytes of canonical JSON (M5a section 2, Revision 3)")
        return value


# --- M7 Revision 14 (docs/contracts/M7.md section 32.9): rows the owner viewed before a plan's lock ----------------------------


class RowsViewed(Frozen):               # data.rows_viewed; level info; actor owner:<id>; on the run owning the served preview
    project_id: ProjectIdStr            # the served artifact's project
    sha256: Sha256Str                   # the previewed blob's
    n_rows_shown: PosInt                # len(head) + len(tail)


# --- M6 (docs/contracts/M6.md section 9.1): the knowledge kinds ------------------------------------------------------------

BundleIdStr = Annotated[str, Field(pattern=BUNDLE_ID)]
ItemIdStr = Annotated[str, Field(pattern=ITEM_ID)]
SubQuestionIdStr = Annotated[NameStr, Field(max_length=40)]      # SubQuestion.id (§2.1): an id, never the question's text
_Code = Annotated[str, Field(min_length=1, max_length=64)]


class KnowledgeRouteDecided(RouteDecision):   # knowledge.route_decided: once per route tried
    bundle_id: BundleIdStr


class KnowledgeEvidenceAdded(Frozen):   # knowledge.evidence_added: once per bundle
    bundle_id: BundleIdStr
    bundle_sha256: Sha256Str
    sub_question: SubQuestionIdStr
    route: Route
    coverage: Literal["covered", "partial", "gap"]
    confidence: Literal["high", "medium", "low"]
    items: NonNegInt                    # the bundle's items
    citable: NonNegInt                  # of which quote_verified
    warnings: tuple[WarningCode, ...]   # sorted, unique (as the bundle's)
    dropped: dict[NameStr, NonNegInt]   # sources left out, by code (source_url_refused, items_truncated, ...)

    @model_validator(mode="after")
    def _counts_and_codes(self) -> KnowledgeEvidenceAdded:
        if self.citable > self.items:
            raise ValueError("citable is at most items")
        if tuple(sorted(set(self.warnings))) != self.warnings:
            raise ValueError("warnings are sorted and unique")
        return self


class KnowledgeConflict(Frozen):        # knowledge.conflict: the status the bundle holds; again, actor owner:<id>, on resolution
    bundle_id: BundleIdStr
    bundle_sha256: Sha256Str
    conflict_id: _Code                  # plan.ir.Conflict.id
    rule: Literal["data", "time_sensitive", "notation", "method"]     # plan.ir.Conflict.rule
    status: Literal["open", "resolved"]
    items: tuple[ItemIdStr, ...]        # at least two, unique
    winner: ItemIdStr | None = None     # one of items; set when resolved
    note: Annotated[str, Field(max_length=200)] = ""    # the conflict's note (knowledge/evidence.py cuts it to 200), or "owner"

    @model_validator(mode="after")
    def _items_and_winner(self) -> KnowledgeConflict:
        if len(self.items) < 2 or len(set(self.items)) != len(self.items):
            raise ValueError("items are at least two and unique")
        if self.winner is not None and self.winner not in self.items:
            raise ValueError("winner is one of items")
        if self.status == "resolved" and self.winner is None:
            raise ValueError("a resolved conflict names its winner")
        return self


class KnowledgeArgusProgress(Frozen):   # knowledge.argus_progress: when ARGUS's run.stage or run.status changes (§7.2)
    argus_run_id: Annotated[str, Field(max_length=64)] | None = None   # null before a run exists (queued) and in relay mode
    stage: _Code                        # ARGUS's run.stage, or queued, events_reset, relay
    status: _Code | None = None         # ARGUS's run.status
    seq: NonNegInt | None = None
    eta_s: NonNegFloat | None = None    # null when no argus.research call has completed on this install
    exa_usd: NonNegFloat | None = None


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
    "service.recovered": ServiceRecovered,
    "gate.opened": GateOpened,
    "gate.decided": GateDecided,
    "gate.expired": GateExpired,
    "gate.cancelled": GateCancelled,
    "question.asked": QuestionAsked,
    "question.answered": QuestionSettled,
    "question.defaulted": QuestionSettled,
    "question.cancelled": QuestionSettled,
    "tool.call": ToolCalled,
    "tool.result": ToolResulted,
    "tool.refused": ToolRefusedEvent,
    "step.continued": StepContinued,
    "step.quota_wait": StepQuotaWait,
    "budget.exhausted": BudgetExhausted,
    "check.pass": CheckEvent,
    "check.warn": CheckEvent,
    "check.fail": CheckEvent,
    "security.injection_suspect": InjectionSuspect,
    "step.ready": StepReadyEvent,
    "step.retry": StepRetry,
    "step.skipped": StepSkipped,
    "step.degraded": StepDegraded,
    "plan.revision_proposed": PlanRevisionEvent,
    "plan.revision_applied": PlanRevisionEvent,
    "plan.locked": PlanRevisionEvent,
    "sandbox.queued": SandboxQueued,
    "sandbox.kernel_started": SandboxKernelStarted,
    "sandbox.oom": SandboxOOM,
    "sandbox.timeout": SandboxTimeout,
    "sandbox.measurement_invalid": SandboxMeasurementInvalid,
    "sandbox.cpu_unattributed": SandboxCpuUnattributed,
    "step.progress": StepProgress,
    "artifact.published": ArtifactPublished,
    "critic.verdict": CriticVerdictEvent,
    "plan.deviation": PlanDeviationEvent,
    "data.rows_viewed": RowsViewed,
    "knowledge.route_decided": KnowledgeRouteDecided,
    "knowledge.evidence_added": KnowledgeEvidenceAdded,
    "knowledge.conflict": KnowledgeConflict,
    "knowledge.argus_progress": KnowledgeArgusProgress,
    "eta.updated": EtaUpdated,
}
