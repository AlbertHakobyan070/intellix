"""The plan compiler (docs/contracts/M3a.md section 4; M3a-D7 to D19, D24, D38, D39, D40, D43, D46).

Contract:
- `compile_plan(request, catalogue, context)` turns a `PlannerSelection` (cookbook ids with param values, plus free steps) into a
  `PlanRevision`, or says why not. The result is `Compiled` (the plan, its `plan_digest`, warnings), `NeedsAnswers` (the questions
  the owner must answer, then compile again with `CompileRequest.answers`), `NeedsChoice` (T2 and T3 only, below) or `Invalid`
  (violations, sorted by code, step and message). It is pure and deterministic: no I/O, no clock, no randomness, no LLM, no
  output order that depends on a set or on the hash seed. The same request, catalogue content and context give the same bytes.
- M5a 9.1 (Revision 16, M5-3 ruling 13): at T2 and T3 stage 4 keeps a compile-time tie as built, and once stages 5 to 9 found no
  violation, every tie with no `CompileRequest.choices` entry gives `NeedsChoice`, its records sorted by `choice_id`; the caller
  resolves each with `select_method` and compiles again with them in `choices`. At T1 a tie stays in the plan.
- M5a 9.1's amendment of M3a 4.3 (Revision 16, M5-3 ruling 5), at T2 and T3: a recorded pick on a tie must equal
  `tables.resolved` of the built (or M3a-D39) record; a `replan` record of the built rule may change only `selected.test`, to
  that row's `out.fallback`; an `llm` or `timeout_default` record without a pick, and a rationale outside its `decided_by`'s
  form, are C007. T1 keeps M3a's rule.
- M5a 4.2 and 9.2 (Revision 16, M5-3 rulings 1, 2, 7, 14 to 16 and S1; Revision 13 ruling 23), at every tier: an acceptance entry
  for `stat.srm`, a `leak.*` id or `stat.prereg_followed` whose effective `on_fail` is not `gate` is C012; a cookbook output
  named `claims` or `checks` is C010 and a free step's is C011 (only the runtime writes them), as is a free step's
  `profile.json` or `table_preview.json` output (only `profiler.profile` writes them); a `tables.evaluate` input that
  reads anything but `$params`, `$profile` (never the arm labels) or a literal is C013; a confirmatory step whose agent may hold
  `prereg.deviate` gets that grant and, when it declares a `result.json` output other than `claims` and `checks`, the entry
  `stat.prereg_followed` (gate), unless it authored them. At T2 and T3 stage 6 also declares the runtime's optional `claims`
  and `checks` outputs (no schema id; a `tool` step gets `checks` when it has acceptance checks or a critic, Revision 18's M5-4
  ruling 11) and wires `critic.grounding`'s `claims_<k>` and `checks_<k>` inputs, numbered in plan
  order, and its `<name>_grounded` and `<name>_verify` outputs. `Pins.prompts` holds the request's digests of the prompt names
  the built steps use (`agents.prompts.step_prompts`); with no `prompts` it is `()`.
- M5-6b: a late-bound gate's `options_from` that is not bound to a `tables.evaluate` step's `method_choice.json` output is C014
  (every tier; stage 5, after the requires sources are resolved).
- Stages (section 4.3): 1 selection, 2 params (and parameter questions), 3 expand, 4 choose, 5 link, 6 policy, 7 budget and
  ETA, 8 assemble, 9 `validate_plan`. Stage 1 returns at its first violation, stage 2 at its first C003 or C004 and otherwise
  with the questions it found; stages 3 to 7 each collect every violation they find and the compile stops after the first of
  them that found any; stage 9 collects all of its violations.
- A pydantic error while the IR is built is a compiler bug: it propagates and is never turned into a violation. The one
  exception is the pre-registration, whose `ValidationError` is C009.
- Stage 5 binds a kept `requires` entry to the run input of its name, else the unique compatible earlier output, else (M4b
  Revision 29 ruling 2) the unique compatible run input; two or more compatible run inputs are C005 naming them, sorted.
- V004 (an incompatible artifact kind at link time) is built here, because a built plan keeps no kind on an input and
  `validate_plan` cannot see it.
- M7 §32.6 (UX-7): the plan records `selection: owner_pinned` exactly when `CompileRequest.selection` is a T1
  `PlannerSelection` whose `rationale` is `OWNER_PINNED` (intake's pinned path writes it; a gate edit and a replan recompile
  from that recorded selection, so every later revision keeps it), else `classified`. At T2 and T3 the rationale is the
  planner's text and is never read as a pin.
- M7 §32.9 (UX-9): `CompileRequest.rows_seen_before_lock` (the caller's `artifacts.rows_viewed` fact) is copied, sorted and
  without repeats, into the confirmatory `Preregistration` and nowhere else; at its default `()` no digest moves.
- M7 §32.7: `late_choices(plan, catalogue)` lists, for each `tables.evaluate` step stage 4 left to run time (its inputs hold a
  reference), `(step id, table key, candidates)`: every row, in table order, whose conditions on the step's literal inputs do
  not fail (nulls left out, as stage 4 passes them); a condition whose path meets a reference can match. Each candidate is
  `{"rule_id", "out.test" (else the table's first out column), "why_not"}`. No row is picked and no profile is read.

Pure. It reads no file: the catalogue was loaded by the caller."""
from __future__ import annotations

import copy
import datetime
import decimal
import fnmatch
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from ds_agents.agents.prompts import step_prompts
from ds_agents.engines.schema import EnginesSnapshot

from .canonical import MAX_SAFE_INT, digest, plan_digest, round_computed
from .catalogue import Catalogue
from .conditions import Cond, evaluate, parse, paths
from .content import (
    ArithmeticFailure,
    SubstitutionError,
    check_place,
    classify,
    interpolate,
    resolve_arithmetic,
)
from .cookbooks import AskSpec, BudgetSpec, EtaSpec, LoadedCookbook, StepSpec, _condition_problems
from .ir import (
    DESK,
    GATE_ID,
    NAME,
    PROFILER_ONLY_KINDS,
    STEP_ID,
    ArtifactContract,
    Budget,
    CheckSpec,
    CondBool,
    CondNot,
    CriticSpec,
    DataPolicy,
    EtaPrior,
    Frozen,
    GateSpec,
    Hypothesis,
    ImageDigestStr,
    InputBinding,
    Json,
    MethodChoice,
    NameStr,
    Origin,
    OwnerAsk,
    Pins,
    PlanRevision,
    Preregistration,
    ProjectIdStr,
    RetryPolicy,
    RunIdStr,
    RunInput,
    Sha256Str,
    Step,
    ToolGrant,
)
from .policy import PolicyContext
from .selection import PlannerSelection
from .tables import evaluate_table, next_alternative, parse_cell, resolved
from .validator import PlanViolation, engines_pin, validate_plan

__all__ = ["OWNER_PINNED", "CompileRequest", "CompileResult", "Compiled", "Invalid", "NeedsAnswers", "NeedsChoice",
           "ParamQuestion", "compile_plan", "late_choices"]

OWNER_PINNED = "owner_pinned"           # M7 §32.6: a T1 selection's rationale when the owner pinned the cookbook

_TIER_RANK = {"T1": 1, "T2": 2, "T3": 3}
_AGENT_RUN = ("agent_task", "knowledge", "map", "reduce", "free")
_LATE_ROOTS = ("steps", "inputs", "profile")
_FREE_AGENTS = ("analyst", "data_engineer", "researcher", "reporter")
_LEVEL_ORDER = ("L0", "L1", "L2", "L3", "L4")
_TABLE_PATH = re.compile(r"^skills/([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)/tables/([A-Za-z0-9_][A-Za-z0-9_.-]*\.csv)$")
_RUBRIC_PATH = re.compile(r"^skills/([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)/rubrics/[A-Za-z0-9_][A-Za-z0-9_.-]*\.md$")
_PROJECT_REF = re.compile(r"^\$project\.([a-z_][a-z0-9_]*)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DURATION = re.compile(
    r"^P(?=\d|T\d)(?:\d+Y)?(?:\d+M)?(?:\d+W)?(?:\d+D)?(?:T(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+(?:\.\d+)?S)?)?$")
_OFFSET_ALIAS = re.compile(r"^\d*[A-Za-z]+(-[A-Z]{3})?$")
_Z80 = Decimal("0.8416212335729143")
_Z90 = Decimal("1.2815515655446004")
_GROUNDING = "critic.grounding"
_REFERENCE = r"\$(params|inputs|steps|profile|prereg|project|run)(\.[a-z_][a-z0-9_]*)+"
_PREREG_NON_STRING = ("alpha", "multiplicity", "stop_rule", "sided", "baselines", "guardrails")
# the rationale forms of a recorded choice with no pick (M5a 10.5 and Revision 16, M5-3 ruling 5); tables.resolved owns the others
_REPLAN_RATIONALE = re.compile(f"replan:({STEP_ID[1:-1]}):[1-9][0-9]*")
_OWNER_RATIONALE = re.compile(f"owner:{GATE_ID[1:-1]}")
_RUNTIME_OUTPUTS = ("claims", "checks")                     # M5a 4.2: only the runtime writes these (Revision 16, M5-3 ruling 15)
_CLAIMING = ("agent_task", "free", "map", "reduce")          # M5a 4.2: the kinds that get `claims` and `checks` at T2 and T3
_PREREG = "stat.prereg_followed"
_TABLE_READ = "a decision table reads {}; only $params and $profile may feed one (ADR-0015 residual 6)"
_ARM_LABELS = "a decision table reads {}; arm labels may not feed one (ADR-0015 residual 6)"

# --- the public models (section 4.1) ---------------------------------------------------------------------------------------


