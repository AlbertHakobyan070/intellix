"""``dsa cookbook test <id> [--live] [--root DIR] [--checkout DIR] [--cas DIR]`` (docs/contracts/M4b.md section 11, M4-7c, M4-7l;
M4b-D29).

Contract:
- ``register(subparsers)`` is found by M1's ``cli_*`` loader. The handler returns the exit code: 0 every assertion
  passed (or is reported ``unprovable_until:M5-2``); 1 an assertion failed; 2 a refusal (a named
  ``CookbookTestError``: unknown cookbook, no or invalid goldens, a missing ``design.py``, an unresolvable
  ``$profile`` path): ``code: message`` on stderr. stdout is one JSON document (sorted
  keys): ``{cookbook, live, status, goldens: [{golden, status, assertions: [...]}]}``.
- Goldens are the cookbook's ``goldens`` front-matter paths, relative to its directory, in the shape of COOKBOOKS
  section 8.1 (``golden``, ``cookbook``, ``version_min``, ``mode``, ``tier``, ``data_policy``, ``params``, ``inputs``,
  ``owner_answers``, ``expect``, ``budget_max``). An input is ``{path: <file below the checkout>}`` or ``{csv: <inline text>}``.
  ``expect.failure: <code>`` (this module's reading of section 11's "failed ``clustered_units``, no test run") names a
  refusal the profile step must raise, and no test then runs.
- The pure half (hermetic, no LLM, no Docker) compiles each golden three times through ``plan.compiler.compile_plan``
  (the API ``dsa plan compile`` uses) at the golden's ``tier`` (default the cookbook's ``tier_min``) under its
  ``data_policy`` (default ``local_only``; a tier below ``tier_min`` is ``golden_invalid``) and requires one digest;
  asserts ``expect.compile`` and ``must_not:
  [{method_used: ...}]`` on the plan; and computes the table choice in-process: compile stage 4 skips a
  ``tables.evaluate`` whose inputs hold a reference, so the profile's ``outcome`` and ``arms`` come from M4-7p's
  ``outcome_and_arms``, loaded by path from ``images/ds-py/dsa_kernel/design.py`` under the checkout
  (``Path(ds_agents.__file__).parents[2]``; a non-editable install ships only ``src/ds_agents`` and is refused), the
  select step's inputs are resolved from that and the params, and ``plan.tables.evaluate_table`` gives ``rule_id``,
  ``test`` and the rest. For the ``none`` layout (M5b section 7.1) the profile, once those in-process refusals pass, is the kernel
  profiler's own, computed in a child by ``bench.traps.child_profile`` (its PII scan finds nothing; a failed child is the
  refusal ``checks_kernel_unavailable``), so ``target``, ``time_index``, ``groups``, ``categoricals`` and ``text`` resolve.
- ``--live`` runs each golden, one at a time and in file order (a golden whose effective tier is above T1 is
  ``golden_invalid``), through a ``LiveRunner`` (a T1 run on a running check stack,
  started by the ``ingest`` command ``/inbox use`` sends, with actor ``cli``) and asserts the plan it got, its ``MethodChoice``
  records, ``truth`` within tolerance from ``result.json``, ``must_not`` and ``budget_max``. ``expect.checks`` are reported
  ``unprovable_until:M5-2`` in both halves (M4b Revision 21). ``DbLiveRunner`` is the one concrete runner: it never talks to
  Docker, never answers a question or decides a gate, and deletes only its own drop file. A golden whose pure half failed is
  not run (``live.skipped``). An output the stack left unreadable (``result.json``, a ``tables.evaluate`` record, the recorded
  plan) is the failed assertion ``live.readable`` (exit 1), never a refusal. Refusals (exit 2): ``cookbook_not_stable``,
  ``live_inputs_unsupported``, ``caption_too_long``, ``cas_unavailable``, ``db_unconfigured``, ``db_unavailable``,
  ``too_privileged``, ``not_a_test_stack`` (all before any write), then ``ingest_rejected``, ``ingest_not_applied`` (also any
  error while an ingest is pending), ``cas_mismatch``, ``catalogue_mismatch``, ``spend_exceeded``, ``cancel_unconfirmed``,
  ``drop_not_removed`` and ``live_error`` (any other error while a golden runs; no traceback leaves the command). A password or
  DSN never reaches stdout, stderr or a log."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, Protocol

from pydantic import ValidationError, field_validator, model_validator

import ds_agents
from ds_agents.config import paths
from ds_agents.engines.schema import EngineSpec, EnginesSnapshot, ResolvedBinding
from ds_agents.payloads import DROP_MEDIA_TYPES, Cancel, Ingest
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, Invalid, NeedsAnswers, compile_plan
from ds_agents.plan.content import ContentError, normalise_text, parse_yaml, pydantic_issues, sha256_hex
from ds_agents.plan.cookbooks import LoadedCookbook
from ds_agents.plan.ir import DataPolicy, Frozen, GatePolicy, Json, MethodChoice, PlanRevision, RunInput, Step, Tier
from ds_agents.plan.policy import PolicyContext, load_policy_defaults, load_tier_caps
from ds_agents.plan.selection import CookbookSelection, PlannerSelection
from ds_agents.plan.tables import evaluate_table
from ds_agents.tools.builtin import drop_null_literals

__all__ = [
    "CookbookTestError", "DbLiveRunner", "Golden", "GoldenReport", "LiveResult", "LiveRunner", "default_live_runner",
    "failure_code", "live_caption", "load_design", "register", "run_live", "run_pure",
]

DESIGN_PATH = "images/ds-py/dsa_kernel/design.py"
RUN_ID = "run_" + "0" * 26
PROJECT = "cookbook-test"
IMAGE = "sha256:" + "0" * 64
COMPILES = 3
UNPROVABLE = "unprovable_until:M5-2"
CHECK_EXPECTATIONS = ("pass", "fail", "warn", "ask_owner")
_FIELDS = ("rule_id", "tie", "options", "missing_inputs")
_NOT_A_TRUTH_KEY = ("tolerance", "ci_covers_truth")
SETTLE_S = 60.0                  # how long a command row may stay unsettled, twice (the pump settles a row in one transaction)
CANCEL_S = 30.0                  # how long a cancel may take to settle
TIMEOUT_S = 900.0                # a run's wall budget: three times every golden's `budget_max.wall_s`; no flag changes it
MAX_CAPTION = 1024
DROP_S = 5.0                     # how long removing the drop file is retried (Windows: the handler may still hold it)
MAX_JSON_DEPTH = 64              # a run's JSON output nested deeper is unreadable (it parses, then overflows the checks)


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
    tier: Tier | None = None                     # None: the cookbook's tier_min; below it is golden_invalid; --live is T1-only
    data_policy: DataPolicy = "local_only"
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
    run_id: str | None = None                    # the live run's id; None in the pure half

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.assertions.append({"name": name, "status": status, "detail": detail})

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.add(name, "pass" if ok else "fail", "" if ok else detail)

    @property
    def status(self) -> str:
        return "fail" if any(a["status"] == "fail" for a in self.assertions) else "pass"

    def as_json(self) -> dict[str, Any]:
        return {"golden": self.golden, "digest": self.digest, "run_id": self.run_id, "status": self.status,
                "assertions": self.assertions}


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
    owner_question_check: str | None = None      # stays None in M4: no check runs before M5-2 (M4b Revision 21)
    run_id: str | None = None
    plan_mismatch: str | None = None             # why the run's plan is not this golden's compile; None: it is
    unreadable: tuple[str, ...] = ()             # outputs the stack left unreadable (step, artifact name; never content)


class LiveRunner(Protocol):
    """`run` is a T1 run of one golden. A runner may also have `prepare(cookbook, goldens, catalogue)`, which `run_live` awaits
    once before any run (the refusals that need no write), and `aclose()`."""

    async def run(self, golden: Golden, inputs: Mapping[str, bytes]) -> LiveResult: ...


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
    floor = cookbook.spec.tier_min
    tier = golden.tier or floor
    if tier < floor:                                            # "T0" < "T1" < "T2" < "T3" as strings
        raise CookbookTestError("golden_invalid", f"{golden.golden}: tier {tier} is below the cookbook's tier_min {floor}")
    return CompileRequest(
        run_id=RUN_ID, project=PROJECT, goal=f"cookbook test {golden.golden}", data_policy=golden.data_policy,
        selection=PlannerSelection(tier=tier,                             # M5b Revision 17 F3: default the cookbook's own floor
                                   cookbooks=(CookbookSelection(id=cookbook.spec.id, params=golden.params),),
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
    layout = design.check_layout(args)        # as the kernel: a bad layout fails before the file is read
    try:
        frame = pd.read_csv(io.BytesIO(data[name]))
    except Exception as exc:                  # as the kernel's profile._read: name the type, never the content
        raise ValueError(f"profile_unreadable: {type(exc).__name__}") from None
    if frame.shape[1] > PROFILE_MAX_COLUMNS:
        raise ValueError(f"profile_too_wide: {frame.shape[1]} columns")
    frame.columns = [str(c) for c in frame.columns]
    outcome, arms = design.outcome_and_arms(frame, args)
    if layout != "none":
        return step, {"outcome": outcome, "arms": arms, "n_rows": int(len(frame)), "schema_v": 1, "outcome_blind": True}
    from ds_agents.bench.traps import ChildFailed, child_profile  # the none layout's six keys need the kernel's `_columns`

    checkout = Path(design.__file__).parents[len(Path(DESIGN_PATH).parts) - 1]   # load_design's checkout
    try:
        return step, child_profile(checkout, data[name], args)
    except ChildFailed as error:              # its fixed code (`checks_kernel_unavailable: ...`): stderr may quote data
        raise ValueError(str(error)) from None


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


def _too_deep(value: Any) -> bool:
    """Whether a parsed JSON value nests deeper than `MAX_JSON_DEPTH` (iterative: the value is a run's output)."""
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, (dict, list)):
            if depth > MAX_JSON_DEPTH:
                return True
            stack.extend((child, depth + 1) for child in (node.values() if isinstance(node, dict) else node))
    return False


