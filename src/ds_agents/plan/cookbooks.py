"""Cookbook front matter, the load rules and the cookbook digest (docs/contracts/M3a.md sections 2.4, 2.5, 2.8; M3a-D43).

Contract:
- The models are the cookbook front matter, field for field. `CookbookSpec.model_json_schema()` is
  contracts/schemas/cookbook.v1.json. Their types are strict: a YAML `yes` or `on` is a string and is refused where a bool is
  needed, a bool is never an int, an int is never a string. A rule that belongs to one model (the per-kind rules of a step, M1's
  `OwnerAsk` rules, "exactly one of required, required_if, default") is a validator of that model, so a free step meets the same
  rule; a rule across the cookbook (unique step ids, plan-id length, the `budgets` entries) is checked by `load_cookbook`.
- `load_cookbook(path, *, root)` reads one file and returns a `LoadedCookbook`, or raises `ContentError` with every issue it
  found. Staging: L001, L002, L003, a non-mapping root and a missing or unclosed `---` fence each stop the load at once, because
  nothing after them can be read; a failed model stops it before the cross-checks (L004, with the L005 found so far); the
  cross-checks L005 to L009, L012, L015 and L016 (rules ii and iii) are all collected. An issue carries the line and column of
  the offending node: a mapping entry is at its key, a list item at its start, and a missing key at the nearest node above it.
- The display keys (M5a Revision 21, amending M3a 2.4): `CookbookSpec.explain` and each param's `label`, `explain` and (enum
  only, L004) `value_labels`. They are display only: no prompt builder, compiler stage or decision table reads them; they are
  digested with the rest of the file. L015: a `stable` cookbook has `explain` and each of its params `label` and `explain`.
  L016 (ii): a param's label and explain texts hold no literal of its own default, min or max; (iii): `value_labels` has
  exactly the keys of `values`. L016 rule (i), the method tokens of the cookbook's tables, is plan/catalogue.py's.
- A param's `forbidden_if` (the lead, 2026-11-26) is a condition over params, like `required_if`, and outside the "exactly one
  of" rule. L004: a param whose `required_if` and `forbidden_if` can both hold, checked by enumerating the params both read
  when each is an enum or a bool (at most MAX_OVERLAP_CASES assignments); a condition over any other param is not checked.
- The digest is `digest({"front_matter": <parsed YAML>, "body": <text after the closing fence line>})`. The text is normalised
  first (content.normalise_text), so line ends and the order, spacing and comments of the YAML do not change it.
- `LoadedCookbook.sections` maps each step id to the text of its `### ` heading section in `## Procedure`.

Reads one file; no other I/O."""
from __future__ import annotations

import fnmatch
import itertools
import math
import re
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, ValidationError, WrapValidator, model_validator
from pydantic_core import InitErrorDetails

from .canonical import CanonicalizationError, digest
from .conditions import ConditionSyntaxError, evaluate, parse, paths
from .content import (
    ContentError,
    ContentIssue,
    DollarError,
    Marks,
    check_place,
    classify,
    issue_at,
    new_issue,
    normalise_text,
    parse_yaml,
    pydantic_issues,
)
from .ir import (
    CHECK_ID,
    DESK,
    HYPOTHESIS_ID,
    NAME,
    ON_EXHAUSTED,
    AgentId,
    ArtifactKind,
    CookbookIdStr,
    Frozen,
    Json,
    NameStr,
    SchemaIdStr,
    SemverStr,
    Sha256Str,
    SideEffect,
    ToolNameStr,
)

__all__ = [
    "AcceptanceSpec", "AskSpec", "BudgetSpec", "ChangelogEntry", "CookbookSpec", "EtaSpec", "ExplainSpec", "HypothesisSpec",
    "InputSpec", "KnowledgeSpec", "LoadedCookbook", "Match", "OutputSpec", "ParamSpec", "PreregSpec", "ProducesSpec",
    "RequiresSpec", "RetrySpec", "SkillRef", "StepSpec", "explain_texts", "front_matter_end", "load_cookbook", "refuse_links",
    "relative_path",
]

Flag = StrictBool
Count = StrictInt                                                   # an int; never a bool, a float or a string
Real = Annotated[StrictFloat, Field(allow_inf_nan=False)]           # an int or a float; never a bool or a string


def _expected(what: str) -> WrapValidator:
    """One clear error for a union field instead of one per member of the union (the JSON schema stays the union)."""
    def check(value, handler):
        try:
            return handler(value)
        except ValidationError:
            raise ValueError(f"{what} is expected, found {value!r}") from None
    return WrapValidator(check)


PARAM_TYPE = (r"^(string|int|float|bool|enum|column_ref|column_list|table_ref|date|duration|json"
              r"|list\[(string|int|float|bool|date|duration|column_ref|json)\])$")
RUBRIC_PATH = r"^skills/[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*/rubrics/[A-Za-z0-9_][A-Za-z0-9_.-]*\.md$"
TABLE_PATH = r"^skills/([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)/tables/([A-Za-z0-9_][A-Za-z0-9_.-]{0,145}\.csv)$"  # name <= 150 (B3)
SOURCE = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"                      # "<step>.<output>"
FREE_SOURCE = r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$"                  # a free step's "<plan step id>.<output>" (section 4.4)
FREE_DEPENDENCY = r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$"              # a free step's plan step id
CHANGELOG_DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
MAX_PLAN_ID = 128                                                   # M1's STEP_ID

# --- the models (section 2.4) ----------------------------------------------------------------------------------------------


