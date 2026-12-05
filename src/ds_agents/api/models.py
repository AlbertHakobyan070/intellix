"""The api's request and answer models (docs/contracts/M7.md section 3.3, W0g; docs/contracts/M8.md section 4.2, W0m-a).

Contract:
- The aliases and classes below are M7 section 3.3's code block (whose `TablePreview` and `TablePreviewDoc` section 32.8
  replaces with its `PreviewRow`, `TablePreviewDoc`, `PreviewRowView` and `TablePreview`, in that place, and before whose
  `QuestionView` section 32.3 puts `ValueChoice`, `ColumnChoice` and `FieldView`, `QuestionView` gaining `field` last), then
  M8 section 4.2's block (the Ops models; `OpsBanner` is
  the module's last alias), each with the same names, in its order, with the same fields, annotations
  and defaults (`tests/api/test_models.py` compares this module with the block). Every model is a `plan.ir.Frozen` (frozen,
  `extra="forbid"`, NFC), so an unknown field is refused naming its path (section 3.1). M8 adds two defaulted fields, each
  last in its class (`RunCard.eta_owner_wait`, `OpsView.metrics`), so every M7 body still validates.
- Each model has `contracts/schemas/api_<snake name>.v1.json`; each answer model has a golden
  `contracts/golden/api_<snake name>.v1.json`. Both are written and compared by `tests/api/test_models.py` (ADR-0007).
- Sections 32.6 and 32.7 (UX-7) add `StartRunIn.cookbook` and `.params`, `DryRunIn.cookbook` and `CompilePreviewIn.uploads`
  last in their classes, `LateChoice` before `CompilePreviewOut`, and `CompilePreviewOut.choices` and `.late_choices` last.
- The validators are the block's rules and nothing more: `StartRunIn.text` (StartRun's rule), `StartRunIn.params` (only with
  `cookbook`, refused at the field so the route's 400 names `params`), `GateActionIn` (its validator
  comment), `ProjectIn` (at least one field), `UploadIn.file_name` and `TablePreviewDoc`'s bounds (`services.profiler`'s
  `preview_bounds`, which its kernel-side model shares). `TablePreview.flags` is `render.data_card.DataCard`. What needs the
  database or
  the configuration (an upload's owner and project, `DSA_UPLOAD_MAX_BYTES`, section 11's setting values) is the routes'.
- What section 4 withholds is decided by `api/policy.py`; a model only has the nullable field and its `withheld` paths.

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

import unicodedata
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, ValidationInfo, field_validator, model_validator

from ds_agents.payloads import CommandResult
from ds_agents.plan.ir import (
    CookbookIdStr,
    Frozen,
    GateIdStr,
    Json,
    MethodChoice,
    NameStr,
    NonNegInt,
    PosInt,
    ProjectIdStr,
    RunIdStr,
    Sha256Str,
    Tier,
)
from ds_agents.render.data_card import DataCard
from ds_agents.services.profiler import preview_bounds

__all__ = [
    "Accepted", "ApiError", "ApiErrorBody", "Appearance", "ArtifactCard", "ArtifactView", "AttemptRow", "BatchIdStr",
    "CallRow", "CancelIn", "CellRow", "CheckCounts", "CheckRow", "ColumnChoice", "ColumnView", "CommandView", "CompilePreviewIn",
    "LateChoice",
    "CompilePreviewOut", "CookbookCard", "CookbookDetail", "CookbookList", "DataPolicy", "DryRunIn", "DryRunOut",
    "EnginesView", "ErrorCode", "Estimate", "EventPage", "EventView", "EvidenceView", "FieldView", "ForkIn", "GateActionIn",
    "GateKind",
    "GateView", "HealthItem", "HomeView", "MeOut", "OpsView", "OutputRef", "PlanView", "PreviewRow", "PreviewRowView",
    "ProjectCard", "ProjectDetail",
    "OpsBanner", "OpsCache", "OpsCheck", "OpsCost", "OpsCount", "OpsCoverage", "OpsEta", "OpsEtaGate", "OpsGate",
    "OpsKnowledge", "OpsLatency", "OpsLink", "OpsMetrics", "OpsSandbox", "ProjectIn", "ProjectList", "QuestionBatchView",
    "QuestionOption", "QuestionView", "RecipeEntry", "RecipeList",
    "RecipeView", "RunCard", "RunDetail", "RunPage", "RunStatus", "SessionOut", "SettableKey", "SettingIn", "SettingsView",
    "SideEffect", "SpendView", "StartRunIn", "StepDetail", "StepRow", "StepState", "TablePreview", "TablePreviewDoc",
    "ThemeId", "UploadFile", "UploadIdStr", "UploadIn", "UploadOut", "ValueChoice", "WaitingItem"]

ErrorCode = Literal["expired", "missing_field", "hash_mismatch", "wrong_user", "not_found", "conflict", "busy", "budget",
                    "policy", "bad_request", "unavailable", "internal"]
RunStatus = Literal["created", "planning", "awaiting_gate", "running", "draining", "paused", "paused_quota",
                    "completed", "failed", "cancelled"]                   # core.runs.status
DataPolicy = Literal["cloud_ok", "redacted", "local_only"]
GateKind = Literal["plan", "report", "phase", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation",
                   "method_choice", "argus_plan"]                           # core.gates.kind
SideEffect = Literal["L0", "L1", "L2", "L3", "L4"]
ThemeId = Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")]              # "ledger", "dark" or a Noetrix theme id
UploadIdStr = Annotated[str, Field(pattern=r"^up_[0-9A-HJKMNP-TV-Z]{26}$")]
BatchIdStr = Annotated[str, Field(pattern=r"^b_[0-9A-HJKMNP-TV-Z]{26}$")]    # engine/questions.py:54; state.py:178-180


class ApiErrorBody(Frozen):
    code: ErrorCode
    message: Annotated[str, Field(max_length=500)]


class ApiError(Frozen):                      # the body of every non-2xx JSON answer
    error: ApiErrorBody


class SessionOut(Frozen):
    token: str                               # 43 characters
    expires_at: AwareDatetime


class Appearance(Frozen):                    # core.settings "console.appearance"; these defaults when absent
    mode: Literal["follow_telegram", "pinned"] = "pinned"   # dark by default (owner, 2026-12-05; M7 §33.5)
    light: ThemeId = "lab-day"
    dark: ThemeId = "lab-night"
    pinned: ThemeId | None = "lab-night"
    studio_quality: Literal["auto", "high", "medium", "low", "2d"] = "auto"


class MeOut(Frozen):
    user_id: int
    version: str                             # importlib.metadata.version("ds-agents")
    public_url: str | None
    session_expires_at: AwareDatetime
    appearance: Appearance
    local: bool                              # the session is local (§2.4 step 8) and is_local of this request (§2.9): the
                                             # console offers §3.5's loosenings only then (S3-4)
    upload_max_bytes: int                    # DSA_UPLOAD_MAX_BYTES: the console shows the upload limit (§8.7; FC-10)


class RunCard(Frozen):
    run_id: RunIdStr
    title: str
    tier: Tier
    project_id: ProjectIdStr
    status: RunStatus
    status_label: str                        # RUN_LABEL[status]; "waiting for your approval" when needs_you > 0
    origin: Literal["telegram", "console", "cli", "bench", "fork"]
    data_policy: DataPolicy                  # the effective policy (§4), not the run's copy
    created_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None
    usd: float                               # core.run_spend
    reserved_usd: float                      # the run's open llm_usd reservations (core.ledger_open): the meter's hatch
    cap_usd: float                           # llm_usd as PgLedger.caps reads it (budget/pg_ledger.py:127-137): the run's
                                             # core.runs.budget, else its tier's default (load_ledger_kinds; M1-D23)
    needs_you: int                           # open, unhidden gates plus batches with an open, unhidden question
    eta_p50_s: float | None = None           # null until M8, except a cookbook prior
    eta_p80_s: float | None = None
    eta_source: Literal["prior", "history"] | None = None
    eta_owner_wait: bool = False             # M8 4.2 (additive): the estimate excludes an owner wait


class WaitingItem(Frozen):                   # an open gate, or a batch with an open question; hidden rows never (M3b §8.8)
    object: Literal["gate", "questions"]
    id: str                                  # a gate id or a batch id
    run_id: RunIdStr
    gate_kind: GateKind | None               # None for questions
    title: str                               # the gate payload's title; for a batch, its first question cut to 120
    step_id: str | None
    opened_at: AwareDatetime
    deadline_at: AwareDatetime | None


class SpendView(Frozen):
    today_usd: float                         # llm_usd since 00:00 UTC, committed plus open reservations, as the daily
                                             # cap counts it (budget/pg_ledger.py:40-46; M1-D23)
    cap_usd: float | None                    # core.settings budget.daily_usd
    warn: bool                               # today_usd >= 0.8 * cap_usd (D12's 80 % alert)


class HealthItem(Frozen):                    # read_health, plus one item per orchestrator probe
    name: str                                # a service name, or "probe:<name>"
    state: Literal["up", "down", "absent"]
    age_s: float | None
    detail: str = ""                         # ProbeResult.detail, already scrubbed; for "api", its non-zero
                                             # live_polling:<reason> counters, as "live_polling:ios=37", comma-separated (LR5)


class HomeView(Frozen):
    at: AwareDatetime
    active: tuple[RunCard, ...]              # not terminal, newest first, at most 20
    recent: tuple[RunCard, ...]              # the 5 newest terminal runs
    waiting: tuple[WaitingItem, ...]         # oldest first
    spend: SpendView
    health: tuple[HealthItem, ...]


class RunPage(Frozen):
    runs: tuple[RunCard, ...]
    next_before: RunIdStr | None


class OutputRef(Frozen):
    name: str
    ref: str                                 # the step output's alias, as a path ref
    kind: str                                # ArtifactKind
    sha256: Sha256Str | None                 # None until bound, and under local_only (§4; C6-1)


StepState = Literal["pending", "ready", "running", "waiting_gate", "succeeded", "degraded", "failed", "skipped",
                    "cancelled"]


class StepRow(Frozen):
    step_id: str
    title: str
    kind: str                                # StepKind
    agent: str | None
    desk: str | None
    skills: tuple[str, ...]                  # Step.skills (plan/ir.py:325)
    inputs: tuple[str, ...]                  # each InputBinding.source: "run.<name>" or "<step>.<name>" (plan/ir.py:217)
    engine: str | None                       # core.ledger.model of the latest attempt's last llm call; None before one
    depends_on: tuple[str, ...]
    depth: int                               # longest path from a root, 0-based: the DAG layer, the phone's grouping
    side_effect_max: SideEffect
    gated: bool                              # Step.gate is set
    state: StepState                         # "pending" when no attempt exists
    attempt: int | None
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    usd: float
    degradation: str | None
    outputs: tuple[OutputRef, ...]


class EventView(Frozen):                     # one core.events row (EventRow less trace_id, span_id, schema_v)
    id: int
    seq: int
    ts: AwareDatetime
    kind: str
    step_id: str | None
    attempt: int | None
    call_seq: int | None
    actor: str
    level: Literal["debug", "info", "warn", "error"]
    summary: str                             # "" when withheld
    data: dict[str, Json]                    # {} when withheld; may be {"$blob": ...} (M1 §8)
    cost: dict[str, Json] | None
    withheld: tuple[str, ...] = ()           # the paths §4 blanked: "summary", "data", "data.detail", "data.error.message",
                                             # "data.reason" (FC-4)


class EventPage(Frozen):
    events: tuple[EventView, ...]            # seq order
    last_seq: int                            # core.runs.last_seq when read


class CheckCounts(Frozen):                   # the KPI row (MINIAPP_APP_FLOW.md:126-127)
    passed: int
    warned: int
    failed: int


class RunDetail(Frozen):
    run: RunCard
    request_text: str
    current_revision: int | None
    checks: CheckCounts                      # check.pass/warn/fail events of each step's latest attempt, last per check id
    steps: tuple[StepRow, ...]               # the current revision in plan order; () before the first plan
    waiting: tuple[WaitingItem, ...]
    banners: tuple[str, ...]                 # named degradations: service.degraded reasons and step degradations, sorted
    published_path: str | None               # workspace-relative run folder, once published
    last_seq: int
    withheld: tuple[str, ...] = ()           # §4


class GateView(Frozen):
    object: Literal["gate"] = "gate"
    gate_id: GateIdStr
    run_id: RunIdStr
    kind: GateKind
    status: Literal["open", "approved", "edited", "rejected", "expired", "cancelled"]
    hidden: bool                             # core.gates.hidden_at is set: the plan no longer derives it (M3b §8.8; §12.1)
    payload: dict[str, Json]                 # core.gates.payload as its card shows it (§4)
    payload_sha256: Sha256Str                # M7-D10's keyed tag of the row's payload_sha256, under every policy, never
                                             # the plain digest: a decision posts it back (C6-1)
    default_action: Literal["approve", "reject", "choose_default"]
    deadline_at: AwareDatetime | None
    created_at: AwareDatetime
    decided_by: str | None
    decided_at: AwareDatetime | None
    withheld: tuple[str, ...] = ()


class QuestionOption(Frozen):
    id: str
    label: str


class ValueChoice(Frozen):                   # §32.3
    value: str                               # the option id the form submits
    label: str                               # core.questions.options' label of that id


class ColumnChoice(Frozen):                  # §32.3
    input: NameStr                           # the run input whose profile lists the column
    value: str                               # what the form submits: the name, or under redacted a flagged column's
                                             # alias col_<hash8> (§32.4)
    label: str                               # the name, or "personal-data column (name hidden)" for an alias
    dtype: str                               # the profile's DtypeFamily


class FieldView(Frozen):                     # §32.3: built only from the stored row (ask, options, default_option)
    kind: Literal["param", "step_failed"]
    label: str                               # ParamAsk.label, else ParamAsk.param; StepFailedAsk.step_title
    plain: str | None                        # explain.plain; step_failed: FAILURE_WORDS' sentence (§32.5)
    technical: str | None                    # explain.technical; step_failed: f"{failure}" (+ " short of " + kinds)
    note: Literal["no_plain_explanation"] | None   # set exactly when a param ask has no explain (a draft)
    param: str | None                        # "<cookbook>.<param>" for the Technical toggle; None for step_failed
    type: str                                # ParamAsk.type; "choice" for step_failed
    min: float | None
    max: float | None
    values: tuple[ValueChoice, ...]          # the row's options with their stored labels, in stored order
    default: str | None                      # the row's default_option, as QuestionView.default_option
    default_label: str | None                # the default's stored label; for a free-text default, the default itself
    columns: tuple[ColumnChoice, ...]        # column_ref, column_list, list[column_ref] only; () otherwise
    columns_state: Literal["listed", "not_profiled", "withheld:local_only"] | None   # None unless the type takes columns


class QuestionView(Frozen):
    question_id: str
    name: str                                # the reply name AnswerCommand.values is keyed by: gate_cards.item_name(item),
                                             # else str(its 1-based position in the batch) (engine/questions.py:10-11, :238-239)
    text: str
    options: tuple[QuestionOption, ...]      # () for a free-text item: its answer is a value, never an option
    default_option: str | None
    consequence: str
    status: Literal["open", "answered", "defaulted", "cancelled"]
    hidden: bool                             # core.questions.hidden_at is set (M3b §8.8; §12.1)
    answer: Json
    field: FieldView | None = None           # §32.3: None exactly when core.questions.ask is null (the form shows `text`)


class QuestionBatchView(Frozen):
    object: Literal["questions"] = "questions"
    batch_id: BatchIdStr
    run_id: RunIdStr
    step_id: str | None
    items: tuple[QuestionView, ...]          # ordered by question id, the order every card and reply name uses
    deadline_at: AwareDatetime | None
    open: bool                               # any item open and not hidden


class PlanView(Frozen):
    revision: int
    parent_revision: int | None
    digest: Sha256Str | None                 # the IR's digest; None under local_only (§4; C6-1)
    status: Literal["draft", "gated", "approved", "superseded", "rejected"]
    reason: str
    created_at: AwareDatetime
    approved_by: str | None
    locked_at: AwareDatetime | None
    steps: tuple[StepRow, ...]
    gate: GateView | None                    # the revision's plan gate, if any
    ir: dict[str, Json] | None               # the PlanRevision JSON; None under local_only (§4's plan IR row)
    withheld: tuple[str, ...] = ()


class AttemptRow(Frozen):
    attempt: int
    status: str                              # core.step_attempts.status
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    degradation: str | None
    error_code: str | None                   # error->>'failure' (AttemptError.failure, a Failure literal); never its message


class CallRow(Frozen):                       # core.journal; request and response bodies are never returned
    call_seq: int
    kind: Literal["llm", "tool", "sandbox", "knowledge"]
    name: str
    side_effect: SideEffect
    status: Literal["issued", "ok", "error", "retryable"]
    started_at: AwareDatetime
    finished_at: AwareDatetime | None
    usd: float | None
    model: str | None                        # core.ledger.model
    tokens: dict[str, int] | None            # core.ledger.usage of the call's commit (prompt, completion, cache, reasoning)


class CheckRow(Frozen):                      # from the step's check.* events (CheckEvent, events/models.py:309-313)
    id: str
    status: str
    detail: str | None                       # §4: the event's detail under cloud_ok; under redacted the attempt's
                                             # CheckOutcome.message (M5a.md:286) when a ChecksReport exists, else None;
                                             # None under local_only. Never CheckResult.message or details from the CAS


class CellRow(Frozen):                       # one journaled sandbox.exec of the attempt
    call_seq: int
    code: str | None                         # None when withheld
    output: str | None                       # its text outputs, cut to 4,096 characters; None when withheld
    status: str
    ms: int | None


class StepDetail(Frozen):
    step: StepRow
    attempts: tuple[AttemptRow, ...]
    calls: tuple[CallRow, ...]               # of the latest attempt
    checks: tuple[CheckRow, ...]
    cells: tuple[CellRow, ...]
    events: tuple[EventView, ...]            # the step's last 50
    withheld: tuple[str, ...] = ()


class CommandView(Frozen):
    id: int
    kind: str
    status: Literal["new", "taken", "done", "rejected"]
    run_id: RunIdStr | None
    result: CommandResult | None             # payloads.py:306-312
    created_at: AwareDatetime
    done_at: AwareDatetime | None
    withheld: tuple[str, ...] = ()           # "result.message": an internal_error's text under redacted and local_only (§4;
                                             # C6-2)


class Accepted(Frozen):                      # 202 of every write
    command_id: int
    kind: str
    run_id: RunIdStr | None                  # start_run: run_id_for_command(id, created_ms); else the target run


class StartRunIn(Frozen):
    text: str                                # 1..4096 characters after strip (StartRun's rule)
    project_id: ProjectIdStr | None = None
    tier: Tier | None = None
    uploads: tuple[UploadIdStr, ...] = Field(default=(), max_length=20)   # the owner's own uploads, by id, each with
                                             # its ingest done; the api builds each RunFile from that ingest command
                                             # once M5-11 merges, until then non-empty is 503 (§3.4; S3-1; R3-2). Needing
                                             # project_id is M7-6's route check, not a model validator (R3-6)
    cookbook: CookbookIdStr | None = None    # pinned: intake skips classification
    params: dict[NameStr, Json] = {}         # only with cookbook (validator: params without cookbook is refused)

    @field_validator("params")
    @classmethod
    def _only_with_a_cookbook(cls, value: dict[str, Json], info: ValidationInfo) -> dict[str, Json]:
        if value and info.data.get("cookbook") is None:          # cookbook is declared first; a bad one is its own error
            raise ValueError("params are given only with cookbook")
        return value

    @model_validator(mode="after")
    def _non_blank(self) -> StartRunIn:                # StartRun's rule (payloads.py), so a refusal is a 400 naming the field
        if not 1 <= len(self.text.strip()) <= 4096:
            raise ValueError("text must be 1..4096 characters after strip")
        return self


class CancelIn(Frozen):
    mode: Literal["drain", "now"] = "drain"


class ForkIn(Frozen):
    at_step: str
    params: dict[str, Json] = {}


class GateActionIn(Frozen):
    action: Literal["approve", "edit", "reject", "choose", "answer"]
    payload_sha256: Sha256Str | None = None  # a gate: GateView.payload_sha256 as read, the tag (M7-D10); absent for "answer"
    changes: dict[str, Json] | None = None   # edit only
    feedback: Annotated[str, Field(max_length=500)] | None = None   # edit or reject
    option: str | None = None                # choose; or answer, with question_id
    question_id: str | None = None           # answer
    values: dict[str, Json] | None = None    # answer: {QuestionView.name: value}; an option id for an item with options
    use_defaults: bool = False               # answer
    # validator: "answer" holds exactly one of (question_id and option), values, use_defaults, and no gate field;
    # any other action needs payload_sha256 and none of the answer fields (AnswerCommand's rule, payloads.py:264-269).
    # The Gate screen's "Send answers" sends values for every open, unhidden item of the batch; free-text items have no
    # options, so only values can answer them (engine/questions.py:262-277). A typed value is converted as the chat's
    # parse_assignments does (gateway/gate_cards.py's parse_assignments, :331-348, m5/r :334-351): JSON.parse of the trimmed
    # text, kept unless it fails, holds a non-finite number, or holds an integer outside +-(2^53-1), which is sent as the
    # typed string (the chat's parser keeps such an integer, and Json then refuses it, plan/ir.py's _check_json; FC-9).
    # So 0.05 is sent as the number 0.05, which the type-strict compiler needs (plan/compiler.py; F2-4)

    @model_validator(mode="after")
    def _of_its_action(self) -> GateActionIn:
        if self.action == "answer":
            if self.payload_sha256 is not None or self.changes is not None or self.feedback is not None:
                raise ValueError("an answer takes no gate field (payload_sha256, changes, feedback)")
            if (self.question_id is None) != (self.option is None):
                raise ValueError("an answer by option needs question_id and option together")
            if (self.option is not None) + (self.values is not None) + self.use_defaults != 1:
                raise ValueError("an answer holds exactly one of (question_id and option), values, use_defaults")
        else:
            if self.payload_sha256 is None:
                raise ValueError(f"{self.action} needs payload_sha256")
            if self.question_id is not None or self.values is not None or self.use_defaults:
                raise ValueError(f"{self.action} takes none of the answer fields (question_id, values, use_defaults)")
            if self.option is not None and self.action != "choose":
                raise ValueError("option is for choose, or for an answer with question_id")
        return self


class DryRunIn(Frozen):
    text: str
    project_id: ProjectIdStr | None = None
    attachments: int = Field(default=0, ge=0, le=20)
    cookbook: CookbookIdStr | None = None    # pinned: DryRunOut.cookbooks is (cookbook,), confidence null, no rules run


class Estimate(Frozen):
    cap_usd: float                           # load_ledger_kinds()["llm_usd"].caps[<the dry run's tier>] (budget/kinds.py:40):
                                             # the tier's run cap, never a cost estimate (M4b-D5)
    eta_p50_s: float | None
    eta_p80_s: float | None
    eta_source: Literal["prior", "history"] | None


class DryRunOut(Frozen):
    source: Literal["rules"] = "rules"
    tier: Tier
    confidence: float | None
    cookbooks: tuple[str, ...]               # best first
    missing_params: tuple[str, ...]          # always () on the rules path (agents/intake.py:131-138; plan/selection.py:46)
    estimate: Estimate
    data_policy: DataPolicy


class ProjectCard(Frozen):
    project_id: ProjectIdStr
    title: str
    goal: str
    data_policy: DataPolicy
    created_at: AwareDatetime
    runs: int
    last_run_at: AwareDatetime | None
    default: bool                            # the project core.settings projects.default names: New preselects it (R3-2)


class ProjectList(Frozen):
    projects: tuple[ProjectCard, ...]


class ProjectDetail(Frozen):
    project: ProjectCard
    runs: tuple[RunCard, ...]                # newest 20
    published_path: str                      # workspace-relative projects/<slug>


class ProjectIn(Frozen):                     # at least one field
    title: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    goal: Annotated[str, Field(max_length=2000)] | None = None
    data_policy: DataPolicy | None = None

    @model_validator(mode="after")
    def _some_field(self) -> ProjectIn:
        if self.title is None and self.goal is None and self.data_policy is None:
            raise ValueError("at least one of title, goal, data_policy")
        return self


class CookbookCard(Frozen):
    cookbook_id: str
    title: str
    area: str
    version: str
    status: str
    tier_min: Tier


class CookbookList(Frozen):
    cookbooks: tuple[CookbookCard, ...]


class CookbookDetail(Frozen):
    card: CookbookCard
    params: tuple[dict[str, Json], ...]      # the front matter's params, as written
    steps: tuple[dict[str, Json], ...]       # the front matter's steps, as written
    body_html: str                           # the Markdown body through render.py


class CompilePreviewIn(Frozen):
    params: dict[str, Json] = {}
    tier: Tier = "T1"
    project_id: ProjectIdStr | None = None
    uploads: tuple[UploadIdStr, ...] = Field(default=(), max_length=20)   # needs project_id, as StartRunIn's


class LateChoice(Frozen):
    step_id: str                             # the tables.evaluate step whose inputs hold a reference
    table: str                               # the table's key
    candidates: tuple[dict[str, str], ...]   # every row that can still match: {"rule_id", "out.test" or the table's
                                             # first out column, "why_not"}, in table order


class CompilePreviewOut(Frozen):
    status: Literal["compiled", "needs_answers", "needs_choice", "invalid"]
    digest: Sha256Str | None
    steps: tuple[StepRow, ...]
    messages: tuple[str, ...]
    choices: tuple[MethodChoice, ...] = ()   # the compiled plan's compile-time choices (PlanRevision.choices)
    late_choices: tuple[LateChoice, ...] = ()


class EvidenceView(Frozen):
    ref: str
    bundle: dict[str, Json] | None           # M6's EvidenceBundle JSON; None when withheld
    withheld: tuple[str, ...] = ()


class EnginesView(Frozen):
    profile: str
    profiles: tuple[str, ...]
    tiers: dict[str, tuple[str, ...]]        # tier -> engine ids in fallback order
    roles: dict[str, str]                    # role -> its binding
    warnings: tuple[str, ...]                # judge diversity, data-policy constraints


class OpsView(Frozen):
    at: AwareDatetime
    health: tuple[HealthItem, ...]
    commands_new: int
    commands_oldest_s: float | None
    outbox_pending: int
    outbox_failed: int
    outbox_oldest_s: float | None
    runs_active: int
    steps_running: int
    metrics: OpsMetrics | None = None        # M8 4.2 (additive): set by GET /api/ops


SettableKey = Literal["console.appearance", "budget.daily_usd", "budget.monthly_usd", "gates.auto_approve",
                      "questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s",
                      "projects.default"]


class SettingsView(Frozen):
    values: dict[str, Json]                  # every SettableKey present in core.settings
    applies_at_restart: tuple[str, ...]      # the keys a reader takes only at the orchestrator's start, in whole or in part:
                                             # the four timeouts and gates.auto_approve (M5b-D7; questions.timeout_s only for
                                             # T1's parameter and agents' questions, M7-D19); the others apply at once


class SettingIn(Frozen):
    key: SettableKey
    value: Json                              # validated by §11's table before the command is written


class ArtifactCard(Frozen):
    ref: str                                 # the alias, as a path ref
    identity: str | None                     # {project}/sha256/{hex}; None under local_only (§4; C6-1)
    kind: str
    media_type: str
    size_bytes: int
    run_id: RunIdStr
    step: str
    name: str
    created_at: AwareDatetime
    published_path: str | None
    checks_passed: tuple[str, ...]


class ArtifactView(Frozen):
    card: ArtifactCard
    viewer: Literal["table", "figure", "notebook", "report", "json", "text", "none"]   # by card.kind only (below; C4-3)
    content_url: str | None                  # signed, inline; set only for image/png, image/jpeg, image/svg+xml (§7.4)
    download_url: str | None                 # signed, attachment; the json and text viewers fetch it and show textContent
    html: str | None                         # notebook and report: render.py's output; null when §4 refuses the object
    verify: dict[str, Json] | None           # the report's ReportVerify (M5a §8), when one exists; null as html is
    withheld: tuple[str, ...] = ()


class ColumnView(Frozen):                    # from the blob's profile (§7.3); under redacted, from its filtered form
    name: str                                # under redacted a flagged column is the filter's col_<hash8>
    dtype: str
    pii: bool                                # flagged by the profile's pii.scan
    masked: bool                             # every cell shown as "***"
    n_null: int | None
    n_unique: int | None
    numeric: dict[str, float | None] | None  # q25, q50, q75, mean, std, min, max; min and max null under redacted


class PreviewRow(Frozen):                    # section 32.8 (Revision 14)
    n: PosInt                                # 1-based position among the table's data rows (the header is not a row)
    cells: tuple[str | None, ...]            # one per column; None for a missing value


class TablePreviewDoc(Frozen):               # the kernel-written preview of a table (section 32.8): read by M7-6, written
                                             # by M7-14
    sha256: Sha256Str                        # the previewed blob's
    columns: tuple[str, ...]                 # as the profile names them, in its order
    masked: tuple[str, ...]                  # in column order: every profile-flagged column and every column with an
                                             # emitted-cell hit; every cell of these is "***", a missing one included
    n_rows: NonNegInt                        # equal to the profile's n_rows
    head: tuple[PreviewRow, ...]             # n = 1..len(head), consecutive; at most 25
    tail: tuple[PreviewRow, ...]             # consecutive, ending at n_rows, every n above head's last; at most 25

    @model_validator(mode="after")
    def _bounds(self) -> TablePreviewDoc:    # the bounds above, len(cells) == len(columns), every cell at most 64 characters
        preview_bounds(self.columns, self.n_rows, self.head, self.tail)
        return self


class PreviewRowView(Frozen):                # the api's copy of PreviewRow
    n: int
    cells: tuple[str | None, ...]


class TablePreview(Frozen):                  # section 32.8 (Revision 14) replaces section 3.3's model
    ref: str
    columns: tuple[ColumnView, ...]          # () under local_only and without a profile
    head: tuple[PreviewRowView, ...] = ()    # () unless rows are served (§4, §32.9)
    tail: tuple[PreviewRowView, ...] = ()
    n_rows: int | None                       # the profile's n_rows
    flags: DataCard | None = None            # render.data_card.data_card over the profile served (the filtered one under
                                             # redacted); None when no profile is served
    withheld: str | None = None              # "redacted", "local_only", "not_profiled", "no_preview", "before_lock",
                                             # "unsupported:<media type>"
    outcome_columns: tuple[str, ...] = ()    # wide layout: the columns holding the values compared (the profile computes no
                                             # statistic for them, by design); () otherwise


class UploadIn(Frozen):
    file_name: Annotated[str, Field(min_length=1, max_length=255)]  # NFC; no "/", "\", control character, leading "."
    size_bytes: int = Field(ge=1)            # <= DSA_UPLOAD_MAX_BYTES, checked by the route
    sha256: Sha256Str | None = None          # when given, finish compares it (§7.1 step 4)
    project_id: ProjectIdStr | None = None   # None: core.settings projects.default
    request: Annotated[str, Field(max_length=1024)] | None = None   # the ingest caption: it starts a run (New never
                                             # sends one: its files go into its own run, §6.5; R3-2)
    staged: bool = Field(default=False, exclude_if=lambda v: not v)   # §32 (2026-11-26): New's attachment, its request to
                                             # follow: Ingest.staged, no data card run; never with request. Left out of the
                                             # stored request when false, so an unstaged upload's <id>.json is unchanged

    @field_validator("file_name")
    @classmethod
    def _plain_name(cls, value: str) -> str:           # NFC is Frozen's; "Cc" is C0, DEL and C1
        if value.startswith(".") or any(c in "/\\" or unicodedata.category(c) == "Cc" for c in value):
            raise ValueError('file_name holds no "/", "\\", control character or leading "."')
        return value

    @model_validator(mode="after")
    def _staged_alone(self) -> UploadIn:
        if self.staged and self.request is not None:
            raise ValueError("a staged upload takes no request: its run follows from New")
        return self


class UploadFile(Frozen):                    # RunFile's four fields (payloads.py:315-319), with a ref §4 may withhold:
    ref: str | None                          # art://<project>/sha256/<hex>; None under local_only, judged by the upload's
                                             # project and every run that binds the file (§4; C6-1)
    file_name: str
    media_type: str
    size_bytes: int


class UploadOut(Frozen):
    upload_id: UploadIdStr                   # "up_" + the ULID-shaped hash of "api:upload:<Idempotency-Key>" (§7.1)
    file_name: str                           # the owner's name; stored as safe_name(file_name) (§7.1)
    size_bytes: int
    received: int                            # bytes stored: the next chunk's offset
    chunk_bytes: int = 8_388_608
    status: Literal["open", "finished"]
    expires_at: AwareDatetime
    command_id: int | None = None            # the ingest command, once finished
    file: UploadFile | None = None           # once finish has hashed it: media type by suffix from DROP_MEDIA_TYPES; the
                                             # console shows the ref's hex (L8 compares it); a new run names the upload by
                                             # upload_id (StartRunIn.uploads), never by this ref (S3-1)
    withheld: tuple[str, ...] = ()           # "file.ref" (§4; C6-1)
    columns: tuple[ColumnChoice, ...] = ()   # §32.11 (2026-11-26): the upload's profiled columns as §32.3 lists them (an
                                             # alias under redacted); read from its profile, never its rows; no event
    columns_state: Literal["listed", "not_profiled", "withheld:local_only"] | None = None   # None while open


class RecipeEntry(Frozen):
    area: str                                # the folder of recipes/<area>/<id>.md (M5b.md:538)
    recipe: dict[str, Json]                  # M5b §9.1's Recipe JSON; M7-12's route validates it against Recipe (M5-9)


class RecipeList(Frozen):
    recipes: tuple[RecipeEntry, ...]


class RecipeView(Frozen):
    area: str
    recipe: dict[str, Json]
    body_html: str                           # the five sections through render.py


OpsBanner = Literal["judge_same_family", "tracing_export_failing", "tracing_skipped_policy", "eta_out_of_band",
                    "mlflow_backlog", "eta_service_down"]
class OpsCost(Frozen):
    group: Literal["provider", "model", "role", "agent", "kind", "population"]
    name: str
    usd: float
    estimated: bool                          # a committed row of the group was a price estimate (core.ledger.estimated)
class OpsLatency(Frozen):
    role: str
    model: str
    agent: str
    calls: int
    ok_calls: int
    p50_ms: float | None
    p95_ms: float | None
class OpsCache(Frozen):
    provider: str
    model: str
    prompt_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    ratio: float | None                      # None: no cache token reported in the window
class OpsCount(Frozen):
    name: str                                # a v_errors class, a v_degradations name or a v_ds_signals signal
    n: int
class OpsCheck(Frozen):
    check_id: str
    passed: int
    warned: int
    failed: int
class OpsGate(Frozen):
    gate_kind: GateKind
    opened: int
    by_owner: int
    automatic: int
    timed_out: int
    rejected: int
    open_now: int
    p50_wait_s: float | None                 # owner-decided gates only
    p90_wait_s: float | None
class OpsEta(Frozen):                        # production population (v_eta_coverage)
    family: str
    n: int
    coverage_50: float | None
    coverage_80: float | None
    log_error: float | None
    sharpness: float | None
    prior_share: float | None                # share of the family's predictions on a prior basis
class OpsEtaGate(Frozen):                    # v_eta_recent
    n: int
    coverage_80: float | None
    in_band: bool | None                     # None while n < 200 (diag)
class OpsSandbox(Frozen):
    profile: str
    executions: int
    oom_kills: int
    timeouts: int
    p50_ms: float | None
    p95_ms: float | None
    p50_queued_ms: float | None
class OpsKnowledge(Frozen):
    tool: str
    calls: int
    errors: int
    p50_ms: float | None
    p95_ms: float | None
class OpsCoverage(Frozen):
    route: str
    covered: int
    partial: int
    gap: int
class OpsLink(Frozen):                       # "open Phoenix/MLflow (desktop)", MINIAPP_APP_FLOW.md:203
    name: Literal["phoenix", "mlflow"]
    url: Literal["http://127.0.0.1:6006", "http://127.0.0.1:5000"]   # loopback only: useful on the PC's desktop
class OpsMetrics(Frozen):
    days: int                                # 1..90
    since: AwareDatetime                     # now() - days, database clock
    window_usd: float                        # every usd kind, committed, in the window
    month_usd: float                         # the same since the UTC month began
    cost: tuple[OpsCost, ...]                # every group with usd > 0, largest first, at most 20 per group
    latency: tuple[OpsLatency, ...]          # the 20 (role, model, agent) with the most calls; window percentiles
    cache: tuple[OpsCache, ...]
    errors: tuple[OpsCount, ...]
    degradations: tuple[OpsCount, ...]
    checks: tuple[OpsCheck, ...]             # the 30 check ids with the most events, then the rest summed as "other"
    gates: tuple[OpsGate, ...]
    eta: tuple[OpsEta, ...]
    eta_gate: OpsEtaGate
    sandbox: tuple[OpsSandbox, ...]
    knowledge: tuple[OpsKnowledge, ...]
    coverage: tuple[OpsCoverage, ...]
    signals: tuple[OpsCount, ...]
    banners: tuple[OpsBanner, ...]           # §9.3's rules
    links: tuple[OpsLink, ...]               # each present while its probe is up