def _truth(golden: Golden, result: Mapping[str, Any] | None, report: GoldenReport) -> None:
    truth = golden.expect.truth
    tolerance = truth.get("tolerance", {})
    keys = [k for k in truth if k not in _NOT_A_TRUTH_KEY]
    for key in keys:
        got = None if result is None else result.get(key)
        tol = tolerance[key]                        # typed at load: a number for every truth key
        try:
            ok = isinstance(got, (int, float)) and not isinstance(got, bool) and abs(got - truth[key]) <= tol
        except OverflowError:                       # an integer beyond float range is within no tolerance
            ok = False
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
    report.check("live.plan", live.plan_mismatch is None, f"the run's plan is not this golden's compile: {live.plan_mismatch}")
    report.check("live.readable", not live.unreadable, "unreadable: " + "; ".join(live.unreadable))
    asks_owner = "ask_owner" in expect.checks.values()
    if expect.failure is not None:
        report.check("failure", live.status == "failed" and live.failure_code == expect.failure,
                     f"the run ended {live.status}/{live.failure_code}, expected failed/{expect.failure}")
        ran = live.result is not None and live.result.get("method_used") not in (None, "none")
        report.check("failure.no_test_run", not ran, "result.json names a method_used")
    elif not asks_owner:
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
    if expect.failure is None and not asks_owner:
        _truth(golden, live.result, report)
    _live_must_not(golden, live, report)
    missing = sorted(set(expect.deliverables) - set(live.deliverables))
    if expect.deliverables:
        report.check("deliverables", not missing, f"missing {missing}")
    for name, limit in golden.budget_max.items():
        got = {"usd": live.usd, "wall_s": live.wall_s}.get(name)
        report.check(f"budget_max.{name}", got is not None and got <= limit, f"the run spent {got}, the cap is {limit}")
    for name, status in expect.checks.items():      # M4b Revision 21: no check runs before M5-2, `ask_owner` included
        report.add(f"check.{name}", UNPROVABLE, f"expected {status}")
    return report