class Match(Frozen):
    intents: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    data_kinds: tuple[str, ...] = ()
    question_kinds: tuple[str, ...] = ()


Label = Annotated[str, Field(min_length=1, max_length=60)]


class ExplainSpec(Frozen):                              # display only (M5a Revision 21): no prompt, compiler or table reads it
    plain: Annotated[str, Field(min_length=1, max_length=400)]       # for the owner, no jargon
    technical: Annotated[str, Field(min_length=1, max_length=600)]   # for a reader who knows the method family


class ParamSpec(Frozen):
    type: Annotated[str, Field(pattern=PARAM_TYPE)]
    description: str | None = None
    required: Flag = False
    required_if: str | None = None                      # condition over params only
    forbidden_if: str | None = None                     # condition over params only; not part of the "exactly one of" rule
    default: Json = None                                # presence matters: model_fields_set tells "default: null" from no default
    values: tuple[str, ...] | None = None               # enum only, and required for enum
    min: Real | None = None                             # int and float, and the elements of list[int] / list[float]
    max: Real | None = None
    label: Label | None = None                          # display only (M5a Revision 21): the form's field name
    explain: ExplainSpec | None = None
    value_labels: dict[str, Label] | None = None        # enum only: a plain label per value

    @model_validator(mode="after")
    def _rules(self) -> ParamSpec:
        problems = []
        if int(self.required) + int(self.required_if is not None) + int("default" in self.model_fields_set) != 1:
            problems.append("exactly one of `required: true`, `required_if` and `default` is needed")
        if self.type == "enum":
            if not self.values:
                problems.append("an enum param needs a non-empty `values`")
        elif self.values is not None:
            problems.append("`values` is for enum params only")
        if self.value_labels is not None and self.type != "enum":
            problems.append("`value_labels` is for enum params only")
        if (self.min is not None or self.max is not None) and self.type not in ("int", "float", "list[int]", "list[float]"):
            problems.append("`min` and `max` are for int and float params (and list[int], list[float])")
        if self.min is not None and self.max is not None and self.min > self.max:
            problems.append("`min` is above `max`")
        if problems:
            raise ValueError("; ".join(problems))
        return self


class RequiresSpec(Frozen):
    name: NameStr
    kind: ArtifactKind
    contract: SchemaIdStr | None = None
    when: str | None = None


class ProducesSpec(Frozen):
    name: NameStr
    kind: ArtifactKind
    schema_: SchemaIdStr | None = Field(None, alias="schema")
    deliverable: Flag = False
    optional: Flag = False
    when: str | None = None


class HypothesisSpec(Frozen):
    id: Annotated[str, Field(pattern=HYPOTHESIS_ID)]
    claim: str
    family: str
    sided: str = "two"                                  # literal, or a $params reference
    alpha: Annotated[Real | str | None, _expected("a number or a $params reference")] = None     # literal, or a reference


class PreregSpec(Frozen):
    model_config = ConfigDict(extra="allow")            # every other key is a locked field

    confirmatory_when: str                              # a condition with compile-time roots, or "true"/"false"
    primary_metric: str
    hypotheses: tuple[HypothesisSpec, ...] = ()
    alpha: Annotated[Real | str | None, _expected("a number or a $params reference")] = None
    multiplicity: str = "holm"
    stop_rule: str = "fixed_horizon"
    cv_scheme: str | None = None
    holdout_fingerprint: str | None = None
    baselines: Annotated[tuple[str, ...] | str, _expected("a list of strings or a $params reference")] = ()
    guardrails: Annotated[tuple[str, ...] | str, _expected("a list of strings or a $params reference")] = ()
    exploratory_allowed: Flag = True
    outcome_blind_profile: Flag = True


class SkillRef(Frozen):
    id: str
    when: str                                           # compile-time condition


class InputSpec(Frozen):
    name: NameStr
    # "<step>.<output>" of the same cookbook (SOURCE); a free step's is "<plan step id>.<output>" (FREE_SOURCE). StepSpec checks
    # the pattern by the step's kind, so a lone InputSpec holds any string.
    from_: str | None = Field(None, alias="from")
    optional: Flag = False


class OutputSpec(Frozen):                               # no `deliverable`: deliverables are declared in `produces`
    name: NameStr
    kind: ArtifactKind
    schema_: SchemaIdStr | None = Field(None, alias="schema")


class AcceptanceSpec(Frozen):
    check: str                                          # CHECK_ID, or "critic"
    args: dict[str, Json] = {}
    on_fail: Literal["retry", "gate", "abort", "warn"] | None = None    # "degrade" and "degrade:<name>" are refused (M3a-D34)
    blocking: Flag | None = None
    when: str | None = None                             # compile-time condition
    rubric: str | None = None                           # critic only, and required there: "skills/<pack>/rubrics/<file>.md"
    min_score: Real | None = None                       # critic only

    @model_validator(mode="after")
    def _critic_rules(self) -> AcceptanceSpec:
        problems = []
        if self.check == "critic":
            if self.rubric is None or not re.fullmatch(RUBRIC_PATH, self.rubric):
                problems.append("a critic entry needs a `rubric` of the form skills/<pack>/rubrics/<file>.md")
            if self.min_score is not None and not 0 <= self.min_score <= 1:
                problems.append("`min_score` is between 0 and 1")
        else:
            if not re.fullmatch(CHECK_ID, self.check):
                problems.append("`check` is a check id (<family>.<name>) or `critic`")
            if self.rubric is not None or self.min_score is not None:
                problems.append("`rubric` and `min_score` belong to `check: critic`")
        if problems:
            raise ValueError("; ".join(problems))
        return self