class CompileRequest(Frozen):
    run_id: RunIdStr
    project: ProjectIdStr
    revision: Annotated[int, Field(ge=1)] = 1
    parent_revision: Annotated[int, Field(ge=1)] | None = None
    reason: str = "initial"
    goal: str
    success_criteria: tuple[str, ...] = ()
    data_policy: DataPolicy
    selection: PlannerSelection
    answers: dict[str, dict[str, Json]] = {}                # owner answers: cookbook id -> {param: value}
    choices: tuple[MethodChoice, ...] = ()                  # recorded choices; decided_by != "table"
    inputs: tuple[RunInput, ...] = ()                       # names unique; stage 8 sorts them
    project_settings: dict[str, Json] = {}                  # the $project.<field> and prefs.* source
    images: dict[str, ImageDigestStr] = {}                  # image name -> IMAGE_DIGEST
    engines: EnginesSnapshot                                # the resolved snapshot the run pins
    allow_draft: bool = False
    prompts: dict[str, Sha256Str] = {}                      # M5a 4.2: prompt name -> sha256, the caller's prompt_digests(...)
    rows_seen_before_lock: tuple[NameStr, ...] = ()        # M7 §32.9: artifacts.rows_viewed's fact, copied into the prereg

    @model_validator(mode="after")
    def _the_rules(self) -> CompileRequest:
        if self.parent_revision is not None and self.parent_revision >= self.revision:
            raise ValueError("parent_revision must be below revision")
        names = [i.name for i in self.inputs]
        if len(set(names)) != len(names):
            raise ValueError("input names must be unique")
        return self


class ParamQuestion(Frozen):
    cookbook: str
    param: str
    type: str                                               # the ParamSpec type
    prompt: str | None = None                               # a parameter-question gate step's prompt (interpolated)
    options: tuple[str, ...] = ()                           # enum values
    default: Json = None
    has_default: bool = False
    required: bool = True
    timeout_s: int | None = None                            # the gate step's timeout, else None


class Compiled(Frozen):
    status: Literal["compiled"] = "compiled"
    plan: PlanRevision
    digest: str                                             # plan_digest(plan)
    warnings: tuple[PlanViolation, ...] = ()


class NeedsAnswers(Frozen):
    status: Literal["needs_answers"] = "needs_answers"
    questions: Annotated[tuple[ParamQuestion, ...], Field(min_length=1)]    # sorted by (cookbook, param)


class NeedsChoice(Frozen):                                  # M5a 9.1: T2 and T3 only
    status: Literal["needs_choice"] = "needs_choice"
    choices: Annotated[tuple[MethodChoice, ...], Field(min_length=1)]       # unrecorded compile-time ties, by choice_id


class Invalid(Frozen):
    status: Literal["invalid"] = "invalid"
    violations: Annotated[tuple[PlanViolation, ...], Field(min_length=1)]   # sorted by (code, step or "", message)
    warnings: tuple[PlanViolation, ...] = ()


CompileResult = Annotated[Compiled | NeedsAnswers | NeedsChoice | Invalid, Field(discriminator="status")]


# --- small helpers ---------------------------------------------------------------------------------------------------------


class _Fail(Exception):
    """A violation found while one step or value was being built; the caller records it and goes on."""

    def __init__(self, code: str, message: str, step: str | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.step = code, message, step


def _v(code: str, step: str | None, message: str) -> PlanViolation:
    return PlanViolation(code=code, step=step, message=message)


def _sorted(violations: list[PlanViolation] | tuple[PlanViolation, ...]) -> tuple[PlanViolation, ...]:
    return tuple(sorted(set(violations), key=lambda v: (v.code, v.step or "", v.message)))


def _plain(value: Any) -> Any:
    """Tuples to lists, recursively (a copy): the IR stores tuples, while this module computes on lists."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def _first(table: tuple[tuple[str, str], ...], name: str) -> str | None:
    return next((value for pattern, value in table if fnmatch.fnmatchcase(name, pattern)), None)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _strings(item)]
    if isinstance(value, list | tuple):
        return [s for item in value for s in _strings(item)]
    return []


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_param_question(step: StepSpec, params: Mapping[str, Any]) -> bool:
    gate = step.gate
    return step.kind == "gate" and gate is not None and gate.kind == "question" and bool(gate.fields) and all(
        f in params for f in gate.fields)


def _late(cond: Cond) -> bool:
    return any(p.split(".")[0] in _LATE_ROOTS for p in paths(cond))


def _compat(producer: str, consumer: str) -> bool:
    return producer == consumer or (producer == "table.parquet" and consumer == "dataset.tabular")


# --- param typing (section 4.3 stage 2) ------------------------------------------------------------------------------------


def _scalar_problem(kind: str, value: Any) -> str | None:
    """Why `value` is not a `kind` (a non-list param type), or None. Ranges are checked by the caller."""
    if kind == "int":
        return None if isinstance(value, int) and not isinstance(value, bool) else "an int is expected (a float is not one)"
    if kind == "float":
        return None if _is_number(value) else "a number is expected"
    if kind == "bool":
        return None if isinstance(value, bool) else "a bool is expected"
    if kind in ("string", "column_ref", "table_ref"):
        return None if isinstance(value, str) else "a string is expected"
    if kind == "column_list":
        ok = isinstance(value, list | tuple) and all(isinstance(item, str) for item in value)
        return None if ok else "a list of strings is expected"
    if kind == "date":
        if not (isinstance(value, str) and _DATE.match(value)):
            return "a date YYYY-MM-DD is expected"
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            return "not a calendar date"
        return None
    if kind == "duration":
        ok = isinstance(value, str) and (_ISO_DURATION.match(value) or _OFFSET_ALIAS.match(value))
        return None if ok else "an ISO 8601 duration or a pandas offset alias is expected"
    return None                                             # json: anything


def _param_problem(pspec: Any, value: Any) -> tuple[str | None, Any]:
    """(problem, normalised value) of a non-null value against a ParamSpec."""
    kind = pspec.type
    if kind == "enum":
        ok = isinstance(value, str) and value in (pspec.values or ())
        return (None, value) if ok else (f"one of {list(pspec.values or ())} is expected", value)
    if kind.startswith("list["):
        inner = kind[5:-1]
        if not isinstance(value, list | tuple):
            return "a list is expected", value
        items = []
        for item in value:
            problem = _scalar_problem(inner, item)
            if problem is None and inner in ("int", "float"):
                problem = _range_problem(pspec, item)
            if problem is not None:
                return f"item {item!r}: {problem}", value
            items.append(float(item) if inner == "float" else item)
        return None, items
    problem = _scalar_problem(kind, value)
    if problem is None and kind in ("int", "float"):
        problem = _range_problem(pspec, value)
    if problem is not None:
        return problem, value
    return None, float(value) if kind == "float" else value


def _range_problem(pspec: Any, value: Any) -> str | None:
    if pspec.min is not None and value < pspec.min:
        return f"{value!r} is below the minimum {pspec.min}"
    if pspec.max is not None and value > pspec.max:
        return f"{value!r} is above the maximum {pspec.max}"
    return None


# --- the working state -----------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class _Cb:
    """One selected cookbook after stage 2."""
    index: int
    id: str
    loaded: LoadedCookbook
    params: dict[str, Any]
    ctx: dict[str, Any]
    kept_requires: dict[str, Any] = field(default_factory=dict)
    dropped_requires: set[str] = field(default_factory=set)
    kept_produces: list[Any] = field(default_factory=list)
    surviving: list[StepSpec] = field(default_factory=list)
    dropped: set[str] = field(default_factory=set)           # local step ids
    profiler: tuple[str, str] | None = None                  # (local step id, its profile.json output name)


@dataclass(eq=False)
class _Draft:
    """A step while the compile is under way; stage 8 turns it into an IR `Step`."""
    id: str
    spec: StepSpec
    cb: _Cb | None
    params: dict[str, Any]
    title: str = ""
    agent: str | None = None
    desk: str | None = None
    skills: tuple[str, ...] = ()
    when: Cond | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    ask: OwnerAsk | None = None
    deps: set[str] = field(default_factory=set)
    inputs: list[list[Any]] = field(default_factory=list)    # [name, source (str | ("req", name)), optional]
    outputs: list[ArtifactContract] = field(default_factory=list)
    grants: list[ToolGrant] = field(default_factory=list)
    reached: list[str] = field(default_factory=list)         # grant names and the step's own tool, sorted
    levels: dict[str, str] = field(default_factory=dict)     # reached tool -> level, where it has one
    unlevelled: list[str] = field(default_factory=list)
    checks: list[Any] = field(default_factory=list)
    critic: CriticSpec | None = None
    table_pack: str | None = None
    gate: GateSpec | None = None
    resource: str = "batch"
    confirmatory: bool = False
    requires_lock: bool = False
    budget: Budget | None = None
    eta: EtaPrior | None = None
    pos: int = 0


@dataclass(eq=False)
class _Run:
    request: CompileRequest
    catalogue: Catalogue
    context: PolicyContext
    tier: str
    cbs: list[_Cb] = field(default_factory=list)
    drafts: list[_Draft] = field(default_factory=list)
    choices: list[MethodChoice] = field(default_factory=list)
    prereg: Preregistration | None = None
    prereg_cb: str | None = None

    @property
    def by_id(self) -> dict[str, _Draft]:
        return {d.id: d for d in self.drafts}


# --- the `$` walker (sections 2.3 and 4.4) ---------------------------------------------------------------------------------


@dataclass
class _Cx:
    """How to resolve one step's strings: its cookbook's params, the id rewrite, the profiler's plan address."""
    cookbook: str | None
    params: dict[str, Any]
    profile: tuple[str, str] | None = None                   # (profiler plan id, its profile output)
    uses: list[tuple] = field(default_factory=list)          # ("step", local, output) | ("profile",) | ("input", name)


def _resolve(value: Any, cx: _Cx) -> Any:
    if isinstance(value, str):
        return _resolve_text(value, cx)
    if isinstance(value, list | tuple):
        return [_resolve(item, cx) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, cx) for key, item in value.items()}
    return value


def _resolve_text(text: str, cx: _Cx) -> Any:
    if "$" not in text:
        return text
    form = classify(text)
    if form.kind == "reference":
        root, path = form.root, form.path
        if root == "params":
            return copy.deepcopy(cx.params[path[0]])
        if root == "steps" and cx.cookbook is not None:
            cx.uses.append(("step", path[0], path[1]))
            return "$steps." + cx.cookbook + "." + ".".join(path)
        if root == "profile" and cx.profile is not None:
            cx.uses.append(("profile",))
            return "$steps." + cx.profile[0] + "." + cx.profile[1] + "".join("." + p for p in path)
        if root == "inputs":
            cx.uses.append(("input", path[0]))
        return text
    if form.kind == "arithmetic":
        try:
            return resolve_arithmetic(text, cx.params)
        except (ArithmeticFailure, SubstitutionError) as error:
            raise _Fail("C008", f"{text!r}: {error}") from None
    if form.kind == "interpolated":
        return interpolate(text, cx.params)
    return text


