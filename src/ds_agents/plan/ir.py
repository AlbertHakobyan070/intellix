"""The Plan IR: frozen pydantic models (docs/contracts/M1.md sections 2.1-2.3 and 2.8).

Contract:
- Every model is a `Frozen` (frozen, no extra fields); lists are tuples. Every `str` of a model's input is NFC-normalised at
  construction, dict keys included, so what is stored is what is hashed. For the same reason construction refuses a lone
  surrogate in any str of the input (a key too: pydantic dumps one as U+FFFD) and a set or frozenset (it would become a tuple
  in hash order); both are `ValidationError`s raised by `canonical.nfc`.
- `Json` is the recursive JSON value type; a float must be finite, an int within I-JSON (|n| <= 2**53 - 1) and a string free
  of lone surrogates. Floats are finite everywhere in the IR.
- Model validators check field formats, ranges and the sort/uniqueness rules the contract marks, nothing more. Plan-level rules
  (acyclic, ids unique, every input bound, ...) are the validator codes V001-V016 of M3.
- A choose `OwnerAsk` may be late-bound (`options_from`, M5-6b): its options are read at run time from an input.
- `PlanRevision.selection` (M7 §32.6) records how the cookbooks were chosen: `classified` (the default, left out of the digest
  at its default) or `owner_pinned` (the owner pinned the cookbook; inside the digest, a recorded choice, D7). It is left out
  of a dump at its default, so an unpinned plan's stored IR and every golden that dumps one stay byte-equal.
- `Preregistration.rows_seen_before_lock` (M7 §32.9, M4b Revision 30 item 4) is the sorted names of the run's inputs whose rows
  the owner viewed before the lock: a fact about the owner, not an analysis choice. Left out of a dump (and so of the digest)
  at its default `()`, so every stored IR and digest without it is unchanged.
- The condition AST (`Cond`, section 2.6) lives here because `Step.when` needs it; `ds_agents.plan.conditions` re-exports it
  and adds the parser, the renderer and the evaluator.

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .canonical import MAX_SAFE_INT, nfc

# --- identifier patterns (section 2.1) -------------------------------------------------------------------------------------

_ULID = r"[0-9A-HJKMNP-TV-Z]{26}"                       # Crockford base32
_PROJECT = r"[a-z0-9][a-z0-9-]{1,39}"
_STEP = r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+"
_NAME = r"[a-z][a-z0-9_]*"

RUN_ID = rf"^run_{_ULID}$"
PROJECT_ID = rf"^{_PROJECT}$"
STEP_ID = rf"^{_STEP}$"                                  # and at most 128 characters
NAME = rf"^{_NAME}$"
SHA256 = r"^[0-9a-f]{64}$"
IMAGE_DIGEST = r"^sha256:[0-9a-f]{64}$"
SCHEMA_ID = r"^[a-z][a-z0-9_]*\.v[0-9]+$"
CHECK_ID = r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$"
TOOL_NAME = r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$"
ALIAS = rf"^art://{_PROJECT}/run_{_ULID}/(?:_run|{_STEP})/{_NAME}$"
SEMVER = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
GATE_ID = r"^gate_[0-9A-HJKMNP-TV-Z]{26}$"
# not named in the table of section 2.1, but fixed by the contract's comments and COOKBOOKS 2.1
COOKBOOK_ID = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"      # "<area>.<name>"
DESK = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"             # "<agent>.<desk>"
RUN_ALIAS = rf"^art://{_PROJECT}/run_{_ULID}/_run/{_NAME}$"                  # a RunInput's alias: step segment "_run"
# an alias or an identity (section 6)
ARTIFACT_REF = rf"^art://{_PROJECT}/(?:run_{_ULID}/(?:_run|{_STEP})/{_NAME}|sha256/[0-9a-f]{{64}})$"
CLAIM_SOURCE = rf"^(?:{ARTIFACT_REF[1:-1]}(?:#.*)?|evidence:[0-9a-f]{{64}}:.+)$"
DECIDED_BY = r"^(owner:[0-9]+|auto:[a-z0-9_.-]+|timeout)$"
HYPOTHESIS_ID = r"^H[0-9]+$"
PROMPT_NAME = r"^(?:charter:[a-z_]+|desk:[a-z_]+\.[a-z0-9_]+|critic:(?:plan|results|grounding)|protocol)$"
ON_EXHAUSTED = r"^(replan|skip|ask_owner|abort|degrade:[a-z][a-z0-9_]*)$"

RunIdStr = Annotated[str, Field(pattern=RUN_ID)]
ProjectIdStr = Annotated[str, Field(pattern=PROJECT_ID)]
StepIdStr = Annotated[str, Field(pattern=STEP_ID, max_length=128)]
NameStr = Annotated[str, Field(pattern=NAME)]
Sha256Str = Annotated[str, Field(pattern=SHA256)]
ImageDigestStr = Annotated[str, Field(pattern=IMAGE_DIGEST)]
SchemaIdStr = Annotated[str, Field(pattern=SCHEMA_ID)]
CheckIdStr = Annotated[str, Field(pattern=CHECK_ID)]
ToolNameStr = Annotated[str, Field(pattern=TOOL_NAME)]
SemverStr = Annotated[str, Field(pattern=SEMVER)]
GateIdStr = Annotated[str, Field(pattern=GATE_ID)]
CookbookIdStr = Annotated[str, Field(pattern=COOKBOOK_ID)]

NonNegFloat = Annotated[float, Field(ge=0, allow_inf_nan=False)]
UnitFloat = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
OpenUnitFloat = Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
NonNegInt = Annotated[int, Field(ge=0)]
PosInt = Annotated[int, Field(ge=1)]

# --- Json and Frozen (section 2.1) -----------------------------------------------------------------------------------------


def _check_json(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("a float must be finite")
    elif isinstance(value, int):
        if abs(value) > MAX_SAFE_INT:
            raise ValueError("an int must satisfy |n| <= 2**53 - 1")
    elif isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError("a string must not contain a lone surrogate") from error
    return value


type Json = Annotated[str | int | float | bool | None | tuple[Json, ...] | dict[str, Json], AfterValidator(_check_json)]


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        # model instances are left as they are: they were normalised when they were built
        return nfc(data) if isinstance(data, dict) else data


# --- literal types and artifact kinds (section 2.2) ------------------------------------------------------------------------

SideEffect = Literal["L0", "L1", "L2", "L3", "L4"]
StepKind = Literal["agent_task", "tool", "knowledge", "gate", "map", "reduce", "free"]
AgentId = Literal["intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic"]
OnFail = Literal["retry", "degrade", "gate", "abort", "warn"]
Tier = Literal["T0", "T1", "T2", "T3"]                  # the run tier (not the engines tier)
DataPolicy = Literal["cloud_ok", "redacted", "local_only"]
ResourceClass = Literal["interactive", "batch", "gpu", "argus"]
Multiplicity = Literal["none", "holm", "hochberg", "bonferroni", "benjamini_hochberg", "benjamini_yekutieli"]
StopRule = Literal["fixed_horizon", "sequential_msprt", "bayesian_expected_loss"]

ArtifactKind = Literal[                                  # closed; later milestones add members, never rename
    "dataset.tabular", "table.parquet", "result.json", "spec.json", "profile.json", "method_choice.json", "report.md",
    "figure.png", "model.sklearn", "model.sklearn_pipeline", "notebook.ipynb", "evidence.json", "ddl.sql",
    "engines_snapshot.json", "file.blob", "report.html", "report.pdf",
    "table_preview.json",                                # M7 section 32.8
]
# M7 sections 32.8 and 32.14.3 (5.2, 5.3): kinds only profiler.profile's fixed cell (a tool step) writes. An agent step's submit
# refuses a declared output of one (engine/runtime.py), a free step with one is C011 (plan/compiler.py), and sandbox.exec
# refuses a collect under one (tools/sandbox_tools.py).
PROFILER_ONLY_KINDS: frozenset[str] = frozenset({"profile.json", "table_preview.json"})

# --- the condition AST (section 2.6) ---------------------------------------------------------------------------------------

KEYWORDS = frozenset({"and", "or", "not", "in", "exists", "is", "null", "true", "false"})
COND_PATH = r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"


def _not_a_keyword(path: str) -> str:
    if path in KEYWORDS:
        raise ValueError(f"{path!r} is a keyword: as a path it would render as one")
    return path


def _quotable(text: str) -> str:
    if "'" in text and '"' in text:
        raise ValueError("a string literal cannot hold both kinds of quote: the grammar has no escapes")
    return text


CondPathStr = Annotated[str, Field(pattern=COND_PATH), AfterValidator(_not_a_keyword)]
QuotableStr = Annotated[str, AfterValidator(_quotable)]
CondLiteral = QuotableStr | FiniteFloat | bool | None   # numbers parse to float, as in the reference; never inf or NaN


class CondBool(Frozen):
    op: Literal["and", "or"]
    args: Annotated[tuple[Cond, ...], Field(min_length=2)]


class CondNot(Frozen):
    op: Literal["not"]
    arg: Cond


class CondCmp(Frozen):
    op: Literal["==", "!=", "<", "<=", ">", ">="]
    path: CondPathStr
    value: CondLiteral


class CondIn(Frozen):
    op: Literal["in", "not_in"]
    path: CondPathStr
    values: Annotated[tuple[CondLiteral, ...], Field(min_length=1)]


class CondRange(Frozen):
    op: Literal["in_range", "not_in_range"]
    path: CondPathStr
    lo: FiniteFloat | None                              # None = unbounded (-inf)
    hi: FiniteFloat | None                              # None = unbounded (+inf)
    lo_inc: bool                                        # an unbounded side always has inc False
    hi_inc: bool

    @model_validator(mode="after")
    def _check(self) -> CondRange:
        if self.lo is not None and self.hi is not None and self.lo > self.hi:
            raise ValueError("the range is empty: lo is above hi")
        if (self.lo is None and self.lo_inc) or (self.hi is None and self.hi_inc):
            raise ValueError("an unbounded side is never inclusive")
        return self


class CondPath(Frozen):
    op: Literal["exists", "is_null", "is_not_null"]
    path: CondPathStr


class CondConst(Frozen):
    op: Literal["const"]
    value: bool


Cond = Annotated[CondBool | CondNot | CondCmp | CondIn | CondRange | CondPath | CondConst, Field(discriminator="op")]

CondBool.model_rebuild()
CondNot.model_rebuild()

# --- steps (section 2.3) ---------------------------------------------------------------------------------------------------


class ArtifactContract(Frozen):
    name: NameStr
    kind: ArtifactKind
    schema_id: SchemaIdStr | None = None                # cookbook "schema:" or "contract:"
    optional: bool = False
    deliverable: bool = False


class InputBinding(Frozen):
    name: NameStr
    source: str                                         # "run.<NAME>" | "<STEP_ID>.<NAME>" (split at the last dot)
    optional: bool = False

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        head, dot, tail = value.rpartition(".")
        step_ok = re.fullmatch(STEP_ID, head) is not None and len(head) <= 128
        if not (dot and re.fullmatch(NAME, tail) and (head == "run" or step_ok)):
            raise ValueError("a source is 'run.<NAME>' or '<STEP_ID>.<NAME>'")
        return value


class CheckSpec(Frozen):
    id: CheckIdStr
    args: dict[str, Json] = {}                          # unresolved "$steps.*" references stay strings (M3)
    on_fail: OnFail = "retry"


class CriticSpec(Frozen):
    rubric: str
    min_score: UnitFloat = 0.7
    blocking: bool = False


class Budget(Frozen):
    usd: NonNegFloat
    tokens: NonNegInt
    wall_s: NonNegInt
    tool_calls: NonNegInt = 30
    sandbox_cpu_s: NonNegInt = 0


class RetryPolicy(Frozen):
    max_attempts: PosInt = 2
    on: tuple[Literal["transient", "acceptance_failed", "timeout", "oom"], ...] = ("transient", "acceptance_failed")
    fresh_context: bool = True
    larger_profile_on_oom: bool = True


class GateSpec(Frozen):
    when: Literal["before", "after"]
    kind: Literal["approve_l2", "approve_l3", "confirm_l4", "review", "phase"]
    prompt: str
    default: Literal["approve", "reject"] = "reject"
    timeout_s: PosInt = 86_400

    @model_validator(mode="after")
    def _confirm_l4_rejects_by_default(self) -> GateSpec:
        if self.kind == "confirm_l4" and self.default != "reject":
            raise ValueError("a confirm_l4 gate defaults to reject")
        return self


class ToolGrant(Frozen):
    name: ToolNameStr
    level: SideEffect
    args: dict[str, Json] = {}                          # e.g. {"allow_hosts": ("api.example.org",)}


class OwnerAsk(Frozen):
    kind: Literal["approve", "question", "choose"]
    prompt: str
    fields: tuple[NameStr, ...] = ()                    # question: the param NAMEs the answer fills
    options: tuple[str, ...] = ()                       # choose: the option ids, at least two
    default: Json = None                                # approve: "approve" | "reject"; question: {field: value} within fields;
                                                        # choose: one of options or None
    timeout_s: PosInt = 86_400
    options_from: NameStr | None = None                 # choose: the NAME of an input bound to a tables.evaluate
                                                        # output (late-bound, M5-6b); then options is () and default None

    @model_validator(mode="after")
    def _default_fits_the_kind(self) -> OwnerAsk:
        if self.options_from is not None:
            if self.kind != "choose" or self.options or self.default is not None:
                raise ValueError("options_from belongs to a choose ask with no options and no default")
        elif self.kind == "approve":
            if self.default not in ("approve", "reject"):
                raise ValueError("an approve ask needs the default 'approve' or 'reject'")
        elif self.kind == "question":
            if not isinstance(self.default, dict) or not set(self.default) <= set(self.fields):
                raise ValueError("a question's default is a {field: value} mapping with keys within fields")
        else:
            if len(self.options) < 2:
                raise ValueError("a choose ask needs at least two options")
            if self.default is not None and self.default not in self.options:
                raise ValueError("a choose ask's default is one of its options or None")
        return self


class EtaPrior(Frozen):
    p50_s: NonNegFloat
    p80_s: NonNegFloat

    @model_validator(mode="after")
    def _ordered(self) -> EtaPrior:
        if self.p80_s < self.p50_s:
            raise ValueError("p80_s must be at least p50_s")
        return self


class Origin(Frozen):
    cookbook: CookbookIdStr
    version: SemverStr
    step: NameStr                                       # the step id inside the cookbook


class Step(Frozen):
    id: StepIdStr
    title: str
    kind: StepKind
    agent: AgentId | None = None                        # None for tool and gate steps run by services
    desk: Annotated[str, Field(pattern=DESK)] | None = None
    skills: tuple[str, ...] = ()
    origin: Origin | None = None
    when: Cond | None = None                            # late-bound condition; false -> skipped (M3)
    tool: ToolNameStr | None = None                     # kind "tool": the service it runs
    args: dict[str, Json] = {}                          # kind "tool": the service's arguments; "$" references stay strings
    ask: OwnerAsk | None = None                         # kind "gate": required there, None elsewhere
    depends_on: tuple[StepIdStr, ...] = ()
    inputs: tuple[InputBinding, ...] = ()
    outputs: tuple[ArtifactContract, ...] = ()
    tools: tuple[ToolGrant, ...] = ()
    side_effect_max: SideEffect = "L1"
    checks: tuple[CheckSpec, ...] = ()
    critic: CriticSpec | None = None
    budget: Budget
    retry: RetryPolicy = RetryPolicy()
    on_exhausted: Annotated[str, Field(pattern=ON_EXHAUSTED)] = "replan"
    gate: GateSpec | None = None
    resource: ResourceClass = "batch"
    confirmatory: bool = False                          # bound by the pre-registration
    requires_lock: bool = False                         # the pre-registration lock point (COOKBOOKS 1.2); enforced by M5
    map_over: NameStr | None = None                     # kind "map": the list input to fan out over
    map_item: NameStr | None = None                     # kind "map": the item variable
    eta_prior: EtaPrior | None = None

    @model_validator(mode="after")
    def _a_gate_step_has_an_ask(self) -> Step:
        if (self.kind == "gate") != (self.ask is not None):
            raise ValueError("a step of kind 'gate' has an ask, and no other step has one")
        late = self.ask is not None and self.ask.options_from is not None
        if late and [o.kind for o in self.outputs] != ["method_choice.json"]:
            raise ValueError("a late-bound gate declares exactly one output, of kind method_choice.json")
        return self


# --- pre-registration, choices, pins, inputs, policy -----------------------------------------------------------------------


class Hypothesis(Frozen):
    id: Annotated[str, Field(pattern=HYPOTHESIS_ID)]
    claim: str
    family: str                                         # may stay a "$steps.*" reference until the lock point
    sided: Literal["two", "one_greater", "one_less"] = "two"
    alpha: OpenUnitFloat | None = None                  # per-hypothesis override; None -> the block's alpha


class Preregistration(Frozen):
    primary_metric: str
    hypotheses: tuple[Hypothesis, ...] = ()
    alpha: OpenUnitFloat = 0.05
    multiplicity: Multiplicity = "holm"
    stop_rule: StopRule = "fixed_horizon"
    cv_scheme: str | None = None                        # may stay a "$steps.*" reference until the lock point
    baselines: tuple[str, ...] = ()
    guardrails: tuple[str, ...] = ()
    holdout_fingerprint: str | None = None              # SHA256 over the sorted holdout row keys, or a "$steps.*" reference
    exploratory_allowed: bool = True
    outcome_blind_profile: bool = True
    locked: dict[str, Json] = {}                        # every other key a cookbook's block locks; in the digest (D7)
    rows_seen_before_lock: tuple[NameStr, ...] = Field(default=(), exclude_if=lambda v: v == ())   # M7 §32.9: a fact, sorted

    @field_validator("hypotheses")
    @classmethod
    def _hypothesis_ids_are_unique(cls, value: tuple[Hypothesis, ...]) -> tuple[Hypothesis, ...]:
        ids = [h.id for h in value]
        if len(set(ids)) < len(ids):                    # M5a Revision 10 (3): a duplicate id would hide a change from the diff
            raise ValueError(f"hypothesis ids repeat: {sorted({i for i in ids if ids.count(i) > 1})}")
        return value

    @field_validator("holdout_fingerprint")
    @classmethod
    def _resolved_fingerprint_is_sha256(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("$steps.") and re.fullmatch(SHA256, value) is None:
            raise ValueError("a resolved holdout_fingerprint is a SHA256 (an unresolved one is a '$steps.*' reference)")
        return value


class MethodChoice(Frozen):
    # the reference evaluator's record (skills/_shared/decision_table.py, DecisionTable.evaluate), field for field
    table: str
    digest: Sha256Str
    rule_id: str
    selected: dict[str, str]
    alternatives: tuple[dict[str, str], ...]
    rule_or_rationale: str
    why_not: str
    source: str
    tie: bool
    options: tuple[str, ...]
    missing_inputs: tuple[str, ...]
    # the IR's provenance
    choice_id: str                                      # unique within the plan: "<STEP_ID>:<table>"
    inputs: dict[str, Json]
    decided_by: Literal["table", "llm", "owner", "timeout_default", "replan"]
    chosen: str | None = None                           # on a tie: the option picked; None when decided_by == "table"

    @field_validator("choice_id")
    @classmethod
    def _step_id_colon_table(cls, value: str) -> str:
        step, colon, table = value.partition(":")
        if not (colon and table and re.fullmatch(STEP_ID, step) and len(step) <= 128):
            raise ValueError("a choice_id is '<STEP_ID>:<table>'")
        return value

    @model_validator(mode="after")
    def _the_table_picks_nothing(self) -> MethodChoice:
        if self.decided_by == "table" and self.chosen is not None:
            raise ValueError("chosen is None when the table decided")
        return self


class Pins(Frozen):
    engines_snapshot: Sha256Str
    cookbooks: tuple[tuple[CookbookIdStr, SemverStr, Sha256Str], ...]      # (id, SEMVER, SHA256), sorted by id, ids unique
    skills: tuple[tuple[str, Sha256Str], ...]                              # (pack, SHA256), sorted, unique
    tables: tuple[tuple[str, Sha256Str], ...]                              # (table key, SHA256), sorted, unique
    images: tuple[tuple[str, ImageDigestStr], ...]                         # (name, IMAGE_DIGEST), sorted, unique
    seed_root: Annotated[int, Field(ge=0, le=MAX_SAFE_INT)]
    # M5a section 2: prompt digests by name ("charter:<agent>", "desk:<agent>.<desk>", "critic:<plan|results|grounding>",
    # "protocol"); defaulted, so a plan compiled without them keeps its digest
    prompts: tuple[tuple[Annotated[str, Field(pattern=PROMPT_NAME)], Sha256Str], ...] = ()

    @field_validator("cookbooks", "skills", "tables", "images", "prompts")
    @classmethod
    def _sorted_by_first_element_and_unique(cls, value: tuple[tuple[str, ...], ...]) -> tuple[tuple[str, ...], ...]:
        keys = [item[0] for item in value]
        if keys != sorted(set(keys)):
            raise ValueError("entries must be sorted by their first element, which must be unique")
        return value


class RunInput(Frozen):
    name: NameStr
    kind: ArtifactKind
    sha256: Sha256Str
    alias: Annotated[str, Field(pattern=RUN_ALIAS)]     # ALIAS with the step segment "_run"


class GatePolicy(Frozen):
    auto_approve_max_usd: NonNegFloat
    auto_approve_max_level: Literal["L0", "L1", "L2"] = "L1"   # L3/L4 are never auto-approved (D17)
    degrade_banner_after: NonNegInt = 2
    auto_approve_confirmatory: bool = False             # M5a section 2: a passing review may auto-approve a confirmatory plan
    report_auto_window_s: NonNegInt | None = 0          # the report gate's auto-approve window; None never auto-approves


class PlanRevision(Frozen):
    schema_v: Literal[1] = 1
    run_id: RunIdStr
    project: ProjectIdStr
    revision: PosInt
    parent_revision: PosInt | None                      # None or 1 <= parent_revision < revision
    reason: str
    tier: Tier
    goal: str
    success_criteria: tuple[str, ...]
    data_policy: DataPolicy
    pins: Pins
    params: dict[str, Json]
    inputs: tuple[RunInput, ...]                        # sorted by name, names unique
    budgets: Budget
    policy: GatePolicy
    preregistration: Preregistration | None
    choices: tuple[MethodChoice, ...] = ()              # sorted by choice_id, unique
    steps: tuple[Step, ...]                             # plan order (a scheduling tie-break, M3); order is meaningful
    # M7 §32.6: how the cookbooks were chosen; left out of a dump at its default, so an unpinned plan dumps as before
    selection: Literal["classified", "owner_pinned"] = Field(default="classified", exclude_if=lambda v: v == "classified")

    @model_validator(mode="after")
    def _revision_and_sorted_collections(self) -> PlanRevision:
        if self.parent_revision is not None and self.parent_revision >= self.revision:
            raise ValueError("parent_revision must be below revision")
        names = [i.name for i in self.inputs]
        if names != sorted(set(names)):
            raise ValueError("inputs must be sorted by name, names unique")
        ids = [c.choice_id for c in self.choices]
        if ids != sorted(set(ids)):
            raise ValueError("choices must be sorted by choice_id, ids unique")
        return self


# --- run-time types (section 2.8) ------------------------------------------------------------------------------------------

GateKind = Literal["plan", "report", "phase", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation",
                   "method_choice", "argus_plan"]       # exactly the core.gates.kind CHECK
GateStatus = Literal["open", "approved", "edited", "rejected", "expired", "cancelled"]


class Capacity(Frozen):
    per_class: dict[ResourceClass, NonNegInt]           # all four classes present: the most steps of a class one run starts
    max_parallel_steps: PosInt = 3                      # D3: at most 3 parallel steps per run

    @field_validator("per_class")
    @classmethod
    def _all_four_classes(cls, value: dict[str, int]) -> dict[str, int]:
        missing = [name for name in get_args(ResourceClass) if name not in value]
        if missing:
            raise ValueError(f"per_class lacks {missing}")
        return value


DEFAULT_CAPACITY = Capacity(per_class={"interactive": 1, "batch": 3, "gpu": 1, "argus": 1})     # ADR-0001 item 9


class GateDecision(Frozen):
    gate_id: GateIdStr
    action: Literal["approve", "edit", "reject", "choose"]
    decided_by: Annotated[str, Field(pattern=DECIDED_BY)]
    payload_sha256: Sha256Str                           # SHA256 of the payload the decider saw; a stale one is a conflict
    changes: dict[str, Json] | None = None              # required for "edit", absent otherwise
    feedback: str | None = None
    option: str | None = None                           # required for "choose", absent otherwise

    @model_validator(mode="after")
    def _changes_for_edit_and_option_for_choose(self) -> GateDecision:
        if (self.action == "edit") != (self.changes is not None):
            raise ValueError("changes are required for the action 'edit' and absent otherwise")
        if (self.action == "choose") != (self.option is not None):
            raise ValueError("option is required for the action 'choose' and absent otherwise")
        return self


_ACTIONS_OF_STATUS = {
    "approved": {"approve", "choose"},
    "edited": {"edit"},
    "rejected": {"reject"},
    "expired": {"approve", "reject", "choose"},         # the gate's default action ("choose_default" is "choose")
}


class GateState(Frozen):
    gate_id: GateIdStr
    kind: GateKind
    step_id: StepIdStr | None                           # None for plan, report and phase gates
    status: GateStatus
    deadline_at: AwareDatetime | None                   # database clock (ADR-0001 item 5); naive datetimes are rejected
    decision: GateDecision | None = None                # None while "open" and for "cancelled"; set for every other status

    @model_validator(mode="after")
    def _status_and_decision_agree(self) -> GateState:
        decision = self.decision
        if self.status in ("open", "cancelled"):
            if decision is not None:
                raise ValueError(f"a {self.status} gate has no decision")
            return self
        if decision is None:
            raise ValueError(f"a {self.status} gate has a decision")
        if decision.action not in _ACTIONS_OF_STATUS[self.status]:
            raise ValueError(f"the action {decision.action!r} does not give the status {self.status!r}")
        if (self.status == "expired") != (decision.decided_by == "timeout"):
            raise ValueError("a timeout gives the status 'expired' and only a timeout does")
        if self.kind == "confirm_l4":
            if self.status == "approved" and not decision.decided_by.startswith("owner:"):
                raise ValueError("a confirm_l4 gate is approved only by the owner")
            if self.status == "edited":
                raise ValueError("a confirm_l4 gate is never edited")
            if self.status == "expired" and decision.action != "reject":
                raise ValueError("a confirm_l4 gate defaults to reject, so its timeout rejects")
        return self


class OutputClaim(Frozen):
    name: NameStr                                       # the ArtifactContract name
    ref: Annotated[str, Field(pattern=ARTIFACT_REF)]    # the ALIAS or identity (art://<project>/sha256/<hex>) it wrote
    note: Annotated[str, Field(max_length=140)] = ""


class Claim(Frozen):
    id: NameStr                                         # unique within the Submit
    text: str
    kind: Literal["number", "fact", "method", "interpretation"]
    value: FiniteFloat | None = None                    # kind "number": the value stated; None otherwise
    sources: tuple[Annotated[str, Field(pattern=CLAIM_SOURCE)], ...] = ()    # "art://...[#<locator>]" or "evidence:<sha>:<item>"

    @model_validator(mode="after")
    def _only_a_number_has_a_value(self) -> Claim:
        if (self.kind == "number") != (self.value is not None):
            raise ValueError("a claim of kind 'number' states a value and no other kind does")
        return self


class Credibility(Frozen):
    base: NonNegFloat
    freshness: NonNegFloat = 1.0
    corroboration: NonNegFloat = 1.0
    verdict: NonNegFloat = 1.0
    cap: UnitFloat | None = None                        # e.g. 0.5 for an unjudged ARGUS finding (D15)
    score: FiniteFloat

    @model_validator(mode="after")
    def _score_is_the_capped_product(self) -> Credibility:
        expected = min(1.0, 1.0 if self.cap is None else self.cap, self.base * self.freshness * self.corroboration * self.verdict)
        if abs(self.score - expected) > 1e-9:
            raise ValueError(f"score must be min(1, cap, base * freshness * corroboration * verdict) = {expected}")
        return self


class Conflict(Frozen):
    id: str                                             # unique within its bundle
    items: tuple[str, ...]                              # the EvidenceItem ids in conflict, at least two, unique
    rule: Literal["data", "time_sensitive", "notation", "method"]
    status: Literal["open", "resolved"]
    winner: str | None = None                           # "resolved": the item that prevails (one of items)
    default: str | None = None                          # rule "method": the default the owner is offered (one of items)
    resolution: str = ""                                # required when "resolved": which rule decided it and how
    note: str = ""

    @model_validator(mode="after")
    def _items_winner_default_resolution(self) -> Conflict:
        if len(self.items) < 2 or len(set(self.items)) != len(self.items):
            raise ValueError("items are at least two and unique")
        for name in ("winner", "default"):
            if getattr(self, name) is not None and getattr(self, name) not in self.items:
                raise ValueError(f"{name} is one of items")
        if self.status == "resolved" and (self.winner is None or not self.resolution):
            raise ValueError("a resolved conflict names its winner and says how it was resolved")
        return self