class BudgetSpec(Frozen):
    # str: reference or sum; a {tier: number} map gives each tier its own cap (M3a Revision 2: T1's 0.25 ceiling holds T1 only)
    usd: Annotated[Real | str | dict[Literal["T1", "T2", "T3"], Real] | None,
                   _expected("a number, a $params reference, arithmetic or a {T1|T2|T3: number} map")] = None
    tokens: Annotated[Count | str | None, _expected("an int, a $params reference or arithmetic")] = None
    wall_s: Annotated[Count | str | None, _expected("an int, a $params reference or arithmetic")] = None
    tool_calls: Annotated[Count | str | None, _expected("an int, a $params reference or arithmetic")] = None
    sandbox_cpu_s: Annotated[Count | str | None, _expected("an int, a $params reference or arithmetic")] = None


class RetrySpec(Frozen):
    max_attempts: Annotated[Count, Field(ge=1)] = 2
    on: tuple[Literal["transient", "acceptance_failed", "timeout", "oom"], ...] = ("transient", "acceptance_failed")
    fresh_context: Flag = True
    larger_profile_on_oom: Flag = True


class EtaSpec(Frozen):
    p50_s: Annotated[Real, Field(ge=0)]
    p90_s: Real                                         # p90_s >= p50_s, and p50_s == 0 requires p90_s == 0: L009


class AskSpec(Frozen):                                  # M1 OwnerAsk's rules hold at load
    kind: Literal["approve", "question", "choose"]
    prompt: str
    fields: tuple[NameStr, ...] = ()
    options: tuple[str, ...] = ()
    default: Json = None
    timeout_s: Annotated[Count, Field(ge=1)] = 86_400
    options_from: NameStr | None = None                 # choose: an input NAME bound to a tables.evaluate output (M5-6b)

    @model_validator(mode="after")
    def _the_default_fits_the_kind(self) -> AskSpec:
        # A question's default is required unless it is a parameter question; the cookbook-level check decides that.
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("`fields` are unique")
        if self.options_from is not None:
            if self.kind != "choose" or self.options or self.default is not None:
                raise ValueError("`options_from` belongs to a choose ask with no `options` and no `default`")
        elif self.kind == "approve":
            if self.default not in ("approve", "reject"):
                raise ValueError("an approve ask needs the default 'approve' or 'reject'")
        elif self.kind == "question":
            if self.default is not None and (not isinstance(self.default, dict) or not set(self.default) <= set(self.fields)):
                raise ValueError("a question's default is a {field: value} mapping with keys within `fields`")
        else:
            if len(self.options) < 2:
                raise ValueError("a choose ask needs at least two options")
            if self.default is not None and self.default not in self.options:
                raise ValueError("a choose ask's default is one of its options, or null")
        return self


def _table_args_problems(args: dict[str, Json]) -> list[str]:
    problems = []
    if not (isinstance(args.get("table"), str) and re.fullmatch(TABLE_PATH, args["table"])):
        problems.append("a tables.evaluate step's args.table is a literal skills/<pack>/tables/<file>.csv")
    if not isinstance(args.get("inputs"), dict):
        problems.append("a tables.evaluate step's args.inputs is a mapping")
    return problems