def _rewrite_cond(cond: Cond, cb: _Cb, cx: _Cx) -> Cond:
    """A late condition with its paths in plan ids (section 4.4, `when`); the references are recorded in `cx.uses`."""
    if isinstance(cond, CondBool):
        return cond.model_copy(update={"args": tuple(_rewrite_cond(a, cb, cx) for a in cond.args)})
    if isinstance(cond, CondNot):
        return cond.model_copy(update={"arg": _rewrite_cond(cond.arg, cb, cx)})
    if not hasattr(cond, "path"):
        return cond
    parts = cond.path.split(".")
    if parts[0] == "steps":
        cx.uses.append(("step", parts[1], parts[2]))
        return cond.model_copy(update={"path": "steps." + cb.id + "." + ".".join(parts[1:])})
    if parts[0] == "profile" and cx.profile is not None:
        cx.uses.append(("profile",))
        return cond.model_copy(update={"path": "steps." + cx.profile[0] + "." + cx.profile[1] + "." + ".".join(parts[1:])})
    if parts[0] == "inputs":
        cx.uses.append(("input", parts[1]))
    return cond


# --- stage 1: selection ----------------------------------------------------------------------------------------------------


def _free_problems(step: StepSpec, params: Mapping[str, Any], context: PolicyContext, inputs: set[str]) -> list[str]:
    """Every C011 reason that needs nothing but the step, the first cookbook's param names and the context (section 4.4)."""
    found: list[str] = []
    if not re.fullmatch(NAME, step.id) or len(step.id) > 123:
        found.append("the id is a NAME of at most 123 characters")
    if step.agent not in _FREE_AGENTS:
        found.append(f"the agent is one of {', '.join(_FREE_AGENTS)}")
    for name, present in (("when", step.when is not None), ("gate", step.gate is not None), ("tool", step.tool is not None),
                          ("requires_lock", step.requires_lock)):
        if present:
            found.append(f"a free step has no `{name}`")
    if step.desk is not None and not (re.fullmatch(NAME, step.desk) or re.fullmatch(DESK, step.desk)):
        found.append("`desk` is a short name or <agent>.<desk>")
    for item in step.inputs:
        if item.from_ is None:
            found.append(f"input {item.name} has no `from`")
            continue
        head, _, output = item.from_.rpartition(".")
        if not re.fullmatch(NAME, output) or not (head == "run" or re.fullmatch(STEP_ID, head)):
            found.append(f"input {item.name}: `from` is <plan step id>.<output> or run.<name>")
        elif head == "run" and output not in inputs:
            found.append(f"input {item.name}: {item.from_} names no input of the request")
    for dep in step.depends_on:
        if not re.fullmatch(STEP_ID, dep):
            found.append(f"depends_on {dep!r} is not a plan step id")
    for out in step.outputs:
        if out.name in _RUNTIME_OUTPUTS:   # M5a 4.2 (Revision 16, M5-3 ruling 15)
            found.append(f"output {out.name}: only the runtime writes claims and checks")
        if out.kind in PROFILER_ONLY_KINDS:   # M7 32.14.3 ruling 5.3: a free step has no `tool`, so never profiler.profile
            found.append(f"output {out.name}: a {out.kind} output is written only by profiler.profile")
    if sum(1 for a in step.acceptance if a.check == "critic") > 1:
        found.append("a step has at most one `check: critic` entry")
    budget = step.budget
    if budget is None or any(getattr(budget, f) is None for f in ("usd", "tokens", "wall_s", "tool_calls")):
        found.append("a free step's budget has usd, tokens, wall_s and tool_calls")
    elif any(fnmatch.fnmatchcase(t, "sandbox.exec*") for t in step.tools) and not (
            budget.sandbox_cpu_s is not None and (budget.sandbox_cpu_s not in (0, "0"))):
        found.append("a step granted sandbox.exec* has sandbox_cpu_s above 0")
    for tool in step.tools:
        level = _first(context.tool_levels, tool)
        if level in ("L3", "L4"):
            found.append(f"a free step may not hold the {level} tool {tool}")
    # L006: compile-time conditions only
    texts = [(ref.when, "skills[].when") for ref in (step.skills or ()) if not isinstance(ref, str)]
    texts += [(a.when, "acceptance when") for a in step.acceptance if a.when is not None]
    for text, where in texts:
        problems, late = _condition_problems(text, "compile", set(params))
        found += [f"{where}: {p}" for p in problems]
    # L007 / L008: the `$` grammar, its placement and the names
    places: list[tuple[Any, str]] = [(step.title, "text")] if step.title else []
    if budget is not None:
        places += [(getattr(budget, f), "budget") for f in ("usd", "tokens", "wall_s", "tool_calls", "sandbox_cpu_s")]
    places += [(step.args, "args")] + [(a.args, "args") for a in step.acceptance]
    for value, place in places:
        for text in _strings(value):
            try:
                form = classify(text)
            except ValueError as error:
                found.append(str(error))
                continue
            why = check_place(form, place)
            if why is None and form.kind == "reference" and form.root not in ("params", "steps"):
                why = f"a free step's references allow the roots params and steps, not {form.root}"
            if why:
                found.append(why)
            elif form.kind == "reference" and form.root == "params" and form.path[0] not in params:
                found.append(f"`$params.{form.path[0]}` is not a param of the first selected cookbook")
            for name in form.params if form.kind != "reference" else ():
                if name not in params:
                    found.append(f"`$params.{name}` is not a param of the first selected cookbook")
    # L009 and L003: numbers
    for eta in (step.eta_prior,):
        if eta is not None:
            if eta.p90_s < eta.p50_s or (eta.p50_s == 0 and eta.p90_s > 0):
                found.append("eta_prior: p90_s is below p50_s, or p50_s is 0 and p90_s is not")
            if any(abs(x) > MAX_SAFE_INT for x in (eta.p50_s, eta.p90_s)):
                found.append("eta_prior: a number beyond 2**53 - 1")
    if budget is not None:
        for f in ("usd", "tokens", "wall_s", "tool_calls", "sandbox_cpu_s"):
            number = getattr(budget, f)
            if _is_number(number) and abs(number) > MAX_SAFE_INT:
                found.append(f"budget.{f}: a number beyond 2**53 - 1")
    if step.retry is not None and step.retry.max_attempts > MAX_SAFE_INT:
        found.append("retry.max_attempts: a number beyond 2**53 - 1")
    return found


def _stage1(run: _Run) -> tuple[list[PlanViolation], list[PlanViolation]]:
    """(violations, warnings): at most one violation, the first."""
    request, catalogue = run.request, run.catalogue
    selection = request.selection
    warnings: list[PlanViolation] = []
    seen: set[str] = set()
    for index, chosen in enumerate(selection.cookbooks):
        if chosen.id in seen:
            return [_v("C002", None, f"cookbook {chosen.id} is selected twice")], warnings
        seen.add(chosen.id)
        loaded = catalogue.cookbooks.get(chosen.id)
        if loaded is None:
            area, _, name = chosen.id.partition(".")
            quoted = [i for i in catalogue.issues if i.path == f"cookbooks/{area}/{name}.md"]
            text = "; ".join(f"{i.code} {i.message}" + (f" (line {i.line})" if i.line else "") for i in quoted)
            return [_v("C001", None, f"cookbook {chosen.id} is not in the catalogue" + (f": {text}" if text else ""))], warnings
        spec = loaded.spec
        if selection.tier not in _TIER_RANK:
            return [_v("C002", None, f"tier {selection.tier} is never compiled")], warnings
        if _TIER_RANK[spec.tier_min] > _TIER_RANK[selection.tier]:
            return [_v("C002", None, f"cookbook {chosen.id} needs tier {spec.tier_min}, and the selection is {selection.tier}")
                    ], warnings
        if spec.status == "draft" and not request.allow_draft:
            return [_v("C001", None, f"cookbook {chosen.id} is a draft, and the request does not allow drafts")], warnings
        if spec.status == "deprecated":
            warnings.append(_v("W001", None, f"cookbook {chosen.id} is deprecated"))
        run.cbs.append(_Cb(index=index, id=chosen.id, loaded=loaded, params={}, ctx={}))
    first = run.cbs[0].loaded.spec.params if run.cbs else {}
    inputs = {i.name for i in request.inputs}
    for free in selection.free_steps:
        problems = _free_problems(free, first, run.context, inputs)
        if problems:
            return [_v("C011", f"free.{free.id}", f"free step {free.id}: {problems[0]}")], warnings
    return [], warnings


# --- stage 2: params -------------------------------------------------------------------------------------------------------


