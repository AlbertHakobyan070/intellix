"""``dsa cookbook test <id> [--live] [--root DIR] [--checkout DIR]`` (docs/contracts/M4b.md section 11, M4-7c; M4b-D29).

Contract:
- ``register(subparsers)`` is found by M1's ``cli_*`` loader. The handler returns the exit code: 0 every assertion
  passed (or is reported ``unprovable_until:M5-2``); 1 an assertion failed; 2 a refusal (a named
  ``CookbookTestError``: unknown cookbook, no or invalid goldens, a missing ``design.py``, an unresolvable
  ``$profile`` path, ``--live`` without a runner): ``code: message`` on stderr. stdout is one JSON document (sorted
  keys): ``{cookbook, live, status, goldens: [{golden, status, assertions: [...]}]}``.
- Goldens are the cookbook's ``goldens`` front-matter paths, relative to its directory, in the shape of COOKBOOKS
  section 8.1 (``golden``, ``cookbook``, ``version_min``, ``mode``, ``params``, ``inputs``, ``owner_answers``,
  ``expect``, ``budget_max``). An input is ``{path: <file below the checkout>}`` or ``{csv: <inline text>}``.
  ``expect.failure: <code>`` (this module's reading of section 11's "failed ``clustered_units``, no test run") names a
  refusal the profile step must raise, and no test then runs.
- The pure half (hermetic, no LLM, no Docker) compiles each golden three times through ``plan.compiler.compile_plan``
  (the API ``dsa plan compile`` uses) at T1 and requires one digest; asserts ``expect.compile`` and ``must_not:
  [{method_used: ...}]`` on the plan; and computes the table choice in-process: compile stage 4 skips a
  ``tables.evaluate`` whose inputs hold a reference, so the profile's ``outcome`` and ``arms`` come from M4-7p's
  ``outcome_and_arms``, loaded by path from ``images/ds-py/dsa_kernel/design.py`` under the checkout
  (``Path(ds_agents.__file__).parents[2]``; a non-editable install ships only ``src/ds_agents`` and is refused), the
  select step's inputs are resolved from that and the params, and ``plan.tables.evaluate_table`` gives ``rule_id``,
  ``test`` and the rest.
- ``--live`` runs each golden through an injected ``LiveRunner`` (a T1 run through the gateway's command path) and
  asserts its ``MethodChoice`` records, ``truth`` within tolerance from ``result.json``, ``must_not`` and
  ``budget_max``. ``expect.checks`` are reported ``unprovable_until:M5-2`` in both halves. No concrete runner exists
  until M4-7 wires the intake and params flow: ``default_live_runner`` refuses with ``live_runner_unavailable``, never
  a silent skip. Nothing here reads a secret, a clock or the network."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import math
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, Protocol

from pydantic import ValidationError, field_validator, model_validator

import ds_agents
from ds_agents.config import paths
from ds_agents.engines.schema import EngineSpec, EnginesSnapshot, ResolvedBinding
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, Invalid, NeedsAnswers, compile_plan
from ds_agents.plan.content import ContentError, normalise_text, parse_yaml, pydantic_issues, sha256_hex
from ds_agents.plan.cookbooks import LoadedCookbook
from ds_agents.plan.ir import Frozen, GatePolicy, Json, MethodChoice, PlanRevision, RunInput, Step
from ds_agents.plan.policy import PolicyContext, load_policy_defaults, load_tier_caps
from ds_agents.plan.selection import CookbookSelection, PlannerSelection
from ds_agents.plan.tables import evaluate_table
from ds_agents.tools.builtin import drop_null_literals

__all__ = [
    "CookbookTestError", "Golden", "GoldenReport", "LiveResult", "LiveRunner", "default_live_runner", "load_design", "register",
    "run_live", "run_pure",
]

DESIGN_PATH = "images/ds-py/dsa_kernel/design.py"
RUN_ID = "run_" + "0" * 26
PROJECT = "cookbook-test"
IMAGE = "sha256:" + "0" * 64
COMPILES = 3
UNPROVABLE = "unprovable_until:M5-2"
CHECK_EXPECTATIONS = ("pass", "fail", "ask_owner")
_FIELDS = ("rule_id", "tie", "options", "missing_inputs")
_NOT_A_TRUTH_KEY = ("tolerance", "ci_covers_truth")


def _lines(issues) -> str:
    return "; ".join(f"{i.path}:{i.line}: {i.code} {i.message}" for i in issues)


class CookbookTestError(Exception):
    """A refusal (exit 2): a stable `code` and a human `message`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