class StepSpec(Frozen):
    id: NameStr                                         # unique in the cookbook
    title: str | None = None
    kind: Literal["agent_task", "tool", "knowledge", "gate", "map", "reduce", "free"]
    when: str | None = None
    depends_on: tuple[str, ...] = ()                    # step ids (NAME); a free step's are plan step ids (FREE_DEPENDENCY)
    agent: AgentId | None = None
    desk: str | None = None                             # short form "statistics", or "<agent>.<desk>"
    skills: tuple[str | SkillRef, ...] | None = None    # None: the cookbook's skills
    tool: ToolNameStr | None = None
    args: dict[str, Json] = {}
    inputs: tuple[InputSpec, ...] = ()
    outputs: tuple[OutputSpec, ...] = ()
    tools: tuple[ToolNameStr, ...] = ()
    side_effect_max: SideEffect = "L1"
    acceptance: tuple[AcceptanceSpec, ...] = ()
    budget: BudgetSpec | None = None
    retry: RetrySpec | None = None
    on_exhausted: Annotated[str, Field(pattern=ON_EXHAUSTED)] = "replan"
    eta_prior: EtaSpec | None = None
    gate: AskSpec | None = None
    over: NameStr | None = None                         # map: an input NAME
    item: NameStr | None = None                         # map: a NAME
    requires_lock: Flag = False

    # the language-neutral form of _the_reference_patterns: a free step names plan ids, every other kind names its own steps
    model_config = ConfigDict(json_schema_extra={
        "if": {"properties": {"kind": {"const": "free"}}, "required": ["kind"]},
        "then": {"properties": {"depends_on": {"items": {"pattern": FREE_DEPENDENCY}},
                                "inputs": {"items": {"properties": {"from": {"pattern": FREE_SOURCE}}}}}},
        "else": {"properties": {"depends_on": {"items": {"pattern": NAME}},
                                "inputs": {"items": {"properties": {"from": {"pattern": SOURCE}}}}}},
    })

    @model_validator(mode="after")
    def _the_reference_patterns(self) -> StepSpec:
        """A cookbook step names steps of its cookbook (NAME, SOURCE); a free step names plan step ids. The error is a field's."""
        free = self.kind == "free"
        wrong = [(("depends_on", i), dep, FREE_DEPENDENCY if free else NAME) for i, dep in enumerate(self.depends_on)]
        wrong += [(("inputs", i, "from"), item.from_, FREE_SOURCE if free else SOURCE)
                  for i, item in enumerate(self.inputs) if item.from_ is not None]
        wrong = [(loc, value, pattern) for loc, value, pattern in wrong if not re.fullmatch(pattern, value)]
        if wrong:
            raise ValidationError.from_exception_data("StepSpec", [
                InitErrorDetails(type="string_pattern_mismatch", loc=loc, input=value, ctx={"pattern": pattern})
                for loc, value, pattern in wrong])
        return self

    @model_validator(mode="after")
    def _the_kind_rules(self) -> StepSpec:
        problems = []
        kind = self.kind
        critics = [a for a in self.acceptance if a.check == "critic"]
        if self.desk is not None and not (re.fullmatch(NAME, self.desk) or re.fullmatch(DESK, self.desk)):
            problems.append("`desk` is a short name or <agent>.<desk>")
        if len(critics) > 1:
            problems.append("a step has at most one `check: critic` entry")
        if self.gate is not None and kind != "gate":
            problems.append("`gate` appears only on a step of kind gate")
        if kind in ("agent_task", "map", "reduce") and self.agent is None:
            problems.append(f"a {kind} step needs an `agent`")
        if kind == "map" and (self.over is None or self.item is None):
            problems.append("a map step needs `over` and `item`")
        if kind == "knowledge" and self.agent not in (None, "researcher"):
            problems.append("a knowledge step's agent is absent or `researcher`")
        if kind == "tool":
            if self.tool is None:
                problems.append("a tool step needs a `tool`")
            elif fnmatch.fnmatchcase(self.tool, "sandbox.exec*"):
                problems.append("a tool step's `tool` never matches `sandbox.exec*`: a kernel runs only in an agent-run step")
            for name, present in (("agent", self.agent is not None), ("skills", self.skills is not None),
                                  ("tools", bool(self.tools)), ("critic", bool(critics))):
                if present:
                    problems.append(f"a tool step has no `{name}`")
            if self.tool == "tables.evaluate":
                problems += _table_args_problems(self.args)
        if kind == "gate":
            if self.gate is None:
                problems.append("a gate step needs a `gate`")
            for name, present in (("acceptance", bool(self.acceptance)), ("tools", bool(self.tools)),
                                  ("tool", self.tool is not None), ("args", bool(self.args))):
                if present:
                    problems.append(f"a gate step has no `{name}`")
            late = self.gate is not None and self.gate.options_from is not None
            if late and [o.kind for o in self.outputs] != ["method_choice.json"]:
                problems.append("a gate with `options_from` declares exactly one output, of kind method_choice.json")
        if problems:
            raise ValueError("; ".join(problems))
        return self


class KnowledgeSpec(Frozen):
    noetrix_queries: tuple[str, ...] = ()
    argus: Literal["never", "allowed_for_current_fact", "allowed"] = "never"


class ChangelogEntry(Frozen):
    version: SemverStr
    date: Annotated[str, Field(pattern=CHANGELOG_DATE)]     # a string: the YAML subset has no timestamps
    note: str


class CookbookSpec(Frozen):
    id: CookbookIdStr
    version: SemverStr
    title: str
    area: str
    status: Literal["draft", "stable", "deprecated"]
    tier_min: Literal["T1", "T2", "T3"]
    desk: Annotated[str, Field(pattern=DESK)]
    match: Match
    params: dict[NameStr, ParamSpec]
    requires: tuple[RequiresSpec, ...]
    produces: tuple[ProducesSpec, ...]
    preregistration: PreregSpec | None
    skills: tuple[str, ...]
    steps: Annotated[tuple[StepSpec, ...], Field(min_length=1)]
    budgets: dict[Literal["T1", "T2", "T3"], BudgetSpec]        # usd and wall_s required in each entry
    eta_priors: dict[str, EtaSpec]                              # keys are step ids
    knowledge: KnowledgeSpec
    goldens: tuple[str, ...]                                    # not checked by the loader (cookbook-factory proves them)
    changelog: tuple[ChangelogEntry, ...]
    explain: ExplainSpec | None = None                          # display only (M5a Revision 21)


class LoadedCookbook(Frozen):
    spec: CookbookSpec
    digest: Sha256Str
    path: str                                                   # "cookbooks/<area>/<name>.md"
    front_matter: dict[str, Json]                               # the parsed YAML, as digested
    sections: dict[str, str]                                    # step id -> its Procedure section text


# --- reading the file (L001 to L005) ---------------------------------------------------------------------------------------


def relative_path(path: Path, root: Path) -> str:
    """`path` below `root` as a POSIX string. L005 when it is not below `root` or has a `.` or `..` segment (checked before any
    file is read, since the path is only lexically below the root)."""
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        message = f"the file is not under the content root {root.as_posix()}"
        raise ContentError([new_issue("L005", path.as_posix(), message)]) from None
    if any(part in (".", "..") for part in rel.split("/")):
        raise ContentError([new_issue("L005", rel, "a path with a `.` or `..` segment is not allowed")])
    return rel


def refuse_links(root: Path, rel: str) -> None:
    """L005 when `rel` or a directory above it, below `root`, is a symbolic link (or a Windows junction)."""
    current = root
    for part in rel.split("/"):
        current = current / part
        if current.is_symlink() or current.is_junction():
            link = current.relative_to(root).as_posix()
            raise ContentError([new_issue("L005", rel, f"symbolic links are not allowed: {link} is a link")])