def _stage2(run: _Run) -> list[PlanViolation] | list[ParamQuestion]:
    """A one-violation list (Invalid), or the questions (maybe none); `run.cbs[*].params` is filled when there is no violation."""
    request = run.request
    selected = {cb.id for cb in run.cbs}
    for cookbook in sorted(request.answers):
        if cookbook not in selected:
            return [_v("C003", None, f"answers name cookbook {cookbook}, which is not selected")]
    settings = _plain(request.project_settings)
    missing_by_cb: dict[str, list[str]] = {}
    given_by_cb: dict[str, dict[str, Any]] = {}
    resolved_defaults: dict[str, dict[str, tuple[bool, Any]]] = {}
    for sel in request.selection.cookbooks:
        cb = next(c for c in run.cbs if c.id == sel.id)
        spec = cb.loaded.spec
        given = _plain(sel.params)
        answers = _plain(request.answers.get(cb.id, {}))
        given_by_cb[cb.id] = {"given": given, "answers": answers}
        raw: dict[str, Any] = {}
        defaults: dict[str, tuple[bool, Any]] = {}
        layer: dict[str, str] = {}                                    # where a value came from
        for name, pspec in spec.params.items():
            has = "default" in pspec.model_fields_set
            value = _plain(pspec.default) if has else None
            source = "default"
            if has and isinstance(pspec.default, str) and (ref := _PROJECT_REF.match(pspec.default)):
                value, source = settings.get(ref.group(1)), "project"
            defaults[name] = (has, value)
            if has:
                raw[name], layer[name] = value, source
            if given.get(name) is not None:
                raw[name], layer[name] = given[name], "given"
            if name in answers:
                raw[name], layer[name] = answers[name], "answer"
        resolved_defaults[cb.id] = defaults
        final: dict[str, Any] = {}
        missing: list[str] = []
        for name in sorted(set(spec.params) | set(given) | set(answers)):
            pspec = spec.params.get(name)
            if pspec is None:
                return [_v("C003", None, f"{cb.id}: unknown param {name!r}")]
            has, default = defaults[name]
            required_now = pspec.required or (
                pspec.required_if is not None and evaluate(parse(pspec.required_if), {"params": raw}))
            if name not in raw:
                if required_now:
                    missing.append(name)
                else:
                    final[name] = None
                continue
            value = raw[name]
            if value is None:
                nullable = (has and default is None) or (pspec.required_if is not None and not required_now)
                if not nullable:
                    return [_v("C003", None, f"{cb.id}: param {name!r} is null, which it may not be")]
                final[name] = None
                continue
            problem, normal = _param_problem(pspec, value)
            if problem is not None:
                code = "C004" if layer.get(name) == "project" else "C003"
                return [_v(code, None, f"{cb.id}: param {name!r}: {problem}")]
            final[name] = normal
        for name in sorted(final):                                    # after every value is valid: blame the right param
            pspec = spec.params[name]
            if pspec.forbidden_if is not None and final[name] is not None and layer.get(name) in ("given", "answer") \
                    and evaluate(parse(pspec.forbidden_if), {"params": raw}):
                return [_v("C003", None, f"{cb.id}: param {name!r} is set, which {pspec.forbidden_if} forbids")]
        cb.params = {name: final.get(name) for name in spec.params if name in final or name not in missing}
        cb.ctx = {"params": cb.params, "run": {"tier": run.tier}, "prefs": settings}
        missing_by_cb[cb.id] = missing
    # questions: only when no cookbook had a violation
    questions: list[ParamQuestion] = []
    for cb in run.cbs:
        spec = cb.loaded.spec
        given, answers = given_by_cb[cb.id]["given"], given_by_cb[cb.id]["answers"]
        view = {name: None for name in spec.params} | cb.params
        asked: dict[str, ParamQuestion] = {}

        def required_of(name: str, cb: _Cb = cb) -> bool:
            pspec = cb.loaded.spec.params[name]
            return pspec.required or (pspec.required_if is not None and evaluate(parse(pspec.required_if), {"params": cb.params}))

        def question(name: str, gate: AskSpec | None, cb: _Cb = cb, view: dict = view) -> ParamQuestion:
            pspec = cb.loaded.spec.params[name]
            has, value = resolved_defaults[cb.id][name]
            if gate is not None and isinstance(gate.default, dict) and name in gate.default:
                has, value = True, _plain(gate.default[name])
            return ParamQuestion(
                cookbook=cb.id, param=name, type=pspec.type, prompt=interpolate(gate.prompt, view) if gate else None,
                options=tuple(pspec.values or ()), default=value if has else None, has_default=has, required=required_of(name),
                timeout_s=gate.timeout_s if gate else None)

        for step in spec.steps:
            if not _is_param_question(step, spec.params):
                continue
            if step.when is not None and not evaluate(parse(step.when), cb.ctx | {"params": view}):
                continue
            for name in step.gate.fields:
                supplied = name in answers or given.get(name) is not None
                if name not in asked and not supplied:
                    asked[name] = question(name, step.gate)
        for name in missing_by_cb[cb.id]:
            asked.setdefault(name, question(name, None))
        questions += asked.values()
    return sorted(questions, key=lambda q: (q.cookbook, q.param))


# --- stage 3: expand -------------------------------------------------------------------------------------------------------


def _tool_info(d: _Draft, spec: StepSpec, context: PolicyContext) -> None:
    """Grants, levels and the reached-tool list of a step."""
    names = sorted(set(spec.tools))
    for name in names:
        level = _first(context.tool_levels, name)
        if level is None:
            d.unlevelled.append(name)
        else:
            d.grants.append(ToolGrant(name=name, level=level))
            d.levels[name] = level
    reached = set(names)
    if spec.tool is not None:
        reached.add(spec.tool)
        level = _first(context.tool_levels, spec.tool)
        if level is None:
            d.unlevelled.append(spec.tool)
        else:
            d.levels[spec.tool] = level
    d.reached = sorted(reached)


def _build_checks(d: _Draft, spec: StepSpec, cx: _Cx, run: _Run, ctx: Mapping[str, Any], cookbook_skills: tuple[str, ...] | None
                  ) -> list[PlanViolation]:
    found: list[PlanViolation] = []
    for a in spec.acceptance:
        if a.when is not None and not evaluate(parse(a.when), ctx):
            continue
        if a.check == "critic":
            named = _RUBRIC_PATH.match(a.rubric or "")
            if cookbook_skills is not None and named and named.group(1) not in cookbook_skills:
                found.append(_v("C010", d.id, f"rubric {a.rubric} is in pack {named.group(1)}, which the cookbook does not list"))
            d.critic = CriticSpec(rubric=a.rubric, min_score=0.7 if a.min_score is None else a.min_score,
                                  blocking=bool(a.blocking))
            continue
        info = run.catalogue.checks.get(a.check)
        on_fail = a.on_fail or (info.on_fail_default if info is not None and info.on_fail_default else "retry")
        blocking = a.blocking if a.blocking is not None else (info.blocking_default if info is not None else None)
        if blocking is False:
            on_fail = "warn"
        # M5a 9.2 (C012), with Revision 16's M5-3 ruling 7: SRM, leakage and the pre-registration check gate at every tier
        if on_fail != "gate" and a.check == _PREREG:
            found.append(_v("C012", d.id, f"{d.id}: {_PREREG} must gate (the pre-registration is locked)"))
        elif on_fail != "gate" and (a.check == "stat.srm" or fnmatch.fnmatchcase(a.check, "leak.*")):
            found.append(_v("C012", d.id, f"{d.id}: {a.check} must gate (CONSENSUS D8: SRM and leakage flags gate at any tier)"))
        d.checks.append(CheckSpec(id=a.check, args=_resolve(a.args, cx), on_fail=on_fail))
    return found


def _desk(spec: StepSpec, agent: str | None, cookbook_desk: str | None) -> str | None:
    if spec.desk is not None:
        return spec.desk if "." in spec.desk else f"{agent}.{spec.desk}"
    if cookbook_desk is not None and agent is not None and cookbook_desk.split(".")[0] == agent:
        return cookbook_desk
    return None


def _wire(d: _Draft, spec: StepSpec, cx: _Cx, cb: _Cb | None, plan_id: Callable[[str], str], uses: list[tuple]
          ) -> list[PlanViolation]:
    """Authored dependencies, authored and implicit inputs (M3a-D11), with C006 for a dropped source."""
    found: list[PlanViolation] = []
    dropped = cb.dropped if cb is not None else set()

    def add(name: str, source: Any, optional: bool) -> None:
        for existing in d.inputs:
            if existing[1] == source:
                return
        for existing in d.inputs:
            if existing[0] == name:
                found.append(_v("C006", d.id, f"input {name} is bound to two different sources"))
                return
        d.inputs.append([name, source, optional])

    for item in spec.inputs:
        if item.from_ is not None:
            head, _, output = item.from_.partition(".") if cb is not None else item.from_.rpartition(".")
            if cb is None:
                add(item.name, item.from_, item.optional)
                if head != "run":
                    d.deps.add(head)
            elif head in dropped:
                if not item.optional:
                    found.append(_v("C006", d.id, f"input {item.name} comes from step {head}, which was dropped"))
            else:
                add(item.name, f"{plan_id(head)}.{output}", item.optional)
                d.deps.add(plan_id(head))
        elif cb is not None:
            if item.name in cb.dropped_requires:
                if not item.optional:
                    found.append(_v("C006", d.id, f"input {item.name} needs the requires entry {item.name}, which was dropped"))
            else:
                add(item.name, ("req", item.name), item.optional)
    for dep in spec.depends_on:
        if cb is None:
            d.deps.add(dep)
        elif dep not in dropped:
            d.deps.add(plan_id(dep))
    for use in uses:
        if use[0] == "step":
            _, local, output = use
            if local in dropped:
                found.append(_v("C006", d.id, f"a reference reads {local}.{output}, but step {local} was dropped"))
            else:
                add(output, f"{plan_id(local)}.{output}", False)
                d.deps.add(plan_id(local))
        elif use[0] == "profile" and cb is not None:
            if cb.profiler is None or cb.profiler[0] in dropped:
                found.append(_v("C006", d.id, "a $profile reference needs the profiler step, which was dropped"))
            else:
                local, output = cb.profiler
                add(output, f"{plan_id(local)}.{output}", False)
                d.deps.add(plan_id(local))
        elif use[0] == "input" and cb is not None:
            if use[1] in cb.dropped_requires:
                found.append(_v("C006", d.id, f"a reference reads $inputs.{use[1]}, whose requires entry was dropped"))
            else:
                add(use[1], ("req", use[1]), False)
    return found


def _split_plan_ref(text: str, ids: set[str]) -> tuple[str, str] | None:
    """(plan step id, output) of `<plan step id>.<output>[.<more>]` by the longest step id that is a dot-prefix of it."""
    matches = [i for i in ids if text.startswith(i + ".")]
    if not matches:
        return None
    step = max(matches, key=len)
    return step, text[len(step) + 1:].split(".")[0]


def _table_reads(step: str, authored: Any, built: Any, profile: tuple[str, str] | None) -> list[PlanViolation]:
    """C013 at every tier (M5a Revision 13 ruling 23, with Revision 16's S1): walks a `tables.evaluate` step's authored `inputs`
    beside their compiled form. A compiled string in which `_REFERENCE` finds a match is one C013, unless its authored
    counterpart is a `$profile.<path>` reference, compiled to `$steps.<profiler plan id>.<profile output>[.<path>]`: so a
    `$params` value is never exempt. A `$profile` path `arms`, or one starting with `arms.counts` (the arm labels), is C013."""
    if isinstance(authored, dict):
        return [v for key, item in authored.items() for v in _table_reads(step, item, built[key], profile)]
    if isinstance(authored, list | tuple):
        return [v for item, out in zip(authored, built, strict=True) for v in _table_reads(step, item, out, profile)]
    form = classify(authored) if isinstance(authored, str) and "$" in authored else None
    if form is not None and form.kind == "reference" and form.root == "profile":
        path = ".".join(form.path)
        if path == "arms" or path.startswith("arms.counts"):
            return [_v("C013", step, f"{step}: " + _ARM_LABELS.format(path))]
        if profile is not None and re.fullmatch(re.escape(f"$steps.{profile[0]}.{profile[1]}") + r"(\.[a-z_][a-z0-9_]*)*", built):
            return []
    reads = [re.search(_REFERENCE, text) for text in _strings(built)]
    return [_v("C013", step, f"{step}: " + _TABLE_READ.format(read.group(0))) for read in reads if read]


