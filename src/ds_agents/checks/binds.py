"""A pack entry's bindings, resolved (docs/contracts/M5a.md 6.2 with Revisions 6 and 7; Revision 16's M5-2 N5: the one public
binding resolver, which M5b's `SandboxChecks` calls, so the floor's input rules are written once).

Contract:
- `resolve_binds(spec, entry, *, ctx, outputs, args)` returns every binding of `entry.binds`, by name, in the entry's order:
  - `$artifact.<name>[.<path>]`: the value of the step's input `<name>` as bound (`runtime.resolve_inputs`), else of its written
    output `<name>` (`outputs`), then `<path>` walked as `resolve_refs` walks one (an object key, or a list index of digits).
    A `*.json` kind is read at most `PROFILE_MAX_BYTES` (else `RefTooLarge`, which the runner reports as
    `checks_payload_too_large`) and decoded with ruling 14's strict JSON; a `report.md` is its UTF-8 text (a string, no path).
  - For a floor id (`plan.skills.is_floor`), `$artifact.cv_choice[.<path>]` resolves only from a step input whose producer is a
    `tables.evaluate` tool step; bound from any other producer (an agent can collect a `method_choice.json`, 7.7), or with no
    input of that name, it is null, never an error (Revisions 6 and 7), so model output cannot switch off an entity mode.
  - `$dataset.<name>`: `{"sha256", "kind"}` of the step's input or written output `<name>` of kind `dataset.tabular` or
    `table.parquet`, for M5b to stage; it is never read here.
  - `$args.<n>`: `args[n]`, the runner's arguments (the acceptance entry's, else the entry's defaults).
  - `$run.seed`: the step seed (M1 2.5, `plan.canonical.step_seed`).
- Absent, not an error (M5b Revision 18 F1 and F8): a `$artifact.<name>[.<path>]` or `$dataset.<name>` is null, as a whole, when
  the step has neither the input as bound nor a written output `<name>`, and either (F1) the step's input `<name>` is declared
  `optional: true` (`resolve_inputs` left it unbound), or (F8) the binding is one of `entry.optional_binds` and the step has no
  input `<name>` and declares no output `<name>`. A declared output not written, or a path that does not resolve, stays an error.
- Anything else that does not resolve raises `BindError`, a `ValueError` whose message names the binding (never a value); the
  runner reports it as `error`.
- `artifact_value(name, *, ctx, outputs, inputs)` is that lookup and decoding for one name (`MISSING` when the step has neither an
  input nor a written output of that name); the runner's `skip_when` reads artifacts through it.

Pure except reading the CAS through `ctx.blobs`."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ds_agents.checks.registry import producer, strict_json
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, RefTooLarge, resolve_inputs
from ds_agents.plan.canonical import step_seed
from ds_agents.plan.skills import is_floor

if TYPE_CHECKING:
    from ds_agents.engine.program import StepContext
    from ds_agents.events.models import OutputEntry
    from ds_agents.plan.ir import CheckSpec, InputBinding, Json, PlanRevision
    from ds_agents.plan.skills import CheckEntry

__all__ = ["MISSING", "BindError", "artifact_value", "resolve_binds"]

MISSING: Any = object()                                     # the step has no input or written output of that name
_TABULAR = ("dataset.tabular", "table.parquet")


class BindError(ValueError):
    """A binding that does not resolve (6.2): status `error`. The message names the binding, never a value."""

    def __init__(self, name: str, binding: str, why: str) -> None:
        super().__init__(f"binding {name} ({binding}): {why}")


def _input_kind(plan: PlanRevision, binding: InputBinding) -> str | None:
    head, _, name = binding.source.rpartition(".")
    if head == "run":
        return next((i.kind for i in plan.inputs if i.name == name), None)
    step = producer(plan, binding)
    return None if step is None else next((c.kind for c in step.outputs if c.name == name), None)


def _found(name: str, ctx: StepContext, outputs: Sequence[OutputEntry],
           inputs: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """(sha256, kind) of the step's input `name` as bound, else of its written output `name`; None when neither."""
    binding = next((b for b in ctx.step.inputs if b.name == name), None)
    if binding is not None and binding.source in inputs:
        return inputs[binding.source].sha256, _input_kind(ctx.plan, binding)
    written = next((o for o in outputs if o.name == name), None)
    contract = next((c for c in ctx.step.outputs if c.name == name), None)
    return None if written is None else (written.sha256, None if contract is None else contract.kind)