def front_matter_end(lines: list[str], rel: str) -> int:
    """The index of the closing `---` line. L005 when the file does not start with `---` or the fence is never closed."""
    if lines[0] != "---":
        raise ContentError([new_issue("L005", rel, "the file starts with a `---` line that opens the front matter", 1, 1)])
    for index in range(1, len(lines)):
        if lines[index] == "---":
            return index
    raise ContentError([new_issue("L005", rel, "the front matter opened on line 1 is never closed by a `---` line", 1, 1)])


def _layout(rel: str, data: dict, marks: Marks) -> list[ContentIssue]:
    """L005: the path is cookbooks/<area>/<id without area>.md, `area` is the directory, and no `digest` key is authored."""
    found = []
    parts = rel.split("/")
    if len(parts) != 3 or parts[0] != "cookbooks" or not parts[2].endswith(".md"):
        found.append(new_issue("L005", rel, "a cookbook lives at cookbooks/<area>/<name>.md"))
    else:
        directory, stem = parts[1], parts[2][: -len(".md")]
        if isinstance(data.get("id"), str) and data["id"] != f"{directory}.{stem}":
            found.append(issue_at("L005", rel, marks, ("id",), f"the id of {rel} is {directory}.{stem}, not {data['id']}"))
        if isinstance(data.get("area"), str) and data["area"] != directory:
            message = f"the area is the directory {directory!r}, not {data['area']!r}"
            found.append(issue_at("L005", rel, marks, ("area",), message))
    if "digest" in data:
        found.append(issue_at("L005", rel, marks, ("digest",), "`digest` is computed from the file and is never authored"))
    return found


# --- cross-checks over the valid spec (L004 shape, L006 to L009) -----------------------------------------------------------

Loc = tuple[str | int, ...]

# where a front-matter string sits, by its path with list indexes (and the user-named keys of params, budgets, eta_priors) as "*"
_CONDITIONS = {
    ("params", "*", "required_if"): "params", ("params", "*", "forbidden_if"): "forbidden",
    ("requires", "*", "when"): "compile", ("produces", "*", "when"): "compile",
    ("preregistration", "confirmatory_when"): "compile", ("steps", "*", "when"): "step",
    ("steps", "*", "skills", "*", "when"): "compile", ("steps", "*", "acceptance", "*", "when"): "compile",
}
_EXACT_PLACES = {
    ("params", "*", "default"): "param_default", ("steps", "*", "title"): "text", ("steps", "*", "gate", "prompt"): "text",
}
_PREFIX_PLACES = {
    ("preregistration",): "prereg", ("steps", "*", "args"): "args", ("steps", "*", "acceptance", "*", "args"): "args",
    ("steps", "*", "budget"): "budget", ("budgets",): "literal",
}
_KINDS = {"params": "a `required_if`", "forbidden": "a `forbidden_if`", "compile": "a compile-time", "step": "a step"}
_ROOTS_OF = {
    "params": ("params",), "forbidden": ("params",), "compile": ("params", "run", "prefs"),
    "step": ("params", "run", "prefs", "steps", "inputs", "profile"),
}
_LATE = ("steps", "inputs", "profile")


def _general(loc: Loc) -> Loc:
    shape = ["*" if isinstance(part, int) else part for part in loc]
    if len(shape) > 1 and shape[0] in ("params", "budgets", "eta_priors"):
        shape[1] = "*"
    return tuple(shape)