def _build_cookbook_step(run: _Run, cb: _Cb, spec: StepSpec, kept_last: dict[str, str]
                         ) -> tuple[_Draft | None, list[PlanViolation]]:
    context = run.context
    cookbook = cb.loaded.spec
    plan_id = f"{cb.id}.{spec.id}"
    d = _Draft(id=plan_id, spec=spec, cb=cb, params=cb.params)
    found: list[PlanViolation] = []
    profile = (f"{cb.id}.{cb.profiler[0]}", cb.profiler[1]) if cb.profiler is not None else None
    cx = _Cx(cookbook=cb.id, params=cb.params, profile=profile)
    d.title = interpolate(spec.title, cb.params) if spec.title else spec.id
    d.agent = spec.agent if spec.agent is not None else ("researcher" if spec.kind == "knowledge" else None)
    if spec.kind in _AGENT_RUN:
        d.desk = _desk(spec, d.agent, cookbook.desk)
        authored = cookbook.skills if spec.skills is None else spec.skills
        packs = []
        for entry in authored:
            if isinstance(entry, str):
                packs.append(entry)
            elif evaluate(parse(entry.when), cb.ctx):
                packs.append(entry.id)
        d.skills = tuple(sorted(set(packs)))
    d.tool = spec.tool
    _tool_info(d, spec, context)
    # args (tool steps), then the acceptance args, then the late `when`: the order of the implicit inputs
    d.args = _resolve(spec.args, cx)
    args_uses, cx.uses = cx.uses, []
    if spec.kind == "tool" and spec.tool == "tables.evaluate":
        named = _TABLE_PATH.match(spec.args["table"])
        d.table_pack = named.group(1)
        d.args["table"] = named.group(2)
        if named.group(1) not in cookbook.skills:
            found.append(_v("C010", plan_id, f"table {spec.args['table']} is outside the cookbook's packs"))
        found += _table_reads(plan_id, spec.args.get("inputs", {}), d.args.get("inputs", {}), profile)
    found += _build_checks(d, spec, cx, run, cb.ctx, cookbook.skills)
    acceptance_uses, cx.uses = cx.uses, []
    if spec.when is not None:
        cond = parse(spec.when)
        if _late(cond):
            d.when = _rewrite_cond(cond, cb, cx)
    when_uses, cx.uses = cx.uses, []
    found += _wire(d, spec, cx, cb, lambda local: f"{cb.id}.{local}", args_uses + acceptance_uses + when_uses)
    for out in spec.outputs:
        if out.name in _RUNTIME_OUTPUTS:   # M5a 4.2 (Revision 16, M5-3 ruling 15)
            found.append(_v("C010", plan_id, f"output {out.name}: only the runtime writes claims and checks"))
        entry = next((p for p in cb.kept_produces if p.name == out.name), None)
        last = entry is not None and kept_last.get(out.name) == spec.id
        d.outputs.append(ArtifactContract(
            name=out.name, kind=out.kind, schema_id=out.schema_,
            optional=bool(entry.optional) if last else False, deliverable=bool(entry.deliverable) if last else False))
    if spec.kind == "gate":
        gate = spec.gate
        d.ask = OwnerAsk(kind=gate.kind, prompt=interpolate(gate.prompt, cb.params), fields=gate.fields, options=gate.options,
                         default=_plain(gate.default), timeout_s=gate.timeout_s, options_from=gate.options_from)
    d.requires_lock = spec.requires_lock
    return d, found


def _build_free_step(run: _Run, spec: StepSpec, ids: set[str]) -> tuple[_Draft | None, list[PlanViolation]]:
    first = run.cbs[0]
    plan_id = f"free.{spec.id}"
    d = _Draft(id=plan_id, spec=spec, cb=None, params=first.params)
    cx = _Cx(cookbook=None, params=first.params)
    d.title = interpolate(spec.title, first.params) if spec.title else spec.id
    d.agent = spec.agent
    d.desk = _desk(spec, d.agent, None)
    d.skills = tuple(sorted({e if isinstance(e, str) else e.id for e in (spec.skills or ())
                             if isinstance(e, str) or evaluate(parse(e.when), first.ctx)}))
    _tool_info(d, spec, run.context)
    found = _build_checks(d, spec, cx, run, first.ctx, None)
    # `$steps.<plan step id>.<output>` references name existing steps and outputs (C011)
    uses: list[tuple] = []
    for text in _strings([spec.args, [a.args for a in spec.acceptance]]):
        if text.startswith("$steps."):
            uses.append(("planref", text[len("$steps."):]))
    found += _wire(d, spec, cx, None, lambda local: local, [])
    for use in uses:
        split = _split_plan_ref(use[1], ids)
        target = run.by_id.get(split[0]) if split else None
        if split is None or target is None or split[0] == plan_id or split[1] not in {o.name for o in target.outputs}:
            found.append(_v("C011", plan_id, f"free step {spec.id}: ${use[1]!r} names no existing step output"))
        else:
            for existing in d.inputs:
                if existing[1] == f"{split[0]}.{split[1]}":
                    break
            else:
                d.inputs.append([split[1], f"{split[0]}.{split[1]}", False])
            d.deps.add(split[0])
    for item in spec.inputs:
        head, _, output = item.from_.rpartition(".")
        if head != "run":
            target = run.by_id.get(head)
            if target is None or output not in {o.name for o in target.outputs}:
                found.append(_v("C011", plan_id, f"free step {spec.id}: input {item.name} names no existing step output"))
    for dep in spec.depends_on:
        if dep not in run.by_id:
            found.append(_v("C011", plan_id, f"free step {spec.id}: depends_on {dep} is not a step of the plan"))
    for out in spec.outputs:
        d.outputs.append(ArtifactContract(name=out.name, kind=out.kind, schema_id=out.schema_))
    d.gate = GateSpec(when="after", kind="review", prompt="Review the output of " + plan_id, default="reject")
    return d, found


def _plan_order(drafts: list[_Draft]) -> tuple[list[_Draft], list[str]]:
    """Stable topological order; the second value names the steps left by a cycle."""
    remaining = list(drafts)
    done: set[str] = set()
    ordered: list[_Draft] = []
    while remaining:
        pick = next((d for d in remaining if all(dep in done or dep not in {r.id for r in remaining} for dep in d.deps)), None)
        if pick is None:
            return ordered, sorted(d.id for d in remaining)
        remaining.remove(pick)
        done.add(pick.id)
        ordered.append(pick)
    return ordered, []


def _stage3(run: _Run) -> list[PlanViolation]:
    found: list[PlanViolation] = []
    for cb in run.cbs:
        spec = cb.loaded.spec
        for entry in spec.requires:
            if entry.when is None or evaluate(parse(entry.when), cb.ctx):
                cb.kept_requires[entry.name] = entry
            else:
                cb.dropped_requires.add(entry.name)
        profilers = [s for s in spec.steps if s.kind == "tool" and s.tool == "profiler.profile"]
        if len(profilers) == 1:
            outs = [o.name for o in profilers[0].outputs if o.kind == "profile.json"]
            cb.profiler = (profilers[0].id, outs[0]) if len(outs) == 1 else None
        for step in spec.steps:
            if _is_param_question(step, spec.params):
                cb.dropped.add(step.id)
            elif step.when is not None and not _late(cond := parse(step.when)) and not evaluate(cond, cb.ctx):
                cb.dropped.add(step.id)
            else:
                cb.surviving.append(step)
        for entry in spec.produces:
            if entry.when is not None and not evaluate(parse(entry.when), cb.ctx):
                continue
            if not any(o.name == entry.name for s in cb.surviving for o in s.outputs):
                if entry.deliverable:
                    found.append(_v("V014", None, f"{cb.id}: the deliverable {entry.name} has no producing step"))
                continue
            cb.kept_produces.append(entry)
    for cb in run.cbs:
        kept_last: dict[str, str] = {}
        for step in cb.surviving:
            for o in step.outputs:
                kept_last[o.name] = step.id
        for step in cb.surviving:
            try:
                draft, problems = _build_cookbook_step(run, cb, step, kept_last)
            except _Fail as failure:
                found.append(_v(failure.code, f"{cb.id}.{step.id}", failure.message))
                continue
            found += problems
            run.drafts.append(draft)
    for free in run.request.selection.free_steps:
        ids = {d.id for d in run.drafts} | {f"free.{f.id}" for f in run.request.selection.free_steps}
        try:
            draft, problems = _build_free_step(run, free, ids)
        except _Fail as failure:
            found.append(_v(failure.code, f"free.{free.id}", failure.message))
            continue
        found += problems
        run.drafts.append(draft)
    ordered, cycle = _plan_order(run.drafts)
    if cycle:
        found.append(_v("V001", None, "cycle: steps in a cycle or behind one: " + ", ".join(cycle)))
    else:
        run.drafts = ordered
    return found


# --- stage 4: choose -------------------------------------------------------------------------------------------------------


def _has_reference(value: Any) -> bool:
    return any(re.fullmatch(_REFERENCE, s) for s in _strings(value))


def _drop_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_nulls(v) for k, v in value.items() if v is not None}
    return value


def _derive(options_cell: str) -> list[str]:
    return [str(v) for v in (parse_cell(options_cell).value or ())]