# --- the golden file (COOKBOOKS section 8.1) -----------------------------------------------------------------------------------


class GoldenInput(Frozen):
    path: str | None = None
    csv: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> GoldenInput:
        if (self.path is None) == (self.csv is None):
            raise ValueError("an input is exactly one of path and csv")
        return self


class CompileExpect(Frozen):
    steps: tuple[str, ...] | None = None
    preregistration: dict[str, Json] | None = None
    gates: tuple[str, ...] | None = None


class Expect(Frozen):
    compile: CompileExpect = CompileExpect()
    method_choices: dict[str, dict[str, Json]] = {}
    checks: dict[str, Json] = {}
    truth: dict[str, Json] = {}
    deliverables: tuple[str, ...] = ()
    must_not: tuple[dict[str, Json], ...] = ()
    failure: str | None = None

    @field_validator("checks")
    @classmethod
    def _known_check_expectations(cls, checks: dict[str, Json]) -> dict[str, Json]:
        """M4b Revision 16 item 8: a check is expected to `pass`, `fail` or `ask_owner` (the run ends in its owner question)."""
        bad = {k: v for k, v in checks.items() if v not in CHECK_EXPECTATIONS}
        if bad:
            raise ValueError(f"expect.checks values must be one of {', '.join(CHECK_EXPECTATIONS)}: {bad}")
        return checks

    @field_validator("truth")
    @classmethod
    def _typed_truth(cls, truth: dict[str, Json]) -> dict[str, Json]:
        """COOKBOOKS 8.1: `{key: number, tolerance: {key: number}, ci_covers_truth: bool}`; every number finite."""
        def number(v: Any) -> bool:
            return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

        keys = [k for k in truth if k not in _NOT_A_TRUTH_KEY]
        for k in keys:
            if not number(truth[k]):
                raise ValueError(f"truth.{k} must be a finite number, not {truth[k]!r}")
        tolerance = truth.get("tolerance", {})
        if keys and not isinstance(tolerance, dict):
            raise ValueError("truth.tolerance must be a map {key: number}")
        for k in keys:
            if not number(tolerance.get(k)):
                raise ValueError(f"truth.tolerance needs a finite number for {k}")
        if "tolerance" in truth and not keys and truth["tolerance"] not in ({}, None):
            raise ValueError("truth.tolerance without a truth key")
        if keys and (extra := sorted(set(tolerance) - set(keys))):
            raise ValueError(f"truth.tolerance names {', '.join(map(str, extra))}, which is no truth key")
        if any(tolerance[k] < 0 for k in keys):
            raise ValueError("truth.tolerance must be >= 0")
        if not isinstance(truth.get("ci_covers_truth", False), bool):
            raise ValueError("truth.ci_covers_truth must be true or false")
        if truth.get("ci_covers_truth") and len(keys) != 1:
            raise ValueError("truth.ci_covers_truth needs exactly one truth key")
        return truth


class Golden(Frozen):
    golden: str
    cookbook: str
    version_min: str | None = None
    mode: Literal["hermetic", "live"] = "hermetic"
    params: dict[str, Json] = {}
    inputs: dict[str, GoldenInput] = {}
    owner_answers: dict[str, Json] = {}
    expect: Expect = Expect()
    budget_max: dict[str, float] = {}


# --- results --------------------------------------------------------------------------------------------------------------------


@dataclass
class GoldenReport:
    golden: str
    digest: str | None = None
    assertions: list[dict[str, str]] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.assertions.append({"name": name, "status": status, "detail": detail})

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.add(name, "pass" if ok else "fail", "" if ok else detail)

    @property
    def status(self) -> str:
        return "fail" if any(a["status"] == "fail" for a in self.assertions) else "pass"

    def as_json(self) -> dict[str, Any]:
        return {"golden": self.golden, "digest": self.digest, "status": self.status, "assertions": self.assertions}


@dataclass(frozen=True)
class LiveResult:
    """What a T1 run left behind: its terminal status, the failure code if it failed, the `MethodChoice` records of its plan, the
    executor's collected `result.json` and `report.md`, the deliverable names and the spend."""

    status: str
    failure_code: str | None = None
    choices: tuple[Mapping[str, Any], ...] = ()
    result: Mapping[str, Any] | None = None
    report: str | None = None
    deliverables: tuple[str, ...] = ()
    usd: float | None = None
    wall_s: float | None = None
    owner_question_check: str | None = None      # the check that raised the owner question the run ended in, if it did


class LiveRunner(Protocol):
    async def run(self, golden: Golden, inputs: Mapping[str, bytes]) -> LiveResult: ...