def live_caption(golden: Golden, cookbook_id: str) -> str:
    """The request the intake classifier reads: a pure function of the golden (its params and owner answers, sorted keys)."""
    given = json.dumps({**golden.params, **golden.owner_answers}, sort_keys=True)
    return f"cookbook test {golden.golden}: use the cookbook {cookbook_id} with exactly these parameters: {given}"


def drop_path(tag: str, n: int, name: str) -> str:
    """The inbox path of golden `n`'s input `name`: `input_name` maps the file back to the cookbook's `requires` name."""
    return f"drop/{PROJECT}/{tag}/{n}/{name}.csv"


def ingest_payload(inbox_path: str, data: bytes, *, size_bytes: int, mtime_ns: int, caption: str) -> Ingest:
    """The drop `Ingest` `/inbox use` sends (`gateway/handlers.py`), with no `reply_to`: nothing reaches Telegram."""
    return Ingest(inbox_path=inbox_path, file_name=inbox_path.rsplit("/", 1)[1], size_bytes=size_bytes,
                  sha256=hashlib.sha256(data).hexdigest(), media_type=DROP_MEDIA_TYPES[".csv"], source="drop",
                  drop_mtime_ns=mtime_ns, caption=caption, reply_to=None)


_TOKEN = re.compile(r"[a-z][a-z0-9_]*")
_FAILED_STEP = re.compile(r"(?:replan_failed|abort|lock_failed|owner_abort):([^:\s]+)")


def failed_step(reason: str) -> str | None:
    """The step `S` a `run.failed` reason names: `replan_failed:S`, `abort:S:...`, `lock_failed:S:...` or `owner_abort:S`."""
    found = _FAILED_STEP.match(reason)
    return found.group(1) if found else None


def failure_code(reason: str, attempt_message: str | None) -> str | None:
    """The leading `[a-z][a-z0-9_]*` token of the failed step's latest failed attempt's `error.message`; without one, the
    reason's own leading token."""
    for text in (attempt_message if failed_step(reason) else None, reason):
        found = _TOKEN.match(text or "")
        if found:
            return found.group()
    return None


_RUN_STATE = "SELECT status, extract(epoch FROM now() - created_at)::float8 FROM core.runs WHERE id = %s"
_WALL = "SELECT extract(epoch FROM coalesce(finished_at, now()) - created_at)::float8 FROM core.runs WHERE id = %s"
_PLAN = ("SELECT digest, ir FROM core.plan_revisions WHERE run_id = %s AND status = 'approved' "    # the publisher's, copied
         "ORDER BY revision DESC LIMIT 1")
_ATTEMPTS = ("SELECT revision, step_id, attempt, outputs FROM core.step_attempts WHERE run_id = %s AND status = 'succeeded' "
             "ORDER BY revision, attempt")
_GATE_OPEN = "SELECT kind FROM core.gates WHERE run_id = %s AND status = 'open' ORDER BY created_at LIMIT 1"
_QUESTION_OPEN = "SELECT step_id FROM core.questions WHERE run_id = %s AND status = 'open' ORDER BY created_at LIMIT 1"
_FAILED_REASON = "SELECT data ->> 'reason' FROM core.events WHERE run_id = %s AND kind = 'run.failed' ORDER BY seq DESC LIMIT 1"
_FAILED_ATTEMPT = ("SELECT error ->> 'message' FROM core.step_attempts WHERE run_id = %s AND step_id = %s AND status = 'failed' "
                   "ORDER BY revision DESC, attempt DESC LIMIT 1")