def _stage4(run: _Run) -> list[PlanViolation]:
    found: list[PlanViolation] = []
    recorded = {c.choice_id: c for c in run.request.choices}
    evaluated: set[str] = set()
    for d in run.drafts:
        if d.tool != "tables.evaluate" or not isinstance(d.args.get("table"), str):
            continue
        table = run.catalogue.tables.get(d.args["table"])
        if table is None:
            continue
        if table.pack != d.table_pack:
            found.append(_v("V010", d.id, f"table {table.key} is in pack {table.pack}, not {d.table_pack}"))
            continue
        inputs = d.args.get("inputs", {})
        if _has_reference(inputs):
            continue
        passed = _drop_nulls(inputs)
        record = evaluate_table(table, passed)
        choice_id = f"{d.id}:{table.key}"
        evaluated.add(choice_id)
        base = dict(record, choice_id=choice_id, inputs=passed, decided_by="table", chosen=None)
        if choice_id in recorded:
            try:
                base = _apply_recorded(base, recorded[choice_id], table, run.tier)
            except _Fail as failure:
                found.append(_v("C007", d.id, failure.message))
                continue
        run.choices.append(MethodChoice(**base))
        d.args["choice_id"] = choice_id
    for choice_id in sorted(recorded):
        if choice_id not in evaluated:
            found.append(_v("C007", None, f"the recorded choice {choice_id} names no table choice of this plan"))
    return found


def _apply_recorded(built: dict[str, Any], recorded: MethodChoice, table: Any, tier: str) -> dict[str, Any]:
    """The built record with the fields a recorded choice may change (M3a-D39), or a `_Fail` C007. At T2 and T3 M5a 9.1's
    amendment applies (Revision 16, M5-3 ruling 5): a pick is compared with `tables.resolved` of the built or D39 record, an
    `llm` or `timeout_default` record must pick, a rationale has its `decided_by`'s form, and a `replan` record of the built rule
    may change only `selected.test`, to that row's `out.fallback` (the key `next_alternative` sets). T1 keeps M3a's rule."""
    if recorded.decided_by == "table":
        raise _Fail("C007", f"the recorded choice {recorded.choice_id} says the table decided")
    derived = dict(built)
    if recorded.rule_id != built["rule_id"]:
        alternatives = {a["rule_id"] for a in built["alternatives"]}
        row = next((r for r in table.rows if r.get("rule_id") == recorded.rule_id), None)
        if recorded.rule_id not in alternatives or row is None:
            raise _Fail("C007", f"the recorded choice {recorded.choice_id}: rule {recorded.rule_id} is not an alternative")
        selected = {name: row[f"out.{name}"] for name in table.outputs}
        tie = selected.get("tie", "false").strip().lower() == "true"
        derived.update(rule_id=recorded.rule_id, selected=selected, why_not=row.get("why_not", ""), source=row.get("source", ""),
                       tie=tie, options=_derive(selected.get("options", "*")) if tie else [])
    if tier in ("T2", "T3"):
        if recorded.chosen is not None:
            return _resolved_pick(MethodChoice(**derived), recorded)
        if recorded.decided_by in ("llm", "timeout_default"):
            raise _Fail("C007", f"the recorded choice {recorded.choice_id}: decided_by {recorded.decided_by} picks no option")
        form = _REPLAN_RATIONALE if recorded.decided_by == "replan" else _OWNER_RATIONALE
        shape = form.fullmatch(recorded.rule_or_rationale)
        if shape is None or (form is _REPLAN_RATIONALE and len(shape.group(1)) > 128):
            raise _Fail("C007", f"the recorded choice {recorded.choice_id}: not a {recorded.decided_by} rationale")
        if recorded.decided_by == "replan" and recorded.rule_id == built["rule_id"]:
            alternative = next_alternative(MethodChoice(**built))
            if alternative is None:
                raise _Fail("C007", f"the recorded choice {recorded.choice_id}: rule {recorded.rule_id} has no fallback")
            derived["selected"] = {**built["selected"], "test": alternative["test"]}
    mine = recorded.model_dump(mode="json")
    for key in ("table", "digest", "rule_id", "selected", "alternatives", "why_not", "source", "tie", "options",
                "missing_inputs", "choice_id", "inputs"):
        if _plain(mine[key]) != _plain(derived[key]):
            raise _Fail("C007", f"the recorded choice {recorded.choice_id}: {key} differs from the table's record")
    if recorded.chosen is not None and not (derived["tie"] and recorded.chosen in derived["options"]):
        raise _Fail("C007", f"the recorded choice {recorded.choice_id}: chosen {recorded.chosen!r} is not an option of a tie")
    derived.update(decided_by=recorded.decided_by, rule_or_rationale=recorded.rule_or_rationale, chosen=recorded.chosen)
    return derived


def _resolved_pick(tie: MethodChoice, recorded: MethodChoice) -> dict[str, Any]:
    """T2 and T3: `recorded` must equal `tables.resolved(tie, ...)` with its own pick, `decided_by` and rationale, so the
    `selected` key valued `tie` holds the pick, as at run time. `resolved`'s `ValueError` is C007 (stage 4 catches `_Fail`
    only), its text left out."""
    try:
        want = resolved(tie, chosen=recorded.chosen, decided_by=recorded.decided_by,  # type: ignore[arg-type]
                        rationale=recorded.rule_or_rationale).model_dump(mode="json")
    except ValueError:
        raise _Fail("C007", f"the recorded choice {recorded.choice_id} is no tables.resolved record of the table's tie") from None
    mine = recorded.model_dump(mode="json")
    for key, value in want.items():
        if _plain(mine[key]) != _plain(value):
            raise _Fail("C007", f"the recorded choice {recorded.choice_id}: {key} differs from the resolved record")
    return want


# --- stage 5: link ---------------------------------------------------------------------------------------------------------


def _stage5(run: _Run) -> list[PlanViolation]:
    found: list[PlanViolation] = []
    run_inputs = {i.name: i for i in run.request.inputs}
    sources: dict[tuple[str, str], str] = {}
    for cb in run.cbs:
        for name, entry in sorted(cb.kept_requires.items()):
            if entry.contract is not None and entry.contract not in run.catalogue.schema_ids:
                found.append(_v("V010", None, f"{cb.id}: requires {name} has contract {entry.contract}, which is not in the "
                                "catalogue"))
            given = run_inputs.get(name)
            if given is not None:
                if not _compat(given.kind, entry.kind):
                    found.append(_v("V004", None, f"{cb.id}: requires {name} of kind {entry.kind}, but run input {name} is "
                                    f"{given.kind}"))
                else:
                    sources[(cb.id, name)] = f"run.{name}"
                continue
            candidates = []
            for earlier in run.cbs[:cb.index]:
                for produced in earlier.kept_produces:
                    if _compat(produced.kind, entry.kind):
                        step = next(s for s in reversed(earlier.surviving) if any(o.name == produced.name for o in s.outputs))
                        candidates.append(f"{earlier.id}.{step.id}.{produced.name}")
            if not candidates:                                  # M4b Revision 29 ruling 2: the sole compatible run input
                compatible = sorted(i.name for i in run.request.inputs if _compat(i.kind, entry.kind))
                if len(compatible) == 1:
                    sources[(cb.id, name)] = f"run.{compatible[0]}"
                    continue
                what = ("no input and no earlier cookbook produces" if not compatible
                        else "more than one run input is compatible: " + ", ".join(compatible))
                found.append(_v("C005", None, f"{cb.id}: requires {name} ({entry.kind}) is unbound: {what}"))
            elif len(candidates) != 1:
                found.append(_v("C005", None, f"{cb.id}: requires {name} ({entry.kind}) is unbound: more than one earlier output "
                                "is compatible: " + ", ".join(candidates)))
            else:
                sources[(cb.id, name)] = candidates[0]
    if found:
        return found
    for d in run.drafts:
        for item in d.inputs:
            if isinstance(item[1], tuple):
                item[1] = sources[(d.cb.id, item[1][1])]
                head = item[1].rpartition(".")[0]
                if head != "run":
                    d.deps.add(head)
    by_id = run.by_id
    for d in run.drafts:
        if d.ask is not None and d.ask.options_from is not None:
            found += _options_source(d, by_id)
    return found


def _options_source(d: _Draft, by_id: dict[str, _Draft]) -> list[PlanViolation]:
    """C014 (M5-6b): the gate's `options_from` input must be bound to a `tables.evaluate` step's `method_choice.json` output (the
    conditions of the runtime's `input_source`), so the options are never an agent's text."""
    name = d.ask.options_from
    item = next((i for i in d.inputs if i[0] == name), None)
    if item is None:
        return [_v("C014", d.id, f"{d.id}: options_from {name} names no input of the step")]
    head, _, out = item[1].rpartition(".")
    producer = by_id.get(head)
    if (producer is None or producer.spec.kind != "tool" or producer.tool != "tables.evaluate"
            or not any(o.name == out and o.kind == "method_choice.json" for o in producer.outputs)):
        return [_v("C014", d.id,
                   f"{d.id}: options_from {name} is not bound to a tables.evaluate step's method_choice.json output")]
    return []


# --- stage 6: policy -------------------------------------------------------------------------------------------------------


def _transitive(by_id: Mapping[str, _Draft], step: str) -> set[str]:
    found: set[str] = set()
    todo = list(by_id[step].deps)
    while todo:
        name = todo.pop()
        if name not in found and name in by_id:
            found.add(name)
            todo.extend(by_id[name].deps)
    return found


def _build_prereg(run: _Run, cb: _Cb) -> tuple[Preregistration | None, list[str], list[PlanViolation]]:
    block = cb.loaded.spec.preregistration
    cx = _Cx(cookbook=cb.id, params=cb.params)
    try:
        authored: dict[str, Any] = {}
        for name in sorted((block.model_fields_set & set(type(block).model_fields)) - {"confirmatory_when"}):
            raw = getattr(block, name)
            if name == "hypotheses":
                authored[name] = [
                    {key: _resolve(_plain(getattr(h, key)), cx) for key in sorted(h.model_fields_set)} for h in raw]
            else:
                authored[name] = _resolve(_plain(raw), cx)
        extras = {key: _resolve(_plain(value), cx) for key, value in sorted((block.model_extra or {}).items())}
    except _Fail as failure:
        return None, [], [_v("C009", None, f"{cb.id}: {failure.message}")]
    late_in = []
    for name in _PREREG_NON_STRING:
        if any(s.startswith("$steps.") for s in _strings(authored.get(name))):
            late_in.append(name)
    for h in authored.get("hypotheses", []):
        if any(s.startswith("$steps.") for s in _strings(h.get("sided"))) or any(
                s.startswith("$steps.") for s in _strings(h.get("alpha"))):
            late_in.append("hypotheses")
    if late_in:
        names = ", ".join(sorted(set(late_in)))
        return None, [], [_v("C009", None, f"{cb.id}: a late reference in {names}, which are not strings")]
    try:
        hypotheses = tuple(Hypothesis(**h) for h in authored.pop("hypotheses", []))
        prereg = Preregistration(**authored, hypotheses=hypotheses, locked=extras,
                                 rows_seen_before_lock=tuple(sorted(set(run.request.rows_seen_before_lock))))
    except (ValidationError, TypeError) as error:
        first = error.errors()[0] if isinstance(error, ValidationError) else None
        why = f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}" if first else str(error)
        return None, [], [_v("C009", None, f"{cb.id}: the pre-registration is invalid: {why}")]
    named = sorted({s for s in _strings(prereg.model_dump(mode="json")) if s.startswith("$steps.")})
    return prereg, named, []