def default_live_runner() -> LiveRunner:
    raise CookbookTestError(
        "live_runner_unavailable",
        "no live runner is wired: it needs M4-7's intake and params flow to start a T1 run through the gateway's command path")


# --- loading --------------------------------------------------------------------------------------------------------------------


def load_design(checkout: Path) -> ModuleType:
    """`dsa_kernel/design.py` loaded by path from `checkout`; `CookbookTestError` when it is absent (a non-editable install)."""
    path = checkout / DESIGN_PATH
    if not path.is_file():
        raise CookbookTestError(
            "design_module_missing", f"{DESIGN_PATH} is not under {checkout.as_posix()}: run from an editable checkout")
    spec = importlib.util.spec_from_file_location("_dsa_kernel_design", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _golden_path(root: Path, cookbook: LoadedCookbook, relative: str) -> Path:
    directory = (root / cookbook.path).parent.resolve()
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory):
        raise CookbookTestError("golden_invalid", f"{relative}: a golden lives below its cookbook's directory")
    return path


def _version(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in text.split("."))
    except ValueError:
        raise CookbookTestError("golden_invalid", f"version_min {text!r} is not a semantic version") from None


def _load_golden(root: Path, cookbook: LoadedCookbook, relative: str) -> Golden:
    path = _golden_path(root, cookbook, relative)
    name = relative
    try:
        text = normalise_text(path.read_bytes(), path=name, require_nfc=False)
        data, marks = parse_yaml(text, path=name, first_line=1)
    except OSError as error:
        raise CookbookTestError("golden_invalid", f"{name}: cannot be read: {error.strerror or error}") from None
    except ContentError as error:
        raise CookbookTestError("golden_invalid", _lines(error.issues)) from None
    expect = data.get("expect") if isinstance(data, dict) else None
    compile_block = expect.get("compile") if isinstance(expect, dict) else None
    if isinstance(compile_block, dict) and "digest_stable" in compile_block:
        raise CookbookTestError(
            "golden_invalid", f"{name}: expect.compile.digest_stable was removed (M4b-D29): every golden asserts three compiles "
                              "give one digest")
    try:
        golden = Golden.model_validate(data)
    except ValidationError as error:
        raise CookbookTestError("golden_invalid", _lines(pydantic_issues(error, path=name, marks=marks))) from None
    if golden.cookbook != cookbook.spec.id:
        raise CookbookTestError("golden_invalid", f"{name}: names cookbook {golden.cookbook}, not {cookbook.spec.id}")
    if golden.version_min is not None and _version(golden.version_min) > _version(cookbook.spec.version):
        raise CookbookTestError("golden_invalid", f"{name}: needs cookbook {golden.version_min}, this is {cookbook.spec.version}")
    return golden


def load_goldens(root: Path, catalogue: Catalogue, cookbook_id: str) -> tuple[LoadedCookbook, list[Golden]]:
    cookbook = catalogue.cookbooks.get(cookbook_id)
    if cookbook is None:
        raise CookbookTestError("cookbook_unknown", f"{cookbook_id} is not in the catalogue under {root.as_posix()}")
    if not cookbook.spec.goldens:
        raise CookbookTestError("no_goldens", f"{cookbook_id} lists no goldens: a cookbook ships a known-truth and a trap golden")
    goldens = [_load_golden(root, cookbook, relative) for relative in cookbook.spec.goldens]
    names = [g.golden for g in goldens]
    if dup := sorted({n for n in names if names.count(n) > 1}):
        raise CookbookTestError("golden_invalid", f"golden name {', '.join(dup)} is used twice: a golden's name is unique")
    return cookbook, goldens