_SPEND = "SELECT usd::float8 FROM core.run_spend WHERE run_id = %s"
_INSERT = "INSERT INTO core.commands (kind, payload, actor, dedupe_key) VALUES (%s, %s, 'cli', %s) RETURNING id"


class DbLiveRunner:
    """A `LiveRunner` on a running check stack: one `ingest` command per golden (actor `cli`, no `reply_to`), then one connection
    polled every `poll_s` on the database clock until the run ends, needs the owner or exceeds `timeout_s`. See M4b's section
    "The live runner". It reads the stack's database as `dsa_api` does and writes only `core.commands` rows and its own drop
    file; it never answers a question, decides a gate or talks to Docker. `prepare` must be awaited before `run`."""

    def __init__(self, *, conninfo: str, cas: Any, inbox: Path, timeout_s: float = TIMEOUT_S, poll_s: float = 2.0) -> None:
        self._conninfo, self._cas, self._inbox = conninfo, cas, Path(inbox)
        self._timeout_s, self._poll_s = timeout_s, poll_s
        self.tag: str | None = None
        self.run_ids: list[str] = []
        self._conn: Any = None
        self._cookbook: LoadedCookbook | None = None
        self._catalogue: Catalogue | None = None
        self._index: dict[str, int] = {}
        self._cancelled: set[str] = set()
        self._confirmed: set[str] = set()                 # of those, the runs whose cancel is confirmed
        self._pending: tuple[int, str] | None = None      # (command id, tag) of an ingest inserted but not yet settled
        self._drop: Path | None = None                    # the current golden's drop file
        self._unlink = lambda path: path.unlink(missing_ok=True)      # injectable: the tests choose when the file goes
        self._compile: tuple[PolicyContext, EnginesSnapshot] | None = None

    # --- before any write ---

    async def prepare(self, cookbook: LoadedCookbook, goldens: Sequence[Golden], catalogue: Catalogue) -> None:
        """Every refusal that needs no write, then the connection checks (`too_privileged`, `not_a_test_stack`), then the tag
        line."""
        import psycopg

        from ds_agents.agents.intake import input_name
        from ds_agents.db.pool import INVALID_CONNINFO, connect, describe

        spec = cookbook.spec
        if spec.status != "stable":
            raise CookbookTestError(
                "cookbook_not_stable", f"{spec.id} is {spec.status} under --root: intake lists only stable cookbooks")
        for golden in goldens:
            if len(golden.inputs) != 1:
                raise CookbookTestError(
                    "live_inputs_unsupported", f"{golden.golden} has {len(golden.inputs)} inputs: a live golden has exactly one")
            (name,) = golden.inputs
            if input_name(f"{name}.csv") != name:
                raise CookbookTestError(
                    "live_inputs_unsupported", f"{golden.golden}: input {name!r} is not the name intake derives from its file")
            if len(live_caption(golden, spec.id)) > MAX_CAPTION:
                raise CookbookTestError("caption_too_long", f"{golden.golden}: the request is over {MAX_CAPTION} characters")
        target = describe(self._conninfo)
        if target == INVALID_CONNINFO:
            raise CookbookTestError("db_unconfigured", "the database URL cannot be read safely: percent-encode its password")
        try:
            conn = await connect(self._conninfo, autocommit=True, application_name="dsa-cookbook-test")
        except psycopg.Error as error:
            raise CookbookTestError("db_unavailable", f"{type(error).__name__} connecting to {target}") from None
        try:
            policy = await self._check_stack(conn)
        except BaseException:
            await conn.close()
            raise
        self._conn, self._cookbook, self._catalogue = conn, cookbook, catalogue
        self._index = {g.golden: i for i, g in enumerate(goldens)}
        self.tag = secrets.token_hex(6)
        sys.stderr.write(f"live: tag {self.tag} project {PROJECT} data_policy {policy}\n")

    @staticmethod
    async def _check_stack(conn: Any) -> str:
        import psycopg

        try:
            cursor = await conn.execute("SELECT has_table_privilege(current_user, 'core.outbox', 'INSERT')")
            (privileged,) = await cursor.fetchone()
            if privileged:
                raise CookbookTestError(
                    "too_privileged", "this login can insert into core.outbox (dsa_orchestrator or dsa_admin): use dsa_api's "
                                      "grants")
            setting = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'projects.default'")).fetchone()
            if setting is None or setting[0] != PROJECT:
                found = None if setting is None else setting[0]
                raise CookbookTestError(
                    "not_a_test_stack", f"projects.default is {found!r}, not {PROJECT!r}: this is not a check stack")
            project = await (await conn.execute("SELECT data_policy FROM core.projects WHERE id = %s", (PROJECT,))).fetchone()
            if project is None:
                raise CookbookTestError("not_a_test_stack", f"the project {PROJECT} does not exist on this stack")
            return project[0]
        except psycopg.Error as error:
            raise CookbookTestError("db_unavailable", f"{type(error).__name__} while checking the stack") from None

    async def aclose(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # --- one golden ---

    async def run(self, golden: Golden, inputs: Mapping[str, bytes]) -> LiveResult:
        """One golden. A drop file still present afterwards is `drop_not_removed`, raised after the cancel logic."""
        self._drop = None
        try:
            live = await self._run(golden, inputs)
        except (asyncio.CancelledError, KeyboardInterrupt):
            if (left := self._left()) is not None:
                sys.stderr.write(f"drop_not_removed: {left}\n")
            raise
        except CookbookTestError as error:
            if (left := self._left()) is not None:
                if error.code == "cancel_unconfirmed":           # that refusal wins, but the file is still named
                    sys.stderr.write(f"drop_not_removed: {left}\n")
                    raise
                raise CookbookTestError("drop_not_removed", f"{left} (while refusing {error.code}: {error.message})") from error
            raise
        if (left := self._left()) is not None:
            raise CookbookTestError("drop_not_removed", left)
        return live

    def _left(self) -> str | None:
        return None if self._drop is None or not self._drop.exists() else self._drop.as_posix()

    async def _run(self, golden: Golden, inputs: Mapping[str, bytes]) -> LiveResult:
        import psycopg

        if self._conn is None or self.tag is None:
            raise RuntimeError("DbLiveRunner.prepare() was not awaited")
        ((name, data),) = inputs.items()
        run_id: str | None = None
        before = len(self.run_ids)
        self._pending = None
        try:
            run_id = await self._start(golden, name, data)
            status, failure, mismatch, live = await self._follow(golden, run_id, data)
            if live:
                await self._cancel(run_id, golden.golden)
            return await self._result(run_id, status, failure, mismatch)
        except (asyncio.CancelledError, KeyboardInterrupt):
            run_id = run_id or self._started(before)
            if run_id is not None:
                try:
                    await self._cancel(run_id, golden.golden)
                except CookbookTestError as error:
                    sys.stderr.write(f"{error.code}: {error.message}\n")
                except BaseException:                         # a second interrupt, inside this cancel
                    sys.stderr.write(f"cancel_unconfirmed: {run_id} the cancel was interrupted: stop it by hand\n")
                    raise
            elif self._pending is not None:
                command, tag = self._pending
                sys.stderr.write(f"cancel_unconfirmed: ingest command {command} (tag {tag}) was interrupted before it settled: "
                                 "if it made a run, stop it by hand\n")
            raise
        except CookbookTestError as error:
            run_id = run_id or self._started(before)
            if run_id is not None and error.code != "cancel_unconfirmed":
                await self._cancel(run_id, golden.golden)
            raise
        except Exception as error:
            run_id = run_id or self._started(before)
            if run_id is not None:
                try:
                    await self._cancel(run_id, golden.golden)
                except CookbookTestError as unconfirmed:      # a driver error's text never travels with a refusal
                    raise unconfirmed from (None if isinstance(error, psycopg.Error) else error)
            if self._pending is not None:
                command, tag = self._pending
                raise CookbookTestError(
                    "ingest_not_applied", f"command {command} (tag {tag}) never settled ({type(error).__name__} while waiting): "
                                          "if it made a run, stop it by hand"
                ) from (None if isinstance(error, psycopg.Error) else error)
            if isinstance(error, psycopg.Error):
                raise CookbookTestError("db_unavailable", f"{type(error).__name__} while running {golden.golden}") from None
            where = f"{golden.golden} (tag {self.tag}, run {run_id or 'none'})"
            raise CookbookTestError("live_error", f"{where}: {type(error).__name__}: {error}") from error

    def _started(self, before: int) -> str | None:
        """The run `_start` created but had not returned yet (its checks after the ingest settled), if any."""
        return self.run_ids[-1] if len(self.run_ids) > before else None

    async def _start(self, golden: Golden, name: str, data: bytes) -> str:
        """Drop the input, send the `ingest` command, and return the run it made (or refuse)."""
        assert self._cookbook is not None and self.tag is not None
        rel = drop_path(self.tag, self._index[golden.golden], name)
        path = self._inbox / rel
        self._drop = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "xb") as out:
            out.write(data)
        whole = os.lstat(path).st_mtime_ns // 1_000_000_000 * 1_000_000_000
        os.utime(path, ns=(whole, whole))
        seen = os.lstat(path)
        payload = ingest_payload(rel, data, size_bytes=seen.st_size, mtime_ns=seen.st_mtime_ns,
                                 caption=live_caption(golden, self._cookbook.spec.id))
        late = False
        try:
            command = await self._insert("ingest", payload, f"{PROJECT}:{self.tag}:{golden.golden}")
            self._pending = (command, self.tag)
            settled = await self._settle(command, SETTLE_S)
            if settled is None:             # the pump handles and settles a row in one transaction: drop the file, wait again
                late = True
                await self._remove(path)
                settled = await self._settle(command, SETTLE_S)
            self._pending = None
        finally:
            await self._remove(path)
        if settled is None:
            raise CookbookTestError("ingest_not_applied", f"command {command} is still pending after {2 * SETTLE_S:g} s: "
                                                         "the orchestrator did not apply it")
        status, result = settled
        run_id = result.get("run_id") if status == "done" else None
        if run_id is None:
            raise CookbookTestError("ingest_rejected", f"{result.get('code')}: {result.get('message')}")
        self.run_ids.append(run_id)
        if late:
            await self._cancel(run_id, golden.golden)
            raise CookbookTestError(
                "ingest_not_applied", f"command {command} settled after its drop file was removed: run {run_id} was cancelled")
        row = await (await self._conn.execute("SELECT project_id FROM core.runs WHERE id = %s", (run_id,))).fetchone()
        if row is None or row[0] != PROJECT:
            await self._cancel(run_id, golden.golden)
            found = None if row is None else row[0]
            raise CookbookTestError("not_a_test_stack", f"run {run_id} is in project {found!r}, not {PROJECT!r}")
        if not await self._cas.has(hashlib.sha256(data).hexdigest()):
            await self._cancel(run_id, golden.golden)
            raise CookbookTestError(
                "cas_mismatch", f"run {run_id}: the CAS does not hold the input's sha256: is --cas the stack's?")
        return run_id

    async def _remove(self, path: Path) -> None:
        """Remove the drop file, retrying an `OSError` for up to `DROP_S`. It never raises and never changes the flow: a file that
        is still there when the golden ends is `drop_not_removed` (see `run`)."""
        deadline = time.monotonic() + DROP_S
        while True:
            try:
                self._unlink(path)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    return
                await asyncio.sleep(min(self._poll_s, 0.25))

    async def _insert(self, kind: str, payload: Any, key: str) -> int:
        from psycopg.types.json import Jsonb

        cursor = await self._conn.execute(_INSERT, (kind, Jsonb(payload.model_dump(mode="json")), key))
        (command,) = await cursor.fetchone()
        return command

    async def _settle(self, command: int, seconds: float) -> tuple[str, dict[str, Any]] | None:
        """The command row once it is `done` or `rejected`; None when it is still unsettled after `seconds`."""
        deadline = time.monotonic() + seconds
        while True:
            cursor = await self._conn.execute("SELECT status, result FROM core.commands WHERE id = %s", (command,))
            row = await cursor.fetchone()
            if row[0] in ("done", "rejected"):
                return row[0], row[1] or {}
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            await asyncio.sleep(min(self._poll_s, left))

    async def _cancel(self, run_id: str, golden_name: str) -> None:
        """One `Cancel(mode="now")` per run, waited for. Confirmed when it settles `done`, or `rejected` with the run terminal;
        anything else is `cancel_unconfirmed`."""
        import psycopg

        from ds_agents.engine.lifecycle import TERMINAL

        if run_id in self._cancelled:
            if run_id not in self._confirmed:             # sent, then interrupted or failed before it was confirmed
                raise CookbookTestError("cancel_unconfirmed", f"{run_id} the cancel was sent but never confirmed: "
                                                              "stop it by hand")
            return
        self._cancelled.add(run_id)
        try:
            key = f"{PROJECT}:{self.tag}:{golden_name}:cancel"
            command = await self._insert("cancel", Cancel(run_ref=run_id, mode="now"), key)
            settled = await self._settle(command, CANCEL_S)
            if settled is not None and settled[0] == "done":
                self._confirmed.add(run_id)
                return
            row = await (await self._conn.execute("SELECT status FROM core.runs WHERE id = %s", (run_id,))).fetchone()
        except psycopg.Error as error:
            raise CookbookTestError("cancel_unconfirmed", f"{run_id} the cancel could not be sent ({type(error).__name__}): "
                                                          "stop it by hand") from None
        if settled is not None and row is not None and row[0] in TERMINAL:
            self._confirmed.add(run_id)
            return
        why = "it never settled" if settled is None else f"it was rejected: {settled[1].get('code')}"
        raise CookbookTestError("cancel_unconfirmed", f"{run_id} the cancel was not confirmed ({why}): stop it by hand")

    # --- following the run ---

    async def _follow(self, golden: Golden, run_id: str, data: bytes) -> tuple[str, str | None, str | None, bool]:
        """`(status, failure_code, plan_mismatch, needs_cancel)` once the run ends, needs the owner, times out or has the wrong
        plan."""
        from ds_agents.engine.lifecycle import TERMINAL

        checked, mismatch = False, None
        while True:
            status, elapsed = await (await self._conn.execute(_RUN_STATE, (run_id,))).fetchone()
            if not checked:
                ir = await self._approved_plan(run_id)
                try:
                    plan = None if ir is None else PlanRevision.model_validate(ir)
                except (ValidationError, RecursionError):         # `_result` names it in live.readable
                    if status in TERMINAL:                        # the run's own end stands; nothing is left to cancel
                        return status, await self._failure(run_id) if status == "failed" else None, "plan_unreadable", False
                    return "cancelled", None, "plan_unreadable", True
                if plan is not None and plan.revision > 1:
                    checked = True
                    mismatch = self._check_plan(golden, data, plan)
                    if mismatch is not None:
                        return "cancelled", None, mismatch, True
            if status in TERMINAL:
                return status, await self._failure(run_id) if status == "failed" else None, None if checked else "no_plan", False
            gate = await (await self._conn.execute(_GATE_OPEN, (run_id,))).fetchone()
            if gate is not None:
                return "awaiting_owner", f"gate_open:{gate[0]}", None if checked else "no_plan", True
            question = await (await self._conn.execute(_QUESTION_OPEN, (run_id,))).fetchone()
            if question is not None:
                return "awaiting_owner", f"owner_question:{question[0]}", None if checked else "no_plan", True
            if elapsed > self._timeout_s:
                return "timeout", None, None if checked else "no_plan", True
            await asyncio.sleep(self._poll_s)

    async def _approved_plan(self, run_id: str) -> dict[str, Any] | None:
        row = await (await self._conn.execute(_PLAN, (run_id,))).fetchone()
        return None if row is None else row[1]

    def _check_plan(self, golden: Golden, data: bytes, actual: PlanRevision) -> str | None:
        """The run's first approved revision above 1 against this golden's own compile (M4b Revision 21): the cookbook, the
        catalogue pins (a refusal) and the params. None when all three agree."""
        assert self._cookbook is not None and self._catalogue is not None
        cookbook_id = self._cookbook.spec.id
        origins = {s.origin.cookbook for s in actual.steps if s.origin is not None}
        if origins != {cookbook_id}:
            return "cookbook_mismatch:" + ",".join(sorted(origins))
        if self._compile is None:
            context = _context()
            self._compile = (context, _snapshot(context))
        context, snapshot = self._compile
        name = next(iter(golden.inputs))
        compiled = compile_plan(_request(self._cookbook, golden, {name: data}, snapshot), self._catalogue, context)
        if not isinstance(compiled, Compiled):
            return f"compile_{type(compiled).__name__.lower()}"
        wanted = compiled.plan
        differ = [what for what in ("cookbooks", "skills", "tables") if getattr(actual.pins, what) != getattr(wanted.pins, what)]
        if differ:
            raise CookbookTestError(
                "catalogue_mismatch", f"the stack's plan pins differ from --root's in {', '.join(differ)}: it runs other content")
        have, want = actual.params.get(cookbook_id, {}), wanted.params.get(cookbook_id, {})
        names = sorted(k for k in {*have, *want} if have.get(k) != want.get(k))
        return "params_mismatch:" + ",".join(names) if names else None

    async def _failure(self, run_id: str) -> str | None:
        row = await (await self._conn.execute(_FAILED_REASON, (run_id,))).fetchone()
        if row is None or row[0] is None:
            return None
        step, message = failed_step(row[0]), None
        if step is not None:
            attempt = await (await self._conn.execute(_FAILED_ATTEMPT, (run_id, step))).fetchone()
            message = None if attempt is None else attempt[0]
        return failure_code(row[0], message)

    # --- reading the result ---

    async def _blob(self, sha256: str) -> bytes | None:
        from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound

        try:
            return await self._cas.get_bytes(sha256)
        except (BlobNotFound, BlobCorrupt):
            return None

    async def _result(self, run_id: str, status: str, failure: str | None, mismatch: str | None) -> LiveResult:
        assert self._cookbook is not None
        prefix = self._cookbook.spec.id + "."
        ir = await self._approved_plan(run_id)
        unreadable: list[str] = []
        try:
            plan = None if ir is None else PlanRevision.model_validate(ir)
        except (ValidationError, RecursionError):             # it fails validation, or nests deeper than validation walks
            plan = None
            unreadable.append("the recorded plan (core.plan_revisions.ir) does not validate")
        chosen: dict[str, list[dict[str, Any]]] = {}
        for _revision, step_id, _attempt, outputs in await (await self._conn.execute(_ATTEMPTS, (run_id,))).fetchall():
            chosen[step_id] = outputs                                       # the latest succeeded attempt wins
        choices: dict[str, Any] = {} if plan is None else {c.choice_id: c.model_dump(mode="json") for c in plan.choices}
        results: list[dict[str, Any]] = []
        reports: list[dict[str, Any]] = []
        deliverables: set[str] = set()
        for step in () if plan is None else plan.steps:
            outputs = chosen.get(step.id, [])
            if step.tool == "tables.evaluate" and outputs:
                raw = await self._blob(outputs[0]["sha256"])
                record = None if raw is None else self._json(raw, step.id, outputs[0]["name"], unreadable)
                if record is not None and isinstance(record.get("choice_id"), str):
                    choices[record["choice_id"]] = record
            by_name = {o["name"]: o for o in outputs}
            for contract in step.outputs:
                out = by_name.get(contract.name)
                if out is None or contract.name.endswith("_published"):
                    continue
                if contract.deliverable:
                    deliverables.add(contract.name)
                if step.id.startswith(prefix):
                    (results if contract.kind == "result.json" else reports if contract.kind == "report.md" else []).append(
                        {**out, "step": step.id})
        result = report = None
        if len(results) == 1 and (raw := await self._blob(results[0]["sha256"])) is not None:
            result = self._json(raw, results[0]["step"], results[0]["name"], unreadable)
        if len(reports) == 1 and (raw := await self._blob(reports[0]["sha256"])) is not None:
            report = raw.decode("utf-8", errors="replace")
        spend = await (await self._conn.execute(_SPEND, (run_id,))).fetchone()
        (wall,) = await (await self._conn.execute(_WALL, (run_id,))).fetchone()
        return LiveResult(status, failure, tuple(choices[k] for k in sorted(choices)), result, report,
                          tuple(sorted(deliverables)), 0.0 if spend is None else spend[0], wall, None, run_id, mismatch,
                          tuple(unreadable))

    @staticmethod
    def _json(raw: bytes, step_id: str, name: str, unreadable: list[str]) -> dict[str, Any] | None:
        """The UTF-8 JSON object in `raw`; otherwise None, with the step and artifact name (never the content) in `unreadable`."""
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):                  # not UTF-8, not JSON, or nested deeper than the parser walks
            parsed = None
        if not isinstance(parsed, dict):
            unreadable.append(f"step {step_id} output {name}: not a UTF-8 JSON object")
            return None
        if _too_deep(parsed):
            unreadable.append(f"step {step_id} output {name}: nested deeper than {MAX_JSON_DEPTH}")
            return None
        return parsed