def _stage6(run: _Run) -> list[PlanViolation]:
    found: list[PlanViolation] = []
    context = run.context
    t2 = run.tier in ("T2", "T3")
    for d in run.drafts:
        for name in sorted(set(d.unlevelled)):
            found.append(_v("V006", d.id, f"no level for tool {name}"))
        l3 = sorted(n for n in d.reached if d.levels.get(n) == "L3")
        if l3:
            d.gate = GateSpec(when="before", kind="approve_l3", prompt="External writes: " + ", ".join(l3), default="reject")
        if d.spec.kind == "gate":
            d.resource = "interactive"
        elif any(fnmatch.fnmatchcase(n, "argus.*") for n in d.reached):
            d.resource = "argus"
        elif run.tier == "T1":
            d.resource = "interactive"
        else:
            d.resource = "batch"
        # M5a 4.2 at T2 and T3 (M5-D11): the optional outputs only the runtime writes, with no schema id (Revision 16, M5-3
        # ruling 2): `claims` and `checks` for an agent-run step, `checks` for a tool step with acceptance checks or a critic
        # (Revision 18, M5-4 ruling 11: a `check: critic` entry sets `d.critic`, never `d.checks`)
        if t2 and (d.spec.kind in _CLAIMING or (d.spec.kind == "tool" and (d.checks or d.critic is not None))):
            written = _RUNTIME_OUTPUTS if d.spec.kind in _CLAIMING else ("checks",)
            d.outputs += [ArtifactContract(name=name, kind="result.json", optional=True) for name in written]
    # critic.grounding
    deliverables = [(d, o) for d in run.drafts for o in d.outputs if o.deliverable]
    if t2 and deliverables:
        names = [o.name for _, o in deliverables]
        for name in sorted({n for n in names if names.count(n) > 1}):
            found.append(_v("C010", _GROUNDING, f"two deliverables are named {name}"))
        draft = _Draft(id=_GROUNDING, spec=StepSpec(id="grounding", kind="agent_task", agent="critic"), cb=None, params={})
        draft.title, draft.agent = "Grounding review", "critic"
        draft.inputs = [[o.name, f"{d.id}.{o.name}", False] for d, o in deliverables]
        # M5a 11.3: one optional `<name>_grounded` and `<name>_verify` per deliverable report.md (no schema id, M5-3 ruling 2)
        pair = (("grounded", "report.md"), ("verify", "result.json"))
        draft.outputs = [ArtifactContract(name="grounding", kind="result.json")] + [
            ArtifactContract(name=f"{o.name}_{suffix}", kind=kind, optional=True)
            for _, o in deliverables if o.kind == "report.md" for suffix, kind in pair]
        for name in sorted(context.grounding_tools):
            level = _first(context.tool_levels, name)
            if level is None:
                found.append(_v("V006", _GROUNDING, f"no level for tool {name}"))
            else:
                draft.grants.append(ToolGrant(name=name, level=level))
                draft.levels[name] = level
        draft.reached = sorted(context.grounding_tools)
        draft.deps = {d.id for d, _ in deliverables}
        draft.budget = context.grounding_budget
        draft.resource = "batch"
        run.drafts.append(draft)
        # M5a 4.2 (Revisions 6 and 7; Revision 16, M5-3 ruling 14): `claims_<k>` for each deliverable producer that declares
        # `claims`, `checks_<k>` for each ancestor that declares `checks`; two sequences from 1 in plan order (the run's drafts,
        # never a set's order). `depends_on` stays the producers, so a side branch never blocks the report gate.
        producers, ancestors = {d.id for d, _ in deliverables}, _transitive(run.by_id, _GROUNDING)
        for name, among in (("claims", producers), ("checks", ancestors)):
            readers = [d for d in run.drafts if d.id in among and any(o.name == name for o in d.outputs)]
            draft.inputs += [[f"{name}_{k}", f"{d.id}.{name}", True] for k, d in enumerate(readers, 1)]
    by_id = run.by_id
    # pre-registration and the lock point
    confirmatory = []
    for cb in run.cbs:
        block = cb.loaded.spec.preregistration
        if block is not None and evaluate(parse(block.confirmatory_when), cb.ctx):
            confirmatory.append(cb)
    for cb in run.cbs:
        for d in run.drafts:
            if d.requires_lock and d.cb is cb and cb not in confirmatory:
                if cb.loaded.spec.preregistration is None:
                    found.append(_v("C009", d.id, f"{d.id} requires the lock, but {cb.id} has no pre-registration block"))
                else:
                    d.requires_lock = False   # an informational block: the flag is ignored (M3a lead ruling)
    if len(confirmatory) > 1:
        both = ", ".join(c.id for c in confirmatory)
        found.append(_v("C009", None, f"two cookbooks have a confirmatory pre-registration: {both}"))
    elif confirmatory:
        cb = confirmatory[0]
        prereg, named, problems = _build_prereg(run, cb)
        found += problems
        if prereg is not None:
            run.prereg, run.prereg_cb = prereg, cb.id
            own = [d for d in run.drafts if d.cb is cb]
            marked = [d for d in own if d.requires_lock]
            lock: _Draft | None = None
            if len(marked) > 1:
                found.append(_v("C009", None, "two steps require the lock: " + ", ".join(d.id for d in marked)))
            elif marked:
                lock = marked[0]
            else:
                refs = [_split_plan_ref(s[len("$steps."):], set(by_id)) for s in named]
                if named:
                    needed = {r[0] for r in refs if r}
                    candidates = [d for d in own if d.spec.kind == "agent_task" and None not in refs
                                  and needed <= _transitive(by_id, d.id)]
                else:
                    candidates = [d for d in own if d.spec.kind == "agent_task" and d.agent == "analyst"]
                if candidates:
                    lock = candidates[0]
                else:
                    found.append(_v("C009", None, f"{cb.id}: no step can be the lock step"))
            if lock is not None:
                lock.requires_lock = True
                lock.confirmatory = True
                for d in run.drafts:
                    if lock.id in _transitive(by_id, d.id):
                        d.confirmatory = True
    # M5a 4.2 at every tier (Revision 16, M5-3 rulings 1 and 7, M5-2 ruling 20): a confirmatory step whose agent may hold
    # prereg.deviate gets that grant and, when it declares a result.json output other than claims and checks, the gating
    # stat.prereg_followed entry, unless its built grants or checks hold them; the entry never depends on the catalogue
    for d in run.drafts:
        if not (d.confirmatory and d.agent is not None and any(
                fnmatch.fnmatchcase("prereg.deviate", p) for p in context.agent_tools.get(d.agent, ()))):
            continue
        if not any(g.name == "prereg.deviate" for g in d.grants):
            d.grants.append(ToolGrant(name="prereg.deviate", level="L0"))
        reports = any(o.kind == "result.json" and o.name not in _RUNTIME_OUTPUTS for o in d.outputs)
        if reports and not any(c.id == _PREREG for c in d.checks):
            d.checks.append(CheckSpec(id=_PREREG, args={}, on_fail="gate"))
    return found


# --- stage 7: budgets and ETA ----------------------------------------------------------------------------------------------


def _budget_number(raw: Any, params: dict[str, Any], what: str) -> int | float:
    value = raw
    if isinstance(raw, str):
        form = classify(raw)
        if form.kind == "reference" and form.root == "params":
            value = params[form.path[0]]
        elif form.kind == "arithmetic":
            value = resolve_arithmetic(raw, params)
        else:
            raise _Fail("C008", f"{what}: {raw!r} is not a number")
    if not _is_number(value):
        raise _Fail("C008", f"{what}: {value!r} is not a number")
    return value


def _step_budget(d: _Draft, context: PolicyContext, tier: str) -> Budget:
    spec = d.spec
    if spec.kind == "gate":
        return Budget(usd=0, tokens=0, wall_s=0, tool_calls=0, sandbox_cpu_s=0)
    authored: BudgetSpec = spec.budget or BudgetSpec()
    raws = {f: getattr(authored, f) for f in ("usd", "tokens", "wall_s", "tool_calls", "sandbox_cpu_s")}
    if isinstance(raws["usd"], dict):                    # M3a Revision 2: the run's tier picks its own cap
        if tier not in raws["usd"]:
            raise _Fail("C008", f"budget.usd names no cap for tier {tier}")
        raws["usd"] = raws["usd"][tier]
    if spec.kind == "tool":
        defaults = {"usd": 0, "tokens": 0, "wall_s": context.tool_wall_s, "tool_calls": 1, "sandbox_cpu_s": 0}
        raws = {f: defaults[f] if raws[f] is None else raws[f] for f in raws}
    else:
        missing = [f for f in ("usd", "tokens", "wall_s", "tool_calls") if raws[f] is None]
        if any(fnmatch.fnmatchcase(g.name, "sandbox.exec*") for g in d.grants) and raws["sandbox_cpu_s"] in (None, 0, "0"):
            missing.append("sandbox_cpu_s (above 0, for a sandbox.exec* grant)")
        if missing:
            raise _Fail("C008", f"budget lacks {', '.join(missing)}")
        raws["sandbox_cpu_s"] = 0 if raws["sandbox_cpu_s"] is None else raws["sandbox_cpu_s"]
    sandboxed = spec.kind not in ("tool", "gate") and any(fnmatch.fnmatchcase(g.name, "sandbox.exec*") for g in d.grants)
    out: dict[str, int | float] = {}
    try:
        for name, raw in raws.items():
            number = _budget_number(raw, d.params, f"budget.{name}")
            if number < 0:
                raise _Fail("C008", f"budget.{name} is {number}, below 0")
            if name == "usd":
                out[name] = round_computed(float(number))
            else:
                if isinstance(number, float) and not number.is_integer():
                    raise _Fail("C008", f"budget.{name} is {number}, which is not an integer")
                if int(number) > MAX_SAFE_INT:
                    raise _Fail("C008", f"budget.{name} is beyond 2**53 - 1")
                out[name] = int(number)
    except (ArithmeticFailure, SubstitutionError) as error:
        raise _Fail("C008", f"budget: {error}") from None
    if sandboxed and out["sandbox_cpu_s"] <= 0:
        raise _Fail("C008", "budget.sandbox_cpu_s is 0, but the step is granted sandbox.exec*")
    return Budget(**out)