def _input_bytes(golden: Golden, checkout: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for name, spec in golden.inputs.items():
        if spec.csv is not None:
            out[name] = spec.csv.encode("utf-8")
            continue
        path = (checkout / spec.path).resolve()
        if Path(spec.path).is_absolute() or not path.is_relative_to(checkout.resolve()):
            raise CookbookTestError("golden_invalid", f"{golden.golden}: input {name} must be a path below the checkout")
        if path.suffix.lower() != ".csv":
            raise CookbookTestError("golden_invalid", f"{golden.golden}: input {name} must be a CSV, not {path.suffix}")
        try:
            out[name] = path.read_bytes()
        except OSError as error:
            raise CookbookTestError("golden_invalid", f"{golden.golden}: input {name}: {error.strerror or error}") from None
    return out


# --- compiling ------------------------------------------------------------------------------------------------------------------


def _context() -> PolicyContext:
    """The shipped policy plus the real tier caps (`dsa plan compile`'s context); the one provider is local."""
    from ds_agents.budget.kinds import load_ledger_kinds  # imported here: ds_agents.budget imports the Postgres driver

    fields = load_policy_defaults()
    wall_caps = fields.pop("wall_caps")
    fields.update(gate_policy=GatePolicy(auto_approve_max_usd=0), caps=load_tier_caps(load_ledger_kinds(), wall_caps),
                  provider_locality={"lm": "local"})
    return PolicyContext(**fields)


def _snapshot(context: PolicyContext) -> EnginesSnapshot:
    """A fixed offline snapshot of every role the policy names: compile needs one to pin, never to call."""
    sr = context.step_roles
    roles = {r for group in [*sr.agents.values(), *sr.tools.values(), *sr.kinds.values(), sr.critic_spec, sr.critic_grounding]
             for r in group}
    engine = EngineSpec(provider="lm", model="cookbook-test")
    return EnginesSnapshot(profile="cookbook-test", resolved_at="t0", roles={
        r: ResolvedBinding(role=r, tier="strong", primary=engine, fallbacks=[], on_exhausted="raise", retry_on_truncation=True)
        for r in sorted(roles)})


def _request(cookbook: LoadedCookbook, golden: Golden, data: Mapping[str, bytes], snapshot: EnginesSnapshot) -> CompileRequest:
    kinds = {r.name: r.kind for r in cookbook.spec.requires}
    unknown = sorted(set(data) - set(kinds))
    if unknown:
        raise CookbookTestError("golden_invalid", f"{golden.golden}: inputs {', '.join(unknown)} are not in requires")
    inputs = tuple(RunInput(name=n, kind=kinds[n], sha256=sha256_hex(b), alias=f"art://{PROJECT}/{RUN_ID}/_run/{n}")
                   for n, b in sorted(data.items()))
    answers = {cookbook.spec.id: dict(golden.owner_answers)} if golden.owner_answers else {}
    return CompileRequest(
        run_id=RUN_ID, project=PROJECT, goal=f"cookbook test {golden.golden}", data_policy="local_only",
        selection=PlannerSelection(tier="T1", cookbooks=(CookbookSelection(id=cookbook.spec.id, params=golden.params),),
                                   rationale=f"cookbook-test:{cookbook.spec.id}"),
        answers=answers, inputs=inputs, images={"ds-py": IMAGE}, engines=snapshot,
        allow_draft=True)                                       # a draft is what this proves


# --- the pure half --------------------------------------------------------------------------------------------------------------


def _compare(record: Mapping[str, Any], expected: Mapping[str, Json]) -> list[str]:
    """The mismatches of one choice record (a `MethodChoice` dump) against a golden's `method_choices` entry."""
    bad: list[str] = []
    for key, want in expected.items():
        if key in _FIELDS:
            got = record[key]
            if key in ("options", "missing_inputs"):
                got, want = sorted(got), sorted(want)
        elif key.startswith("out."):
            got = record["selected"].get(key[4:])
        else:
            bad.append(f"unknown expectation key {key!r}")
            continue
        if got != want:
            bad.append(f"{key} = {got!r}, expected {want!r} (rule {record['rule_id']})")
    return bad


class ReferenceMissing(LookupError):
    """The pure half's twin of `engine.runtime.MissingRef`: a reference has no value (pinned to the runtime's by a test)."""


class ProfileFieldNotComputed(ReferenceMissing):
    """A reference to a profile field the kernel writes but the pure half cannot compute (named, never `reference_missing`)."""


_NOT_COMPUTED = ("columns", "sha256", "media_type", "input", "profiler", "image_digest")
PROFILE_MAX_COLUMNS = 2000       # copied from images/ds-py/dsa_kernel/profile.py (the kernel is not importable here)


def _descend(node: Any, path: list[str], text: str) -> Any:
    """Mirror of `engine.runtime._descend` (runtime imports the whole engine, so it is not imported here)."""
    for part in path:
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise ReferenceMissing(f"{text}: no value at {part!r}")
    return node


def _resolve(value: Any, profile: Mapping[str, Any], step: Step, where: str) -> Any:
    """Resolve `$steps.<profile step>.<output>.<path>` as `runtime._resolve_one` does: a missing key, or a step below a null
    node, raises `ReferenceMissing`, never None."""
    if isinstance(value, dict):
        return {k: _resolve(v, profile, step, where) for k, v in value.items()}
    if isinstance(value, list | tuple):        # the plan IR stores sequences as tuples; the runtime walks both
        return [_resolve(v, profile, step, where) for v in value]
    if isinstance(value, str) and value.startswith("$"):
        rest = value[len("$steps."):] if value.startswith("$steps.") else ""
        if not rest.startswith(step.id + "."):
            raise CookbookTestError("reference_unresolved", f"{where}: {value} is not a reference to the profile step")
        output, *path = rest[len(step.id) + 1:].split(".")
        if output not in {o.name for o in step.outputs}:
            raise ReferenceMissing(f"{value}: the step has no output {output!r}")
        if path and path[0] in _NOT_COMPUTED:
            raise ProfileFieldNotComputed(f"{value}: the pure half does not compute the profile's {path[0]!r}")
        return _descend(profile, path, value)
    return value


def _check_tool_args(plan: PlanRevision, cookbook_id: str, report: GoldenReport) -> None:
    """M4b Revision 16: each tool step's args, validated through the registered tool's `args_model` as `registry.check_call`
    does (its `bad_args` message, first error). `$inputs.<n>` resolves to the run input's alias, as the runtime's `resolve_refs`
    does; a `$steps` reference has no value in the pure half, so an error on a reference-valued field is not this check's."""
    from ds_agents.services import profiler  # imported here: the registry's tools load only when a cookbook has tool steps
    from ds_agents.tools import registry

    if registry.implementation(profiler.TOOL) is None:
        profiler.register()

    def alias(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: alias(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [alias(v) for v in value]
        if isinstance(value, str) and value.startswith("$inputs."):
            return f"art://{PROJECT}/{RUN_ID}/_run/{value[len('$inputs.'):]}"
        return value

    for s in plan.steps:
        if s.kind != "tool" or not s.id.startswith(cookbook_id + "."):
            continue
        impl = registry.implementation(s.tool)
        if impl is None:
            report.add(f"tool_unknown:{s.id}", "fail", f"tool {s.tool} is not registered")
            continue
        try:
            impl.args_model.model_validate(alias(dict(s.args)))
        except ValidationError as error:
            errors = [e for e in error.errors() if not (isinstance(e.get("input"), str) and e["input"].startswith("$"))]
            if errors:
                where = ".".join(str(p) for p in errors[0]["loc"]) or "args"
                report.add(f"tool_args_invalid:{s.id}", "fail", f"tool {s.tool}: {where}: {errors[0]['msg']}"[:300])
                continue
        report.add(f"tool_args.{s.id}", "pass")


def _profile_step(plan: PlanRevision, cookbook_id: str) -> Step | None:
    found = [s for s in plan.steps if s.tool == "profiler.profile" and s.id.startswith(cookbook_id + ".")]
    return found[0] if found else None


def _profile_of(plan: PlanRevision, cookbook_id: str, data: Mapping[str, bytes],
                design: ModuleType) -> tuple[Step, dict]:
    step = _profile_step(plan, cookbook_id)
    if step is None:
        raise CookbookTestError("no_profiler_step", f"{cookbook_id} compiles to no profiler.profile step")
    source = step.args.get("dataset")
    name = source[len("$inputs."):] if isinstance(source, str) and source.startswith("$inputs.") else None
    if name not in data:
        raise CookbookTestError("golden_invalid", f"the profile step's dataset {source!r} is not one of the golden's inputs")
    import pandas as pd

    args = {k: v for k, v in step.args.items() if k not in ("dataset", "outcome_blind")}
    design.check_layout(args)                 # as the kernel: a bad layout fails before the file is read
    try:
        frame = pd.read_csv(io.BytesIO(data[name]))
    except Exception as exc:                  # as the kernel's profile._read: name the type, never the content
        raise ValueError(f"profile_unreadable: {type(exc).__name__}") from None
    if frame.shape[1] > PROFILE_MAX_COLUMNS:
        raise ValueError(f"profile_too_wide: {frame.shape[1]} columns")
    frame.columns = [str(c) for c in frame.columns]
    outcome, arms = design.outcome_and_arms(frame, args)
    return step, {"outcome": outcome, "arms": arms, "n_rows": int(len(frame)), "schema_v": 1, "outcome_blind": True}


def _choices(plan: PlanRevision, cookbook_id: str, step: Step, profile: dict, catalogue: Catalogue) -> dict[str, dict[str, Any]]:
    """The table choice of every `tables.evaluate` step of the cookbook, by its short step id."""
    out: dict[str, dict[str, Any]] = {}
    for s in plan.steps:
        if s.tool != "tables.evaluate" or not s.id.startswith(cookbook_id + "."):
            continue
        table = catalogue.tables.get(s.args["table"])
        if table is None:
            raise CookbookTestError("table_unknown", f"{s.id}: no table {s.args['table']}")
        inputs = _resolve(drop_null_literals(s.args.get("inputs", {})), profile, step, s.id)
        out[s.id[len(cookbook_id) + 1:]] = evaluate_table(table, inputs)
    return out


def _check_compile(plan: PlanRevision, cookbook_id: str, expect: CompileExpect, report: GoldenReport) -> None:
    prefix = cookbook_id + "."
    mine = [s for s in plan.steps if s.id.startswith(prefix)]
    if expect.steps is not None:
        ids = [s.id[len(prefix):] for s in mine]
        deps = {s.id[len(prefix):]: [d[len(prefix):] for d in s.depends_on if d.startswith(prefix)] for s in mine}
        in_order = all(d in expect.steps[:i] for i, sid in enumerate(expect.steps) for d in deps.get(sid, []))
        report.check("compile.steps", set(ids) == set(expect.steps) and in_order,
                     f"the plan has steps {ids}; expected {list(expect.steps)} in dependency order")
    if expect.preregistration is not None:
        have = plan.preregistration.model_dump(mode="json") if plan.preregistration is not None else {}
        wrong = {k: (have.get(k), v) for k, v in expect.preregistration.items() if have.get(k) != v}
        report.check("compile.preregistration", not wrong, f"differs (plan, expected): {wrong}")
    if expect.gates is not None:
        kinds = {s.gate.kind for s in mine if s.gate is not None} | {"plan"}    # the plan gate is the platform's, not a step's
        report.check("compile.gates", set(expect.gates) == kinds, f"gates {sorted(kinds)}; expected {list(expect.gates)}")


def _must_not_pure(golden: Golden, choices: Mapping[str, Mapping[str, Any]], report: GoldenReport) -> None:
    tests = {rec["selected"].get("test") for rec in choices.values()}
    for item in golden.expect.must_not:
        ((key, value),) = item.items() if len(item) == 1 else ((None, None),)
        if key == "method_used":
            report.check(f"must_not.method_used={value}", value not in tests, f"the plan's table choice is {sorted(tests)}")
        elif key == "claim_matches":
            report.add(f"must_not.claim_matches={value}", "skipped", "reads report.md: live only")
        else:
            report.check(f"must_not.{key}", False, f"unknown must_not entry {item}")


def _pure(cookbook: LoadedCookbook, golden: Golden, catalogue: Catalogue, design: ModuleType, checkout: Path,
          context: PolicyContext, snapshot: EnginesSnapshot) -> GoldenReport:
    report = GoldenReport(golden.golden)
    data = _input_bytes(golden, checkout)
    request = _request(cookbook, golden, data, snapshot)
    results = [compile_plan(request, catalogue, context) for _ in range(COMPILES)]
    first = results[0]
    if isinstance(first, NeedsAnswers):
        report.check("compile", False, "needs answers: " + ", ".join(f"{q.cookbook}.{q.param}" for q in first.questions))
        return report
    if isinstance(first, Invalid):
        report.check("compile", False, "invalid: " + "; ".join(f"{v.code} {v.message}" for v in first.violations))
        return report
    assert isinstance(first, Compiled)
    digests = [r.digest if isinstance(r, Compiled) else None for r in results]
    report.digest = first.digest
    report.check("compile.digest_stable", len(set(digests)) == 1, f"{COMPILES} compiles gave {len(set(digests))} digests")
    plan, cookbook_id = first.plan, cookbook.spec.id
    _check_compile(plan, cookbook_id, golden.expect.compile, report)
    for s in plan.steps:  # M4b Revision 13: with sandbox_cpu_s 0 the profiler tool ends `budget`
        if s.tool == "profiler.profile" and s.id.startswith(cookbook_id + "."):
            report.check("profile.sandbox_cpu_s", s.budget.sandbox_cpu_s > 0,
                         f"{s.id} authors sandbox_cpu_s {s.budget.sandbox_cpu_s}: the tool ends `budget`")
    _check_tool_args(plan, cookbook_id, report)
    step, profile = None, None
    if _profile_step(plan, cookbook_id) is None:
        needs_profile = golden.expect.method_choices or golden.expect.failure is not None or any(
            s.tool == "tables.evaluate" and "$steps." in json.dumps(s.args.get("inputs", {})) for s in plan.steps)
        if needs_profile:
            raise CookbookTestError("no_profiler_step", f"{cookbook_id} compiles to no profiler.profile step the golden needs")
        for name, status in golden.expect.checks.items():
            report.add(f"check.{name}", UNPROVABLE, f"expected {status}")
        return report
    try:
        step, profile = _profile_of(plan, cookbook_id, data, design)
    except ValueError as error:
        code = str(error).split(":", 1)[0]
        if golden.expect.failure is None:
            report.check("profile", False, f"the profile step refuses: {error}")
        else:
            report.check("failure", code == golden.expect.failure, f"it refuses with {code}, expected {golden.expect.failure}")
    else:
        if golden.expect.failure is not None:
            report.check("failure", False, f"expected {golden.expect.failure}, the profile step succeeds")
    if step is not None:
        try:
            choices = _choices(plan, cookbook_id, step, profile, catalogue)
        except ReferenceMissing as error:
            ref = str(error).split(":", 1)[0] if str(error).startswith("$") else str(error)
            kind = "profile_field_not_computed" if isinstance(error, ProfileFieldNotComputed) else "reference_missing"
            report.check(f"{kind}:{ref}", False, str(error))
            choices = None
    if step is not None and choices is not None:
        for key, expected in golden.expect.method_choices.items():
            if key not in choices:
                report.check(f"method_choice.{key}", False, f"the plan has no tables.evaluate step {key}")
                continue
            bad = _compare({**choices[key]}, expected)
            report.check(f"method_choice.{key}", not bad, "; ".join(bad))
        _must_not_pure(golden, choices, report)
    for name, status in golden.expect.checks.items():
        report.add(f"check.{name}", UNPROVABLE, f"expected {status}")
    return report


def run_pure(root: Path, cookbook_id: str, *, checkout: Path) -> list[GoldenReport]:
    try:
        import pandas  # noqa: F401  (imported here: pandas is the optional `checks` extra, and M1's loader imports this module always)
    except ImportError:
        raise CookbookTestError("checks_extra_missing", "the pure half needs pandas: install the `checks` extra") from None
    catalogue = load_catalogue(root)
    cookbook, goldens = load_goldens(root, catalogue, cookbook_id)
    design = load_design(checkout)
    context = _context()
    snapshot = _snapshot(context)
    return [_pure(cookbook, g, catalogue, design, checkout, context, snapshot) for g in goldens]


# --- the live half --------------------------------------------------------------------------------------------------------------


def _truth(golden: Golden, result: Mapping[str, Any] | None, report: GoldenReport) -> None:
    truth = golden.expect.truth
    tolerance = truth.get("tolerance", {})
    keys = [k for k in truth if k not in _NOT_A_TRUTH_KEY]
    for key in keys:
        got = None if result is None else result.get(key)
        tol = tolerance[key]                        # typed at load: a number for every truth key
        ok = isinstance(got, (int, float)) and not isinstance(got, bool) and abs(got - truth[key]) <= tol
        report.check(f"truth.{key}", ok, f"result.json has {got!r}, truth {truth[key]} within {tol}")
    if truth.get("ci_covers_truth"):
        ci = None if result is None else result.get("ci")
        ok = (len(keys) == 1 and isinstance(ci, list) and len(ci) == 2 and all(isinstance(v, (int, float)) for v in ci)
              and ci[0] <= truth[keys[0]] <= ci[1])
        report.check("truth.ci_covers_truth", ok, f"result.json ci {ci!r} must be a [low, high] pair around the one truth value")


def _live_must_not(golden: Golden, live: LiveResult, report: GoldenReport) -> None:
    result = live.result or {}
    for item in golden.expect.must_not:
        ((key, value),) = item.items() if len(item) == 1 else ((None, None),)
        if key == "method_used":
            report.check(f"must_not.method_used={value}", result.get("method_used") != value, f"method_used is {value}")
        elif key == "claim_matches":
            hit = live.report is not None and re.search(str(value), live.report) is not None
            report.check(f"must_not.claim_matches={value}", not hit, "report.md matches")
        else:
            report.check(f"must_not.{key}", False, f"unknown must_not entry {item}")


def _live_check(cookbook_id: str, golden: Golden, live: LiveResult) -> GoldenReport:
    report = GoldenReport(golden.golden)
    expect = golden.expect
    if expect.failure is not None:
        report.check("failure", live.status == "failed" and live.failure_code == expect.failure,
                     f"the run ended {live.status}/{live.failure_code}, expected failed/{expect.failure}")
        ran = live.result is not None and live.result.get("method_used") not in (None, "none")
        report.check("failure.no_test_run", not ran, "result.json names a method_used")
    elif "ask_owner" not in expect.checks.values():
        report.check("run.completed", live.status == "completed", f"the run ended {live.status} ({live.failure_code})")
    for key, expected in expect.method_choices.items():
        mine = [c for c in live.choices if str(c.get("choice_id", "")).startswith(f"{cookbook_id}.{key}:")]
        if len(mine) != 1:
            report.check(f"method_choice.{key}", False, f"{len(mine)} MethodChoice records for step {key}, expected one")
            continue
        try:
            record = MethodChoice.model_validate(dict(mine[0])).model_dump(mode="json")
        except ValidationError as error:
            report.check(f"method_choice.{key}", False, f"malformed MethodChoice: {error.error_count()} problems")
            continue
        bad = _compare(record, expected)
        report.check(f"method_choice.{key}", not bad, "; ".join(bad))
    if expect.failure is None and "ask_owner" not in expect.checks.values():
        _truth(golden, live.result, report)
    _live_must_not(golden, live, report)
    missing = sorted(set(expect.deliverables) - set(live.deliverables))
    if expect.deliverables:
        report.check("deliverables", not missing, f"missing {missing}")
    for name, limit in golden.budget_max.items():
        got = {"usd": live.usd, "wall_s": live.wall_s}.get(name)
        report.check(f"budget_max.{name}", got is not None and got <= limit, f"the run spent {got}, the cap is {limit}")
    for name, status in expect.checks.items():
        if status == "ask_owner":    # provable live: the run must have ended in an owner question raised by this check
            report.check(f"check.{name}", live.owner_question_check == name,
                         f"the run ended {live.status}, its owner question came from {live.owner_question_check!r}")
        else:
            report.add(f"check.{name}", UNPROVABLE, f"expected {status}")
    return report


async def run_live(root: Path, cookbook_id: str, runner: LiveRunner, *, checkout: Path) -> list[GoldenReport]:
    """Each golden as one T1 run through `runner`; the pure half (digest, compile, table choice) runs first and its assertions
    lead each golden's report, so a cookbook whose digest drifts cannot pass `--live`."""
    pure = {r.golden: r for r in run_pure(root, cookbook_id, checkout=checkout)}
    catalogue = load_catalogue(root)
    _, goldens = load_goldens(root, catalogue, cookbook_id)
    reports = []
    for golden in goldens:
        live = await runner.run(golden, _input_bytes(golden, checkout))
        report = _live_check(cookbook_id, golden, live)
        report.digest = pure[golden.golden].digest
        report.assertions[:0] = pure[golden.golden].assertions
        reports.append(report)
    return reports


# --- the command ----------------------------------------------------------------------------------------------------------------


def _emit(document: dict) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _cookbook_test(args: argparse.Namespace) -> int:
    root = Path(args.root) if args.root else paths().cookbooks.parent
    checkout = Path(args.checkout) if args.checkout else Path(ds_agents.__file__).resolve().parents[2]
    try:
        if args.live:
            reports = asyncio.run(run_live(root, args.id, default_live_runner(), checkout=checkout))
        else:
            reports = run_pure(root, args.id, checkout=checkout)
    except ContentError as error:
        raise CookbookTestError("content_invalid", _lines(error.issues)) from None
    failed = [r for r in reports if r.status == "fail"]
    for r in failed:
        for a in r.assertions:
            if a["status"] == "fail":
                sys.stderr.write(f"{r.golden}: {a['name']}: {a['detail']}\n")
    _emit({"cookbook": args.id, "live": bool(args.live), "status": "fail" if failed else "pass",
           "goldens": [r.as_json() for r in reports]})
    return 1 if failed else 0


def _handler(args: argparse.Namespace) -> int:
    try:
        return _cookbook_test(args)
    except CookbookTestError as error:
        sys.stderr.write(f"{error.code}: {error.message}\n")
        return 2


def register(subparsers: argparse._SubParsersAction) -> None:
    cookbook = subparsers.add_parser("cookbook", help="cookbook commands")
    commands = cookbook.add_subparsers(dest="cookbook_cmd", required=True)
    test = commands.add_parser("test", help="run a cookbook's goldens and traps")
    test.add_argument("id", metavar="ID", help="the cookbook id, for example stats.hypothesis_test")
    test.add_argument("--live", action="store_true", help="run each golden as a T1 run through the gateway's command path")
    test.add_argument("--root", metavar="DIR", help="the content root (default: the parent of the cookbooks directory)")
    test.add_argument("--checkout", metavar="DIR",
                      help="the checkout holding images/ds-py and the goldens' input paths (default: this package's)")
    test.set_defaults(func=_handler)
