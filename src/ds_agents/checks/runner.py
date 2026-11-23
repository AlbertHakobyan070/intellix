"""The checks runner (docs/contracts/M5a.md 6.2 and 6.3; Revision 16's M5-2 rulings 11 to 14, 21 and 22, N4, N5 and S4 to S6;
Revision 13 rulings 12 and 17; Revision 15's `check_id` guard, M5-F ruling 22).

Contract:
- `KernelChecks` is 6.3's Protocol, widened by M5b Revision 11 A1 with `outputs` and `args` (the composed arguments, one mapping
  per entry); M5b's `SandboxChecks` implements it, and M5a wires none.
- `CheckRunner(catalogue, *, kernel=None)` implements `runtime.StepChecks` over the catalogue loaded at worker start.
  `known(id)` is true for a platform id, an id of `catalogue.checks` and every floor id (S5). `run(spec, *, ctx, outputs, claims,
  calls, deviations=(), tool_results=None)` returns one `CheckReport` for one spec (ruling 21: the runtime calls it per spec):
  - a platform id: the arguments resolved, then its `PLATFORM_CHECKS` check over `PlatformInputs`, whose outputs are the written
    ones in declared order without `claims` and `checks` (ruling 22) and whose spec is the spec as compiled (S4's origins);
  - a pack id: the pack's pin first (N4: a missing pin or another live digest raises `StepKindUnavailable(f"pack_changed:{pack}")`
    before the entry is read), then the arguments resolved over the entry's defaults (6.2: an acceptance entry's argument wins),
    then `skip_when`, then `checks_kernel_unavailable` with no kernel, else the kernel's result for the one entry it is given;
  - an id neither holds (a floor id whose pack did not load): `error` `check_unknown` (S5).
- Arguments (rulings 11 and 12): each whole-string `$prereg.<path>` of `spec.args` resolves with `resolve_refs`' own addressing
  over `overlay(ctx.plan.preregistration, deviations)` (a `DeviationError` is `error`; no block is `MissingRef`), every other
  value through `resolve_refs(..., inputs=resolve_inputs(ctx), max_bytes=PROFILE_MAX_BYTES)`; each string is resolved once, so
  a locked value that still holds a `$steps` reference stays that string.
- `skip_when` (6.2, Revision 4, S4) is evaluated over {"artifact": <the step's inputs and written outputs it reads, by name>,
  "args": <the arguments>}; true gives `skipped`. A floor id's (`is_floor`) is never evaluated, so the check runs, when it reads
  an argument a cell or a model wrote (`value_origin` written), or a path under `artifact.profile.` that does not exist in the
  profile (a null leaf exists); its `artifact.profile` is the JSON of the step input `profile` only when a `profiler.profile` tool
  step produced it and it reads bounded and strict, else it does not resolve. Any other id's artifacts are read as `binds` reads
  them (an unreadable one is `error`).
- Reports (ruling 14): a skip is `CheckReport(spec.id, ok=True, status="skipped")` with no result; every other report holds a
  `CheckResult` whose `check_id` is `spec.id`, with `status = result.status` and `ok = status in ("pass", "warn")`; a result for
  another id (M5-F ruling 22), not exactly one kernel result, or an estimator's `fail` is `checks_output_invalid`.
- Caught (ruling 14), each `error` whose message is the exception's type name: `ValueError`, `LookupError`, `TypeError`,
  `RecursionError`, `BlobCorrupt`, `OSError`, jsonschema's `SchemaError` and referencing's `Unresolvable`; `RefTooLarge` is
  `checks_payload_too_large`. Nothing else: `StepKindUnavailable`, `BudgetExceeded`, `EngineError` and every `SubstrateError`
  (`Fenced`) reach `drive()`.
- The runner logs nothing. `calls` goes only to the kernel; no platform check receives it and none calls a model (S6).
- `run` never parses or matches a whole report on the event loop (M5a Revision 17's ruling 21, F4): `report.numbers_traced`,
  the one check that does, calls `strip_urls_with_lines`, `number_tokens` and `match_numbers` through `asyncio.to_thread`
  (checks/report.py), one report at a time, and `run` awaits it as it awaits every platform check.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol

from jsonschema.exceptions import SchemaError
from referencing.exceptions import Unresolvable

from ds_agents.artifacts.cas import BlobCorrupt
from ds_agents.checks.binds import MISSING, artifact_value
from ds_agents.checks.models import CheckResult, overlay
from ds_agents.checks.registry import PLATFORM_CHECKS, PlatformInputs, pinned, producer, strict_json, value_origin
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, CheckReport, RefTooLarge, resolve_inputs, resolve_refs
from ds_agents.plan.conditions import evaluate, parse, paths
from ds_agents.plan.skills import is_floor

if TYPE_CHECKING:
    from ds_agents.checks.models import DeviationRef, StepClaim
    from ds_agents.engine.program import StepContext
    from ds_agents.engine.runtime import AttemptCalls
    from ds_agents.events.models import OutputEntry
    from ds_agents.plan.catalogue import Catalogue
    from ds_agents.plan.ir import CheckSpec, Json, Sha256Str
    from ds_agents.plan.skills import CheckEntry, LoadedPack

__all__ = ["CheckRunner", "KernelChecks"]

_CAUGHT = (ValueError, LookupError, TypeError, RecursionError, BlobCorrupt, OSError, SchemaError, Unresolvable)   # ruling 14
_RUNTIME_NAMES = ("claims", "checks")                      # ruling 22: never an authored output


class KernelChecks(Protocol):            # M5b implements it (tools/check_tools.py); None in M5a: a pack check is `error`
    async def run(self, entries: Sequence[tuple[CheckSpec, CheckEntry, LoadedPack]], *, ctx: StepContext,
                  calls: AttemptCalls, outputs: tuple[OutputEntry, ...] = (),
                  args: Sequence[Mapping[str, Json]] | None = None) -> tuple[CheckResult, ...]: ...


def _error(check_id: str, message: str) -> CheckReport:
    return CheckReport(check_id, ok=False, status="error", result=CheckResult(check_id=check_id, status="error", message=message))


class CheckRunner:
    """`runtime.StepChecks` for platform and pack checks (see the module docstring)."""

    def __init__(self, catalogue: Catalogue, *, kernel: KernelChecks | None = None) -> None:
        self.catalogue, self.kernel = catalogue, kernel

    def known(self, check_id: str) -> bool:
        return check_id in PLATFORM_CHECKS or check_id in self.catalogue.checks or is_floor(check_id)

    async def run(self, spec: CheckSpec, *, ctx: StepContext, outputs: tuple[OutputEntry, ...], claims: tuple[StepClaim, ...],
                  calls: AttemptCalls, deviations: tuple[DeviationRef, ...] = (),
                  tool_results: tuple[tuple[str, Sha256Str], ...] | None = None) -> CheckReport:
        info = self.catalogue.checks.get(spec.id)
        platform = spec.id in PLATFORM_CHECKS
        if not platform and (info is None or info.entry is None):
            return _error(spec.id, "check_unknown")                         # S5: never silently unavailable
        pack = None if platform else pinned(self.catalogue, ctx.plan, info.pack)      # N4: before the entry is read
        try:
            args = await _arguments(spec, ctx, deviations)
            if pack is None:
                declared = {c.name: i for i, c in enumerate(ctx.step.outputs) if c.name not in _RUNTIME_NAMES}
                ordered = tuple(sorted((o for o in outputs if o.name in declared), key=lambda o: declared[o.name]))
                result = await PLATFORM_CHECKS[spec.id](PlatformInputs(
                    spec=spec, ctx=ctx, outputs=ordered, claims=tuple(claims), deviations=tuple(deviations), args=args,
                    catalogue=self.catalogue, tool_results=tool_results))
            else:
                entry = info.entry
                args = {**entry.args, **args}
                if entry.skip_when is not None and await _skips(spec, entry.skip_when, ctx=ctx, outputs=outputs, args=args):
                    return CheckReport(spec.id, ok=True, status="skipped")
                if self.kernel is None:
                    return _error(spec.id, "checks_kernel_unavailable")
                results = await self.kernel.run(((spec, entry, pack),), ctx=ctx, calls=calls, outputs=outputs, args=(args,))
                result = results[0] if isinstance(results, tuple | list) and len(results) == 1 else None
                if entry.kind == "estimator" and isinstance(result, CheckResult) and result.status == "fail":
                    result = None                                            # an estimator passes, warns or errs (6.4)
        except RefTooLarge:
            return _error(spec.id, "checks_payload_too_large")
        except _CAUGHT as error:
            return _error(spec.id, type(error).__name__)
        if not isinstance(result, CheckResult) or result.check_id != spec.id:
            return _error(spec.id, "checks_output_invalid")
        return CheckReport(spec.id, ok=result.status in ("pass", "warn"), status=result.status, result=result)


async def _arguments(spec: CheckSpec, ctx: StepContext, deviations: Sequence[DeviationRef]) -> dict[str, Json]:
    """Rulings 11 and 12 over `spec.args` (see the module docstring)."""
    if not spec.args:
        return {}
    inputs = resolve_inputs(ctx)
    overlaid: list[Any] = []

    async def resolved(value: Any) -> Any:
        if isinstance(value, str) and value.startswith("$prereg."):
            if not overlaid:                                 # resolve_refs reads $prereg from ctx.plan alone
                block = ctx.plan.preregistration
                block = block if block is None else overlay(block, deviations)
                overlaid.append(SimpleNamespace(plan=ctx.plan.model_copy(update={"preregistration": block})))
            return await resolve_refs(value, ctx=overlaid[0], inputs=inputs, max_bytes=PROFILE_MAX_BYTES)
        if isinstance(value, Mapping):
            return {k: await resolved(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [await resolved(v) for v in value]
        return await resolve_refs(value, ctx=ctx, inputs=inputs, max_bytes=PROFILE_MAX_BYTES)

    return {name: await resolved(value) for name, value in spec.args.items()}


async def _profile(ctx: StepContext) -> Json:
    """A floor `skip_when`'s `artifact.profile` (6.2): the step input `profile` when a `profiler.profile` tool step produced it
    and it reads bounded and strict; `MISSING` otherwise (it does not resolve, so the floor check runs)."""
    binding = next((b for b in ctx.step.inputs if b.name == "profile"), None)
    step = None if binding is None else producer(ctx.plan, binding)
    bound = None if binding is None else resolve_inputs(ctx).get(binding.source)
    if bound is None or step is None or step.kind != "tool" or step.tool != "profiler.profile":
        return MISSING
    data = await ctx.blobs.get_bytes(bound.sha256)
    try:
        return MISSING if len(data) > PROFILE_MAX_BYTES else strict_json(data)
    except (ValueError, RecursionError):
        return MISSING


def _exists(node: Any, parts: Sequence[str]) -> bool:
    for part in parts:                                       # as `conditions.evaluate` walks a path: mappings only
        if not (isinstance(node, Mapping) and part in node):
            return False
        node = node[part]
    return True


async def _skips(spec: CheckSpec, text: str, *, ctx: StepContext, outputs: Sequence[OutputEntry],
                 args: Mapping[str, Json]) -> bool:
    """Whether `skip_when` holds (see the module docstring); False whenever a floor id's cannot be evaluated."""
    condition = parse(text)
    read = [p.split(".") for p in paths(condition)]
    artifacts = [p for p in read if p[0] == "artifact"]
    if is_floor(spec.id):
        argued = {n for p in read if p[0] == "args" for n in (p[1:2] or spec.args)}
        if any(n in spec.args and value_origin(spec.args[n], ctx) == "written" for n in argued):     # S4
            return False
        artifact = {}
        if artifacts:                                        # the loader admits only artifact.profile.* here
            profile = await _profile(ctx)
            if profile is MISSING or not all(p[1:2] == ["profile"] and _exists(profile, p[2:]) for p in artifacts):
                return False
            artifact = {"profile": profile}
    else:
        inputs = resolve_inputs(ctx)
        artifact = {n: v for n in sorted({n for p in artifacts for n in p[1:2]})
                    if (v := await artifact_value(n, ctx=ctx, outputs=outputs, inputs=inputs)) is not MISSING}
    return evaluate(condition, {"artifact": artifact, "args": dict(args)})