def _p80(p50: float, p90: float) -> float:
    if p50 == 0:
        return 0.0
    ctx = decimal.Context(prec=28)
    d50, d90 = Decimal(repr(p50)), Decimal(repr(p90))
    estimate = ctx.multiply(d50, ctx.exp(ctx.multiply(ctx.divide(_Z80, _Z90), ctx.ln(ctx.divide(d90, d50)))))
    return min(p90, max(p50, round_computed(float(estimate))))


def _eta(d: _Draft) -> EtaPrior | None:
    prior: EtaSpec | None = d.spec.eta_prior
    if prior is None and d.cb is not None:
        prior = d.cb.loaded.spec.eta_priors.get(d.spec.id)
    if prior is None:
        return None
    return EtaPrior(p50_s=prior.p50_s, p80_s=_p80(prior.p50_s, prior.p90_s))


def _stage7(run: _Run) -> tuple[list[PlanViolation], Budget | None]:
    found: list[PlanViolation] = []
    for d in run.drafts:
        if d.id == _GROUNDING:
            continue
        try:
            d.budget = _step_budget(d, run.context, run.tier)
        except _Fail as failure:
            found.append(_v("C008", d.id, failure.message))
        d.eta = _eta(d)
    caps = run.context.caps[run.tier]
    usd, wall = Decimal(0), 0
    for cb in run.cbs:
        entry = cb.loaded.spec.budgets.get(run.tier)
        if entry is None:
            found.append(_v("C008", None, f"{cb.id} has no budgets entry for tier {run.tier}"))
        else:
            usd += Decimal(repr(entry.usd))
            wall += entry.wall_s
    tokens = sum(d.budget.tokens for d in run.drafts if d.budget is not None)
    if wall > MAX_SAFE_INT or tokens > MAX_SAFE_INT:
        found.append(_v("C008", None, "a budget sum is beyond 2**53 - 1"))
    if found:
        return found, None
    return [], Budget(
        usd=round_computed(min(float(usd), caps.usd)), tokens=tokens,
        wall_s=wall if caps.wall_s is None else min(wall, caps.wall_s),
        tool_calls=caps.tool_calls, sandbox_cpu_s=caps.sandbox_cpu_s)


# --- stage 8: assemble -----------------------------------------------------------------------------------------------------


def _assemble(run: _Run, budgets: Budget) -> PlanRevision:
    request, catalogue = run.request, run.catalogue
    index = {d.id: i for i, d in enumerate(run.drafts)}
    steps = []
    for d in run.drafts:
        spec = d.spec
        grounding = d.id == _GROUNDING
        steps.append(Step(
            id=d.id, title=d.title, kind=spec.kind, agent=d.agent, desk=d.desk, skills=d.skills,
            origin=None if d.cb is None else Origin(cookbook=d.cb.id, version=d.cb.loaded.spec.version, step=spec.id),
            when=d.when, tool=d.tool, args=d.args, ask=d.ask,
            depends_on=tuple(sorted(d.deps, key=index.__getitem__)),
            inputs=tuple(InputBinding(name=n, source=s, optional=o) for n, s, o in sorted(d.inputs, key=lambda i: i[0])),
            outputs=tuple(sorted(d.outputs, key=lambda o: o.name)), tools=tuple(sorted(d.grants, key=lambda g: g.name)),
            side_effect_max="L0" if grounding else spec.side_effect_max, checks=tuple(d.checks), critic=d.critic, budget=d.budget,
            retry=RetryPolicy(max_attempts=2, on=("transient",)) if grounding else (
                RetryPolicy(**spec.retry.model_dump()) if spec.retry is not None else RetryPolicy()),
            on_exhausted="degrade:ungrounded_report" if grounding else spec.on_exhausted, gate=d.gate, resource=d.resource,
            confirmatory=d.confirmatory, requires_lock=d.requires_lock, map_over=spec.over, map_item=spec.item, eta_prior=d.eta))
    used_packs: set[str] = set()
    used_tables: set[str] = set()
    for s in steps:
        used_packs.update(s.skills)
        for c in s.checks:
            info = catalogue.checks.get(c.id)
            if info is not None:
                used_packs.add(info.pack)
        if s.critic is not None and (named := _RUBRIC_PATH.match(s.critic.rubric)):
            used_packs.add(named.group(1))
        if s.tool == "tables.evaluate" and isinstance(s.args.get("table"), str) and s.args["table"] in catalogue.tables:
            used_tables.add(s.args["table"])
    for choice in run.choices:
        used_tables.add(choice.table)
    used_packs.update(catalogue.tables[t].pack for t in used_tables if t in catalogue.tables)
    sandboxed = any(fnmatch.fnmatchcase(g.name, "sandbox.exec*") for s in steps for g in s.tools) or any(
        s.tool == "profiler.profile" for s in steps)                  # the profiler's tool step runs in ds-py too (eda.data_card)
    images = tuple(sorted((n, dg) for n, dg in request.images.items() if n == "ds-py" and sandboxed))
    inputs = tuple(sorted(request.inputs, key=lambda i: i.name))
    seed = int(digest({"goal": request.goal, "inputs": [[i.name, i.sha256] for i in inputs],
                       "success_criteria": list(request.success_criteria)})[:13], 16)
    used_prompts = sorted({name for s in steps for name in step_prompts(s)})   # M5a 4.2, M5-3 ruling 16: used_prompts(plan)
    pins = Pins(
        engines_snapshot=engines_pin(request.engines),
        cookbooks=tuple(sorted((cb.id, cb.loaded.spec.version, cb.loaded.digest) for cb in run.cbs)),
        skills=tuple(sorted((p, catalogue.packs[p].digest) for p in used_packs if p in catalogue.packs)),
        tables=tuple(sorted((t, catalogue.tables[t].digest) for t in used_tables if t in catalogue.tables)),
        images=images, seed_root=seed,
        prompts=tuple((name, request.prompts[name]) for name in used_prompts if name in request.prompts))
    return PlanRevision(
        schema_v=1, run_id=request.run_id, project=request.project, revision=request.revision,
        parent_revision=request.parent_revision, reason=request.reason, tier=run.tier, goal=request.goal,
        success_criteria=request.success_criteria, data_policy=request.data_policy, pins=pins,
        params={cb.id: cb.params for cb in run.cbs}, inputs=inputs, budgets=budgets, policy=run.context.gate_policy,
        preregistration=run.prereg, choices=tuple(sorted(run.choices, key=lambda c: c.choice_id)), steps=tuple(steps),
        selection="owner_pinned" if run.tier == "T1" and request.selection.rationale == OWNER_PINNED else "classified")


# --- late choices (M7 §32.7) ------------------------------------------------------------------------------------------------


def _can_match(cell: Any, inputs: Any, path: str) -> bool:
    """Whether a condition cell can still match at run time: a reference on its path can be anything; a literal is tested."""
    node = inputs
    for part in path.split("."):
        if not isinstance(node, Mapping):
            return _has_reference(node) or cell.matches(False, None)
        if part not in node:
            return cell.matches(False, None)
        node = node[part]
    return _has_reference(node) or cell.matches(True, node)


def late_choices(plan: PlanRevision, catalogue: Catalogue) -> tuple[tuple[str, str, tuple[dict[str, str], ...]], ...]:
    """`(step id, table key, candidates)` of each `tables.evaluate` step whose choice is made at run time (module docstring)."""
    found = []
    for s in plan.steps:
        name = s.args.get("table") if s.tool == "tables.evaluate" else None
        table = catalogue.tables.get(name) if isinstance(name, str) else None
        inputs = s.args.get("inputs", {})
        if table is None or not _has_reference(inputs):
            continue
        given = _drop_nulls(inputs)
        out = f"out.{'test' if 'test' in table.outputs else table.outputs[0]}"
        found.append((s.id, table.key, tuple(
            {"rule_id": row["rule_id"], out: row[out], "why_not": row["why_not"]} for row in table.rows
            if all(_can_match(parse_cell(row[column]), given, column) for column in table.conditions))))
    return tuple(found)


# --- the entry point -------------------------------------------------------------------------------------------------------


def compile_plan(request: CompileRequest, catalogue: Catalogue, context: PolicyContext) -> CompileResult:
    run = _Run(request=request, catalogue=catalogue, context=context, tier=request.selection.tier)
    violations, warnings = _stage1(run)
    if violations:
        return Invalid(violations=_sorted(violations), warnings=_sorted(warnings))
    outcome = _stage2(run)
    if outcome and isinstance(outcome[0], PlanViolation):
        return Invalid(violations=_sorted(outcome), warnings=_sorted(warnings))
    if outcome:
        return NeedsAnswers(questions=tuple(outcome))
    for stage in (_stage3, _stage4, _stage5, _stage6):
        violations = stage(run)
        if violations:
            return Invalid(violations=_sorted(violations), warnings=_sorted(warnings))
    violations, budgets = _stage7(run)
    if violations:
        return Invalid(violations=_sorted(violations), warnings=_sorted(warnings))
    plan = _assemble(run, budgets)
    violations = list(validate_plan(plan, catalogue=catalogue, context=context, engines=request.engines))
    if violations:
        return Invalid(violations=_sorted(violations), warnings=_sorted(warnings))
    if run.tier in ("T2", "T3"):   # M5a 9.1, Revision 16 M5-3 ruling 13: after validation; plan.choices are sorted by choice_id
        recorded = {c.choice_id for c in request.choices}
        ties = tuple(c for c in plan.choices if c.tie and c.choice_id not in recorded)
        if ties:
            return NeedsChoice(choices=ties)
    return Compiled(plan=plan, digest=plan_digest(plan), warnings=_sorted(warnings))