async def _decoded(ctx: StepContext, sha256: str, kind: str | None, where: str) -> Json:
    """The artifact `sha256` of `kind` as a value: bounded strict JSON, or a report's text; `ValueError` names `where`."""
    if kind is None or not (kind.endswith(".json") or kind == "report.md"):
        raise ValueError(f"{where}: an artifact of kind {kind} has no JSON value")
    data = await ctx.blobs.get_bytes(sha256)
    if len(data) > PROFILE_MAX_BYTES:                      # ruling 14: never decoded
        raise RefTooLarge(f"{where}: the blob is longer than {PROFILE_MAX_BYTES} bytes")
    try:
        return data.decode("utf-8") if kind == "report.md" else strict_json(data)
    except (ValueError, RecursionError):
        raise ValueError(f"{where}: not strict JSON" if kind != "report.md" else f"{where}: not UTF-8 text") from None


async def artifact_value(name: str, *, ctx: StepContext, outputs: Sequence[OutputEntry], inputs: Mapping[str, Any]) -> Json:
    """The value of the step's input or written output `name` (see the module docstring); `MISSING` when it has neither."""
    found = _found(name, ctx, outputs, inputs)
    return MISSING if found is None else await _decoded(ctx, *found, f"artifact {name}")


def _walk(node: Any, path: list[str]) -> Any:
    for part in path:                                       # as engine/runtime.py's `_descend` walks a `$steps` path
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return MISSING
    return node


async def _platform_choice(ctx: StepContext, inputs: Mapping[str, Any]) -> Json:
    """The floor's `cv_choice` (Revisions 6 and 7): the input's JSON when a `tables.evaluate` tool step produced it, else None."""
    binding = next((b for b in ctx.step.inputs if b.name == "cv_choice"), None)
    step = None if binding is None else producer(ctx.plan, binding)
    if binding is None or binding.source not in inputs or step is None or step.kind != "tool" or step.tool != "tables.evaluate":
        return None
    return await _decoded(ctx, inputs[binding.source].sha256, _input_kind(ctx.plan, binding), "artifact cv_choice")


def _absent(name: str, artifact: str, ctx: StepContext, entry: CheckEntry) -> bool:
    """The step neither took nor wrote `artifact` and may lack it: an `optional: true` input, or an optional bind of a name the
    step neither takes nor declares as an output (the module docstring)."""
    binding = next((b for b in ctx.step.inputs if b.name == artifact), None)
    if binding is not None:
        return binding.optional
    return name in entry.optional_binds and all(c.name != artifact for c in ctx.step.outputs)


async def resolve_binds(spec: CheckSpec, entry: CheckEntry, *, ctx: StepContext, outputs: Sequence[OutputEntry],
                        args: Mapping[str, Json]) -> dict[str, Json]:
    """`entry.binds` resolved for the step under `ctx` (see the module docstring). Raises `BindError` or `RefTooLarge`."""
    inputs = resolve_inputs(ctx)
    out: dict[str, Json] = {}
    for name, binding in entry.binds.items():
        root, _, rest = binding[1:].partition(".")
        if root == "run":                                   # BIND admits only $run.seed
            out[name] = step_seed(ctx.plan.pins.seed_root, ctx.step.id)
        elif root == "args":
            if rest not in args:
                raise BindError(name, binding, "no such argument")
            out[name] = args[rest]
        elif root == "dataset":
            found = _found(rest, ctx, outputs, inputs)
            if found is None and _absent(name, rest, ctx, entry):
                out[name] = None
                continue
            if found is None or found[1] not in _TABULAR:
                raise BindError(name, binding, "no tabular input or output of that name")
            out[name] = {"sha256": found[0], "kind": found[1]}
        else:
            artifact, *path = rest.split(".")
            try:                                            # RefTooLarge is a LookupError: it passes through, by name
                if is_floor(spec.id) and artifact == "cv_choice":
                    value = await _platform_choice(ctx, inputs)
                    if value is None:
                        out[name] = None
                        continue
                else:
                    value = await artifact_value(artifact, ctx=ctx, outputs=outputs, inputs=inputs)
                    if value is MISSING and _absent(name, artifact, ctx, entry):
                        out[name] = None
                        continue
            except ValueError:
                raise BindError(name, binding, "the artifact has no JSON value") from None
            value = MISSING if value is MISSING else _walk(value, path)
            if value is MISSING:
                raise BindError(name, binding, "no value there")
            out[name] = value
    return out
