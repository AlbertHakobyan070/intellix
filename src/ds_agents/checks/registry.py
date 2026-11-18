"""The platform checks' registry, and what every platform check reads and how (docs/contracts/M5a.md 6.4, Revision 4; Revision
16's M5-2 rulings 5, 11, 13, 14, 15, 20 and 22, N3, N4, S3 and S4, M5-F ruling 18, and 'What each package creates and owns').

Contract:
- `PlatformInputs` is what a platform check reads, built by the runner (`checks/runner.py`) for one spec: the spec as compiled,
  the step's context, the step's outputs in declared order without `claims` and `checks` (ruling 22), its claims as M5-R
  resolved them (Revision 13 ruling 17), this attempt's approved deviations in decision order, the resolved arguments
  (rulings 11 and 12), the runner's catalogue (ruling 13) and the attempt's tool results (ruling 15: None when not wired).
  Every field is passed, always: none has a default.
- `PlatformCheck` is `async def(inputs: PlatformInputs) -> CheckResult`, pure except reading the CAS through `inputs.ctx.blobs`;
  it calls no model (S6). `PLATFORM_CHECKS` maps each id of `checks.models.PLATFORM_CHECK_IDS` to its check, read-only: a check
  module registers its checks with `@platform(id)` when it is imported, and this module imports the four check modules last,
  so the mapping is whole whichever module a process imports first (ruling 5). `platform` refuses an id outside
  `PLATFORM_CHECK_IDS` and a second registration.
- A registered check returns its own `CheckResult`. A `CheckError` raised inside it becomes status `error` with the error's
  fixed message and `details` holding a fixed `reason` code and the values involved (S3). `StepKindUnavailable`
  (`pack_changed:<pack>`, rulings 13 and N4) and every other exception propagate: the runner's catch is ruling 14's.
- What a check reads, and how:
  - `declared(inputs, kind)`: the step's declared outputs of `kind` other than `claims` and `checks`, in declared order, each
    with its written entry or None (rulings 20 and 22).
  - `read` and `output_json`/`output_text`: a blob is read from the CAS and refused undecoded above `PROFILE_MAX_BYTES`
    (`checks_payload_too_large`); JSON is `strict_json` (ruling 14: NaN, Infinity, a duplicate key and a number that overflows
    to infinity are refused: `output <name>: not strict JSON`); text is UTF-8.
  - `overlaid(inputs)`: the attempt's revision's pre-registration overlaid with this attempt's approved deviations (6.4); with
    no pre-registration no deviation applies; a `DeviationError` is `error`.
  - `platform_record(inputs, name)`: ruling 11 for an argument read as a method record (`args.choice`, `args.alternatives`, or a
    path into one). The spec's argument must be a whole `$steps` or `$inputs` reference through a step input whose producer is
    a `tables.evaluate` tool step (else `error`); the record is read from the CAS through that input, bounded and strict, and
    validated as `MethodChoice`, so no agent-written record reaches a check. It returns the record, the reference's path and
    the value there (the record's own JSON for a bare reference). It reads the binding, not the runner's resolved value, so it
    holds whatever form the runner gives `args`.
  - `origin(inputs, name)` (`value_origin` of the spec's raw argument) and `shown(inputs, name, text)` (S4): an argument is
    literal when it holds no reference, platform when it is a whole reference through a `profiler.profile` or
    `tables.evaluate` tool step's output, written otherwise (`$prereg` and `$run` included); a written argument's strings are
    printed only as `json.dumps`.
  - `pinned_pack(inputs, pack)` and `pinned(catalogue, plan, pack)` (ruling 13, N4; the runner checks a pack check's pack with
    the second): the live pack only when the plan pins it at its live digest; a missing pack, a missing pin or another digest
    raises `StepKindUnavailable(f"pack_changed:{pack}")`, never a check status.
- Messages (6.1, M5-F ruling 18): one line of at most 300 characters (`line`). Every string a cell or a model wrote, and every
  key or path read from such an artifact, is printed only as `json.dumps` after a non-word character; plan values,
  pinned-table values and platform counts are printed bare; values go to `details`. Every list in a result is in text order,
  in declared order or sorted (N3).
"""
from __future__ import annotations

import functools
import json
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from ds_agents.checks.models import PLATFORM_CHECK_IDS, CheckResult, DeviationError, DeviationRef, StepClaim, overlay
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, resolve_inputs
from ds_agents.plan.ir import MethodChoice

if TYPE_CHECKING:
    from ds_agents.engine.program import StepContext
    from ds_agents.events.models import OutputEntry
    from ds_agents.plan.catalogue import Catalogue
    from ds_agents.plan.ir import CheckSpec, InputBinding, Json, PlanRevision, Preregistration, Sha256Str, Step
    from ds_agents.plan.skills import LoadedPack