def _strings(value: Json, loc: Loc = ()) -> Iterator[tuple[Loc, str]]:
    """Every str value of the parsed front matter (not the keys) with its path."""
    if isinstance(value, str):
        yield loc, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, (*loc, key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from _strings(item, (*loc, index))


def _condition_problems(text: str, kind: str, declared: Collection[str]) -> tuple[list[str], tuple[str, ...]]:
    """L006 problems of a condition, and the paths it reads. `kind`: params (required_if), forbidden (forbidden_if), compile or
    step (late allowed)."""
    try:
        found = paths(parse(text))
    except ConditionSyntaxError as error:
        return [str(error)], ()
    problems = []
    late = [p for p in found if p.split(".")[0] in _LATE]
    for found_path in found:
        root, _, rest = found_path.partition(".")
        if root not in _ROOTS_OF[kind]:
            readable = ", ".join(_ROOTS_OF[kind])
            problems.append(f"`{found_path}` reads {root!r}, which {_KINDS[kind]} condition cannot read (it reads {readable})")
        elif kind == "step" and late and root in ("run", "prefs"):
            problems.append(
                f"`{found_path}`: a late condition (it reads {late[0]!r}) may also read `params`, no other compile-time root")
        elif root == "run" and found_path != "run.tier":
            problems.append(f"`{found_path}`: only `run.tier` can be read from `run`")
        elif root == "params" and (not rest or rest.split(".")[0] not in declared):
            problems.append(f"`{found_path}` does not name a declared param")
    return problems, tuple(late)


def _is_parameter_question(step: StepSpec, params: Collection[str]) -> bool:
    return step.kind == "gate" and step.gate is not None and step.gate.kind == "question" and bool(step.gate.fields) and all(
        field in params for field in step.gate.fields)


def _shape_problems(spec: CookbookSpec) -> list[tuple[Loc, str]]:
    """L004 for what no single model can see: step ids, plan ids, free steps, question defaults, the budgets entries."""
    found: list[tuple[Loc, str]] = []
    first: dict[str, int] = {}
    for index, step in enumerate(spec.steps):
        if step.kind == "free":
            found.append((("steps", index, "kind"), "a cookbook has no `free` step: free steps exist only in a PlannerSelection"))
        if step.id in first:
            found.append((("steps", index, "id"), f"duplicate step id {step.id!r} (first at step {first[step.id] + 1})"))
        first.setdefault(step.id, index)
        if len(spec.id) + 1 + len(step.id) > MAX_PLAN_ID:
            found.append((("steps", index, "id"), f"the plan id {spec.id}.{step.id} is longer than {MAX_PLAN_ID} characters"))
        gate = step.gate
        if gate is not None and gate.kind == "question" and not isinstance(gate.default, dict) and not _is_parameter_question(
                step, spec.params):
            found.append((("steps", index, "gate"), "a question's default is a {field: value} mapping ({} is allowed); only a "
                          "parameter question may omit it"))
    for tier, budget in spec.budgets.items():
        usd, wall = budget.usd, budget.wall_s
        if not isinstance(usd, float) or usd < 0:
            found.append((("budgets", tier), f"budgets.{tier}.usd is a number of at least 0"))
        if not isinstance(wall, int) or wall < 0:
            found.append((("budgets", tier), f"budgets.{tier}.wall_s is an int of at least 0"))
    return found


class _Names:
    """The names a cookbook declares, for L008."""

    def __init__(self, spec: CookbookSpec) -> None:
        self.params = frozenset(spec.params)
        self.requires = frozenset(r.name for r in spec.requires)
        self.outputs = {step.id: frozenset(o.name for o in step.outputs) for step in spec.steps}

    def problem(self, root: str, segments: tuple[str, ...], *, strict: bool) -> str | None:
        """Why `<root>.<segments>` names nothing in this cookbook, or None. `strict`: a `$` string, which takes no path after a
        param or input name (a condition may read into one)."""
        shown = ".".join((root, *segments))
        if not segments:
            return f"`{shown}` names nothing: a name follows `{root}.`"
        if root in ("params", "inputs"):
            declared = self.params if root == "params" else self.requires
            if segments[0] not in declared:
                what = "a param" if root == "params" else "a `requires` name"
                return f"`{shown}`: {segments[0]!r} is not {what} of this cookbook"
            if strict and len(segments) > 1:
                return f"`${shown}`: `${root}.<name>` takes a name and no path"
        elif root == "steps":
            if segments[0] not in self.outputs:
                return f"`{shown}`: {segments[0]!r} is not a step of this cookbook"
            if len(segments) < 2 or segments[1] not in self.outputs[segments[0]]:
                return f"`{shown}` names no output of step {segments[0]!r}"
        return None


def _cross_checks(spec: CookbookSpec, data: dict, rel: str, marks: Marks) -> list[ContentIssue]:
    found: list[ContentIssue] = []

    def add(code: str, loc: Loc, message: str) -> None:
        found.append(issue_at(code, rel, marks, loc, message))

    names = _Names(spec)
    for loc, message in _shape_problems(spec):
        add("L004", loc, message)
    profile_reads: list[Loc] = []
    for loc, text in _strings(data):
        shape = _general(loc)
        if shape in _CONDITIONS:
            kind = _CONDITIONS[shape]
            if kind == "step" and _is_parameter_question(spec.steps[loc[1]], spec.params):    # type: ignore[index]
                kind = "compile"                                                              # it is asked before the plan exists
            problems, reads = _condition_problems(text, kind, names.params)
            for problem in problems:
                add("L006", loc, problem)
            for read in reads:
                root, *segments = read.split(".")
                if root == "profile":
                    profile_reads.append(loc)
                elif problem := names.problem(root, tuple(segments), strict=False):
                    add("L008", loc, problem)
            continue
        place = _EXACT_PLACES.get(shape) or next((p for key, p in _PREFIX_PLACES.items() if shape[: len(key)] == key), "literal")
        try:
            form = classify(text)
        except DollarError as error:
            add("L007", loc, str(error))
            continue
        if why := check_place(form, place):
            add("L007", loc, why)
        elif form.kind == "reference":
            if form.root == "profile":
                profile_reads.append(loc)
            elif problem := names.problem(form.root, form.path, strict=True):
                add("L008", loc, problem)
        for name in form.params if form.kind != "reference" else ():
            if name not in names.params:
                add("L008", loc, f"`$params.{name}` is not a param of this cookbook")
    _profile_checks(spec, profile_reads, add)
    _graph_checks(spec, names, add)
    for index, step in enumerate(spec.steps):
        _eta_check(step.eta_prior, ("steps", index, "eta_prior"), add)
    for key, eta in spec.eta_priors.items():
        _eta_check(eta, ("eta_priors", key), add)
    _explain_checks(spec, data, add)
    _forbidden_checks(spec, add)
    return found


_ABSENT = object()
MAX_OVERLAP_CASES = 4096       # the most assignments the overlap check enumerates; a larger product is not checked


def _domain(param: ParamSpec | None) -> tuple | None:
    """The values a param can take at compile time, absent and null included, or None when they cannot be listed."""
    if param is None or param.type not in ("enum", "bool"):
        return None
    return (_ABSENT, None, *(param.values or ())) if param.type == "enum" else (_ABSENT, None, True, False)


def _forbidden_checks(spec: CookbookSpec, add) -> None:
    """L004: a param whose `required_if` and `forbidden_if` can both hold for the same params. Checked by enumeration, so only
    when both conditions parse and read only `params.<name>` paths of enum or bool params, at most MAX_OVERLAP_CASES
    assignments; otherwise not checked at load (the compiler then refuses such params with C003, as either rule says)."""
    for name, param in spec.params.items():
        if param.required_if is None or param.forbidden_if is None:
            continue
        try:
            required, forbidden = parse(param.required_if), parse(param.forbidden_if)
        except ConditionSyntaxError:
            continue                                                     # L006 already
        found = (*paths(required), *paths(forbidden))
        if any(p.count(".") != 1 or not p.startswith("params.") for p in found):
            continue                                                     # a nested path or another root (L006): not listed
        read = sorted({p.split(".", 1)[1] for p in found})
        domains = [_domain(spec.params.get(other)) for other in read]
        if any(d is None for d in domains) or math.prod(len(d) for d in domains) > MAX_OVERLAP_CASES:
            continue
        for values in itertools.product(*domains):
            params = {key: value for key, value in zip(read, values, strict=True) if value is not _ABSENT}
            if evaluate(required, {"params": params}) and evaluate(forbidden, {"params": params}):
                add("L004", ("params", name, "forbidden_if"), f"param {name!r}: its `required_if` and `forbidden_if` can both "
                    f"hold (for example with params {params})")
                break


def _profile_checks(spec: CookbookSpec, reads: list[Loc], add) -> None:
    profilers = [s for s in spec.steps if s.kind == "tool" and s.tool == "profiler.profile"]
    if not reads:
        return
    if len(profilers) != 1:
        why = f"`profile` needs the cookbook's one `profiler.profile` tool step, and this cookbook has {len(profilers)}"
    elif sum(o.kind == "profile.json" for o in profilers[0].outputs) != 1:
        why = f"the profiler step {profilers[0].id!r} needs exactly one output of kind profile.json"
    else:
        return
    for loc in reads:
        add("L008", loc, why)


def _graph_checks(spec: CookbookSpec, names: _Names, add) -> None:
    for index, step in enumerate(spec.steps):
        for j, dep in enumerate(step.depends_on):
            if dep not in names.outputs:
                add("L008", ("steps", index, "depends_on", j), f"depends_on names {dep!r}, which is not a step of this cookbook")
        for j, item in enumerate(step.inputs):
            if item.from_ is None:
                if item.name not in names.requires:
                    add("L008", ("steps", index, "inputs", j), f"input {item.name!r} has no `from` and is not a `requires` name")
                continue
            source, _, output = item.from_.partition(".")
            if source not in names.outputs:
                add("L008", ("steps", index, "inputs", j, "from"), f"`from: {item.from_}` names {source!r}, which is not a step")
            elif output not in names.outputs[source]:
                add("L008", ("steps", index, "inputs", j, "from"),
                    f"`from: {item.from_}`: step {source!r} has no output {output!r}")
        gate = step.gate
        if gate is not None and gate.kind == "question":
            of_params = [f for f in gate.fields if f in names.params]
            if of_params and len(of_params) != len(gate.fields):
                add("L008", ("steps", index, "gate", "fields"),
                    "a question asks either params of the cookbook or run-time answers, not both: " + ", ".join(gate.fields))
    produced = {o.name for step in spec.steps for o in step.outputs}
    for index, entry in enumerate(spec.produces):
        if entry.name not in produced:
            add("L008", ("produces", index), f"`produces` {entry.name!r} is output by no step")
    for key in spec.eta_priors:
        if key not in names.outputs:
            add("L008", ("eta_priors", key), f"`eta_priors` names {key!r}, which is not a step of this cookbook")


def _eta_check(eta: EtaSpec | None, loc: Loc, add) -> None:
    if eta is not None and (eta.p90_s < eta.p50_s or (eta.p50_s == 0 and eta.p90_s > 0)):
        add("L009", loc, f"p90_s ({eta.p90_s}) is below p50_s ({eta.p50_s}), or p50_s is 0 and p90_s is not")


# --- the explanations (L015, L016 rules ii and iii; M5a Revision 21) ---------------------------------------------------------


def _own_texts(param: ParamSpec) -> list[tuple[str, str]]:
    """A param's `label` and `explain` texts by their dotted key: what rule ii reads (not its `value_labels`)."""
    found = [("label", param.label)] if param.label is not None else []
    if param.explain is not None:
        found += [("explain.plain", param.explain.plain), ("explain.technical", param.explain.technical)]
    return found


def explain_texts(spec: CookbookSpec) -> list[tuple[str, str]]:
    """Every display text by its dotted front-matter key: the cookbook's `explain`, then each param's `label`, `explain` and
    `value_labels` values. L016 rule i (plan/catalogue.py) reads these."""
    found: list[tuple[str, str]] = []
    if spec.explain is not None:
        found += [("explain.plain", spec.explain.plain), ("explain.technical", spec.explain.technical)]
    for name, param in spec.params.items():
        found += [(f"params.{name}.{key}", text) for key, text in _own_texts(param)]
        found += [(f"params.{name}.value_labels.{value}", text) for value, text in (param.value_labels or {}).items()]
    return found


def _literal_pattern(value: Json) -> tuple[str, re.Pattern[str]] | None:
    """What rule ii looks for: a number as its YAML text's canonical form, bounded by characters that are not digits or `.` (a
    `.` that no digit follows ends a sentence and bounds it); a string of two or more characters as a phrase, in any case,
    bounded by characters that are not letters or digits. Bool, null, list and mapping values: None (not checked)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        shown = repr(value)
        return shown, re.compile(rf"(?<![0-9.]){re.escape(shown)}(?![0-9]|\.[0-9])")
    if isinstance(value, str) and len(value) >= 2:
        return repr(value), re.compile(rf"(?<![^\W_]){re.escape(value)}(?![^\W_])", re.IGNORECASE)
    return None


def _explain_checks(spec: CookbookSpec, data: dict, add) -> None:
    """L015: a stable cookbook has `explain` and each of its params `label` and `explain` (draft and deprecated are exempt).
    L016 (ii): a param's label and explain texts hold no literal of its own default, min or max; (iii): an enum's
    `value_labels`, when given, has exactly the keys of `values`."""
    if spec.status == "stable":
        if spec.explain is None:
            add("L015", (), "a stable cookbook needs `explain` (plain and technical)")
        for name, param in spec.params.items():
            for key in ("label", "explain"):
                if getattr(param, key) is None:
                    add("L015", ("params", name), f"param {name!r} of a stable cookbook needs `{key}`")
    for name, param in spec.params.items():
        raw = data["params"][name]
        literals = [(key, found) for key in ("default", "min", "max") if key in raw and (found := _literal_pattern(raw[key]))]
        for where, text in _own_texts(param):
            for key, (shown, pattern) in literals:
                if pattern.search(text):
                    add("L016", ("params", name, *where.split(".")),
                        f"param {name!r}: {where} states its own {key} {shown}; the form shows it from the spec")
        if param.value_labels is not None and param.values is not None and set(param.value_labels) != set(param.values):
            parts = []
            if missing := [value for value in param.values if value not in param.value_labels]:
                parts.append("missing " + ", ".join(missing))
            if extra := [key for key in param.value_labels if key not in param.values]:
                parts.append("not a value: " + ", ".join(extra))
            add("L016", ("params", name, "value_labels"),
                f"param {name!r}: the `value_labels` keys are not the `values`: " + "; ".join(parts))


# --- the body (L012) -------------------------------------------------------------------------------------------------------

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})[ ]+(.*?)[ \t]*$")       # a space after the hashes, as §2.9 reads `### `
_CODE = re.compile(r"`([^`]+)`")


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) of the ATX headings outside fenced code."""
    found, fence = [], ""
    for index, line in enumerate(lines):
        if fence:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        if opening := _FENCE.match(line):
            fence = opening.group(1)
        elif heading := _HEADING.match(line):
            found.append((index, len(heading.group(1)), heading.group(2)))
    return found


def _sections(body: str, step_ids: list[str]) -> tuple[dict[str, str], dict[str, list[int]]]:
    """Each step's section text, and the body line indexes of the `### ` headings of `## Procedure` that name each step."""
    lines = body.split("\n")
    heads = _headings(lines)
    procedure = [(index, next((i for i, level, _ in heads[k + 1:] if level <= 2), len(lines)))
                 for k, (index, level, text) in enumerate(heads) if level == 2 and text == "Procedure"]
    named: dict[str, list[int]] = {step_id: [] for step_id in step_ids}
    for index, level, text in heads:
        if level == 3 and any(start < index < end for start, end in procedure):
            for token in _CODE.findall(text):
                if token in named and index not in named[token]:
                    named[token].append(index)
    sections = {}
    for step_id, where in named.items():
        if where:
            end = next((i for i, level, _ in heads if i > where[0] and level <= 3), len(lines))
            sections[step_id] = "\n".join(lines[where[0]:end]).rstrip()
    return sections, named


# --- load_cookbook (section 2.5) -------------------------------------------------------------------------------------------


def load_cookbook(path: Path, *, root: Path) -> LoadedCookbook:
    """Read one cookbook file. Raises `ContentError` (L001 to L009, L012); an unreadable file raises `OSError`."""
    rel = relative_path(path, root)
    refuse_links(root, rel)
    text = normalise_text(path.read_bytes(), path=rel, require_nfc=True)
    lines = text.split("\n")
    close = front_matter_end(lines, rel)
    data, marks = parse_yaml("\n".join(lines[1:close]), path=rel, first_line=2)
    issues = _layout(rel, data, marks)                                  # type: ignore[arg-type]
    try:
        spec = CookbookSpec.model_validate({key: value for key, value in data.items() if key != "digest"})    # type: ignore[union-attr]
    except ValidationError as error:
        raise ContentError(issues + pydantic_issues(error, path=rel, marks=marks)) from None
    issues += _cross_checks(spec, data, rel, marks)                     # type: ignore[arg-type]
    body = "\n".join(lines[close + 1:])
    sections, named = _sections(body, [step.id for step in spec.steps])
    for index, step in enumerate(spec.steps):
        if not named[step.id]:
            issues.append(issue_at("L012", rel, marks, ("steps", index, "id"),
                                   f"step {step.id!r} has no `### ` heading naming it as `{step.id}` under `## Procedure`"))
        for later in named[step.id][1:]:
            first = close + 2 + named[step.id][0]
            issues.append(new_issue("L012", rel, f"step {step.id!r} is named by more than one heading (first at line {first})",
                                 close + 2 + later, 1))
    if issues:
        raise ContentError(issues)
    try:
        content_digest = digest({"front_matter": data, "body": body})
    except CanonicalizationError as error:
        raise ContentError([new_issue("L003", rel, f"the front matter has no canonical JSON form: {error}")]) from None
    return LoadedCookbook(spec=spec, digest=content_digest, path=rel, front_matter=data, sections=sections)    # type: ignore[arg-type]