def default_live_runner(cas: str | None = None) -> LiveRunner:
    """`DbLiveRunner` over `conninfo_from_env("DSA_DB_URL")`, the CAS (`--cas`, else `paths().cas`: the container view) and
    `paths().inbox`. A CAS or database that cannot be named is a refusal, never a traceback."""
    from ds_agents.artifacts.cas import LocalCas, SyncedFolderError
    from ds_agents.config import PathUnavailable
    from ds_agents.db.pool import DbConfigError, conninfo_from_env

    try:
        root = Path(cas) if cas is not None else paths().cas
    except PathUnavailable as error:
        raise CookbookTestError("cas_unavailable", f"{error}; run it in the container view or pass --cas <dir>") from None
    if not root.is_dir():
        raise CookbookTestError("cas_unavailable", f"--cas {root.as_posix()}: not a directory")
    try:
        store = LocalCas(root)
    except SyncedFolderError as error:
        raise CookbookTestError("cas_unavailable", str(error)) from None
    try:
        conninfo = conninfo_from_env("DSA_DB_URL")
    except DbConfigError as error:
        raise CookbookTestError("db_unconfigured", str(error)) from None
    return DbLiveRunner(conninfo=conninfo, cas=store, inbox=paths().inbox)


def _with_run(error: CookbookTestError, runner: LiveRunner, created: Sequence[str]) -> CookbookTestError:
    """A refusal raised after the first write names the tag and every run created so far."""
    tag = getattr(runner, "tag", None)
    if tag is None:
        return error
    runs = [*dict.fromkeys([*getattr(runner, "run_ids", ()), *created])]
    return CookbookTestError(error.code, f"{error.message} (tag {tag}; runs: {', '.join(runs) or 'none'})")