__all__ = ["PLATFORM_CHECKS", "CheckError", "PlatformCheck", "PlatformInputs", "declared", "line", "origin", "output_json",
           "output_text", "overlaid", "pinned", "pinned_pack", "platform", "platform_record", "producer", "read", "result",
           "shown", "strict_json", "value_origin"]

_RUNTIME_NAMES = ("claims", "checks")                                    # ruling 20: never an authored output
_PLATFORM_TOOLS = ("profiler.profile", "tables.evaluate")                # S4's platform origin (6.6's platform-built outputs)
_REFERENCES = ("$steps.", "$inputs.", "$run.", "$prereg.")               # resolve_refs' whole-string references


@dataclass(frozen=True)
class PlatformInputs:
    spec: CheckSpec
    ctx: StepContext
    outputs: tuple[OutputEntry, ...]
    claims: tuple[StepClaim, ...]
    deviations: tuple[DeviationRef, ...]                       # this attempt's, decision "approved" only
    args: dict[str, Json]                                      # resolved: no "$" reference is left (rulings 11 and 12)
    catalogue: Catalogue                                       # the runner's, loaded at worker start (ruling 13)
    tool_results: tuple[tuple[str, Sha256Str], ...] | None     # (tool, sha256) of each ok durable call, in call order; None:
                                                               # not wired (ruling 15)


type PlatformCheck = Callable[[PlatformInputs], Awaitable[CheckResult]]


class CheckError(ValueError):
    """A platform check that cannot run on its inputs: status `error`, the fixed `message`, and `details` holding a fixed
    `reason` code and the values involved (S3). Raised inside a registered check, which returns it as its result."""

    def __init__(self, message: str, reason: str, **details: Json) -> None:
        super().__init__(message)
        self.message, self.details = message, {"reason": reason, **details}


_CHECKS: dict[str, PlatformCheck] = {}
PLATFORM_CHECKS: Mapping[str, PlatformCheck] = MappingProxyType(_CHECKS)


def platform(check_id: str) -> Callable[[PlatformCheck], PlatformCheck]:
    """Registers a check under its platform id (see the module docstring)."""
    def register(check: PlatformCheck) -> PlatformCheck:
        if check_id not in PLATFORM_CHECK_IDS:
            raise ValueError(f"{check_id} is not a platform check id")
        if check_id in _CHECKS:
            raise ValueError(f"{check_id} is registered twice")

        @functools.wraps(check)
        async def run(inputs: PlatformInputs) -> CheckResult:
            try:
                return await check(inputs)
            except CheckError as error:
                return CheckResult(check_id=check_id, status="error", message=line(error.message), details=error.details)

        _CHECKS[check_id] = run
        return run
    return register


def line(text: str) -> str:
    """`text` as a message (6.1): one line, at most 300 characters (a longer one is cut; scrub_values masks a cut quote)."""
    text = " ".join(text.splitlines())
    return text if len(text) <= 300 else text[:299] + "…"


def result(check_id: str, status: Literal["pass", "warn", "fail"], message: str, **details: Json) -> CheckResult:
    return CheckResult(check_id=check_id, status=status, message=line(message), details=details)


# --- reading the step's artifacts (rulings 14, 20 and 22) -------------------------------------------------------------------


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a duplicate key")
    return out


def _constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number that overflows to infinity")
    return value


def strict_json(data: bytes) -> Json:
    """Ruling 14's strict JSON of UTF-8 `data`. Raises `ValueError` (`UnicodeDecodeError` and `JSONDecodeError` included) or
    `RecursionError`; the caller names the artifact."""
    return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_finite)


def declared(inputs: PlatformInputs, kind: str) -> tuple[tuple[str, OutputEntry | None], ...]:
    """(name, written entry or None) of each declared output of `kind`, `claims` and `checks` left out, in declared order."""
    written = {o.name: o for o in inputs.outputs}
    return tuple((c.name, written.get(c.name)) for c in inputs.ctx.step.outputs
                 if c.kind == kind and c.name not in _RUNTIME_NAMES)


async def read(inputs: PlatformInputs, sha256: str, /, **where: Json) -> bytes:
    """The CAS blob `sha256`, refused undecoded above `PROFILE_MAX_BYTES` (`where` names it in `details`)."""
    data = await inputs.ctx.blobs.get_bytes(sha256)
    if len(data) > PROFILE_MAX_BYTES:
        raise CheckError("checks_payload_too_large", "payload_too_large", **where)
    return data


async def output_json(inputs: PlatformInputs, entry: OutputEntry) -> Json:
    data = await read(inputs, entry.sha256, output=entry.name)
    try:
        return strict_json(data)
    except (ValueError, RecursionError):
        raise CheckError(f"output {entry.name}: not strict JSON", "not_strict_json", output=entry.name) from None


async def output_text(inputs: PlatformInputs, entry: OutputEntry) -> str:
    data = await read(inputs, entry.sha256, output=entry.name)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise CheckError(f"output {entry.name}: not UTF-8 text", "not_utf8", output=entry.name) from None


def overlaid(inputs: PlatformInputs) -> Preregistration | None:
    p = inputs.ctx.plan.preregistration
    if p is None:
        return None
    try:
        return overlay(p, inputs.deviations)
    except DeviationError as error:                               # its message never holds a proposed value
        raise CheckError("an approved deviation cannot be applied", "deviation_error", error=str(error)) from None


# --- arguments: origins (S4) and method records (ruling 11) ---------------------------------------------------------------------


def producer(plan: PlanRevision, binding: InputBinding) -> Step | None:
    """The plan step that produces `binding`'s artifact; None for a run input."""
    head = binding.source.rpartition(".")[0]
    return None if head == "run" else next((s for s in plan.steps if s.id == head), None)


def _reference(raw: Any, ctx: StepContext) -> tuple[InputBinding, list[str]] | None:
    """The step input a whole-string `$steps` or `$inputs` reference reads, and the path after it, as `resolve_refs` reads them
    (engine/runtime.py `_resolve_one`); None for any other value."""
    if not isinstance(raw, str):
        return None
    if raw.startswith("$steps."):
        rest = raw[len("$steps."):]
        ids = sorted((s.id for s in ctx.plan.steps if rest.startswith(s.id + ".")), key=len, reverse=True)
        if not ids:
            return None
        name, *path = rest[len(ids[0]) + 1:].split(".")
        binding = next((b for b in ctx.step.inputs if b.source == f"{ids[0]}.{name}"), None)
    elif raw.startswith("$inputs."):
        name, *path = raw[len("$inputs."):].split(".")
        binding = next((b for b in ctx.step.inputs if b.name == name), None)
    else:
        return None
    return None if binding is None else (binding, path)


def _holds_reference(value: Any) -> bool:
    if isinstance(value, str):
        return value.startswith(_REFERENCES)
    if isinstance(value, Mapping):
        return any(_holds_reference(v) for v in value.values())
    if isinstance(value, list | tuple):
        return any(_holds_reference(v) for v in value)
    return False


def value_origin(raw: Any, ctx: StepContext) -> Literal["literal", "platform", "written"]:
    """S4's origin of an argument as the spec writes it (`raw`); the runner reads it for a floor check's `skip_when` too."""
    if not _holds_reference(raw):
        return "literal"
    found = _reference(raw, ctx)
    step = None if found is None else producer(ctx.plan, found[0])
    return "platform" if step is not None and step.kind == "tool" and step.tool in _PLATFORM_TOOLS else "written"


def origin(inputs: PlatformInputs, name: str) -> Literal["literal", "platform", "written"]:
    return value_origin(inputs.spec.args.get(name), inputs.ctx)


def shown(inputs: PlatformInputs, name: str, text: str) -> str:
    """`text`, a string of argument `name`, as a message prints it: bare unless the argument is written (S4)."""
    return json.dumps(text) if origin(inputs, name) == "written" else text


async def platform_record(inputs: PlatformInputs, name: str) -> tuple[MethodChoice, list[str], Json]:
    found = _reference(inputs.spec.args.get(name), inputs.ctx)
    step = None if found is None else producer(inputs.ctx.plan, found[0])
    if found is None or step is None or step.kind != "tool" or step.tool != "tables.evaluate":
        raise CheckError(f"args.{name} is not a tables.evaluate output", "not_a_platform_record", argument=name)
    binding, path = found
    bound = resolve_inputs(inputs.ctx).get(binding.source)
    if bound is None:
        raise CheckError(f"args.{name}: its input {binding.name} is not available", "input_unavailable", argument=name)
    data = await read(inputs, bound.sha256, argument=name)
    try:
        record = MethodChoice.model_validate(strict_json(data))
    except (ValueError, RecursionError):
        raise CheckError(f"args.{name} is not a method record", "not_a_method_choice", argument=name) from None
    node: Any = record.model_dump(mode="json")
    for part in path:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise CheckError(f"args.{name}: the record has no value at its path", "path_absent", argument=name)
    return record, path, node


# --- pinned content (ruling 13, N4) ------------------------------------------------------------------------------------------


def pinned(catalogue: Catalogue, plan: PlanRevision, pack: str) -> LoadedPack:
    """The live `pack` only when `plan` pins it at its live digest, else `StepKindUnavailable(f"pack_changed:{pack}")`."""
    pin = dict(plan.pins.skills).get(pack)
    live = catalogue.packs.get(pack)
    if pin is None or live is None or live.digest != pin:
        raise StepKindUnavailable(f"pack_changed:{pack}")
    return live


def pinned_pack(inputs: PlatformInputs, pack: str) -> LoadedPack:
    return pinned(inputs.catalogue, inputs.ctx.plan, pack)


# Each check module registers its checks here; imported last, so the names above exist whichever module is imported first.
from ds_agents.checks import method, repro, report, schema  # noqa: E402, F401, I001