async def run_live(root: Path, cookbook_id: str, runner: LiveRunner, *, checkout: Path) -> list[GoldenReport]:
    """Each golden as one T1 run through `runner`, one at a time in file order; the pure half (digest, compile, table choice) runs
    first and its assertions lead each golden's report, so a cookbook whose digest drifts cannot pass `--live`. A golden whose
    pure half failed is not run. A runner's `prepare` (when it has one) is awaited once before any run, its `aclose` after the
    last."""
    catalogue = load_catalogue(root)
    cookbook, goldens = load_goldens(root, catalogue, cookbook_id)
    for golden in goldens:
        effective = golden.tier or cookbook.spec.tier_min
        if effective != "T1":
            raise CookbookTestError("golden_invalid", f"{golden.golden}: --live runs T1 goldens only, not {effective}")
    pure = {r.golden: r for r in run_pure(root, cookbook_id, checkout=checkout)}
    reports: list[GoldenReport] = []
    created: list[str] = []
    try:
        if (prepare := getattr(runner, "prepare", None)) is not None:
            await prepare(cookbook, goldens, catalogue)
        for i, golden in enumerate(goldens):
            half = pure[golden.golden]
            if half.status == "fail":
                report = GoldenReport(golden.golden, half.digest, list(half.assertions))
                report.check("live.skipped", False, "the pure half failed: this golden was not run")
                reports.append(report)
                continue
            try:
                live = await runner.run(golden, _input_bytes(golden, checkout))
            except CookbookTestError as error:
                wrapped = _with_run(error, runner, created)
                raise wrapped from (error if wrapped is not error else error.__cause__)
            report = _live_check(cookbook_id, golden, live)
            report.digest, report.run_id = half.digest, live.run_id
            report.assertions[:0] = half.assertions
            reports.append(report)
            if live.run_id is not None:
                created.append(live.run_id)
            cap = golden.budget_max.get("usd")
            if live.usd is not None and cap is not None and live.usd > cap and i + 1 < len(goldens):
                raise _with_run(CookbookTestError(
                    "spend_exceeded", f"{golden.golden} spent {live.usd} USD, over its cap {cap}: stopped before "
                                      f"{goldens[i + 1].golden}"), runner, created)
    finally:
        if (close := getattr(runner, "aclose", None)) is not None:
            await close()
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
            runner = default_live_runner(args.cas) if args.cas else default_live_runner()
            reports = asyncio.run(run_live(root, args.id, runner, checkout=checkout),
                                  loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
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
    test.add_argument("--cas", metavar="DIR", help="the stack's CAS directory, for --live (default: the container's)")
    test.set_defaults(func=_handler)
