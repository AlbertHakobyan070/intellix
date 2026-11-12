"""The built-in tools M3b registers (docs/contracts/M3b.md section 5.2): `artifact.read`, `artifact.write`, `ask_owner` and
`tables.evaluate`. Importing this module registers them (`ds_agents.engine.runtime` does).

Contract:
- `artifact.read {ref}` reads the bytes of an alias or an identity through `parse_ref` and `identity`; it is `data_derived`, so
  the runtime's egress filter applies. An alias is looked up among the plan's run inputs and the outputs of the run's attempts
  (the runtime never queries the database); an identity names the sha256 directly and must be of this project.
- `artifact.write {name, media_type, text | json}` stores the bytes with `ctx.blobs.put_bytes` and returns the alias and the
  identity with the sha256. The name is a declared output of the step or a scratch name (`SCRATCH_PREFIX`); anything else raises.
  The alias is bound only at the attempt's finish, with the outputs the model submits.
- `ask_owner` is declared so that a grant can name it; the runtime answers it through `ctx.questions` and never calls `run`.
- `tables.evaluate {table, inputs, choice_id}` evaluates a decision table of the catalogue (the same function as the compiler's
  stage 4). `drop_null_literals` is the run-time form of its null-omission rule: a key whose value is null in the compiled
  `args.inputs` is left out, and every value resolved from a reference is passed as it is, null included. `check_column_refs`
  checks column names where the columns are known.
"""
from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ds_agents.artifacts.registry import AliasRef, IdentityRef, identity, parse_ref
from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import NAME, Json, MethodChoice
from ds_agents.plan.tables import TableError, evaluate_table
from ds_agents.tools import registry as tools

__all__ = ["SCRATCH_PREFIX", "ColumnRefMissing", "ToolError", "artifact_bytes_sha", "check_column_refs", "drop_null_literals",
           "known_aliases"]

SCRATCH_PREFIX = "scratch_"             # an artifact.write name with this prefix is not an output of the step


class ToolError(ValueError):
    """A tool's own failure: the loop shows the model a `status="error"` result with the scrubbed message."""


class ColumnRefMissing(ToolError):
    """A `column_ref` names a column the input does not have."""


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- artifact.read -----------------------------------------------------------------------------------------------------------


class ReadArgs(_Args):
    ref: str


def known_aliases(ctx: Any) -> dict[str, str]:
    """alias -> sha256 of the plan's run inputs and the outputs of every attempt the run snapshot holds."""
    found = {i.alias: i.sha256 for i in ctx.plan.inputs}
    for attempt in ctx.run.attempts:
        for out in attempt.outputs:
            found[out.alias] = out.sha256
    return found


def artifact_bytes_sha(ctx: Any, ref: str) -> str:
    """The sha256 a reference names, through `parse_ref` and `identity`; ToolError when it is not of this project or unknown."""
    try:
        parsed = parse_ref(ref)
    except ValueError as error:
        raise ToolError(str(error)) from error
    if parsed.project != ctx.run.project_id:
        raise ToolError(f"{ref}: not an artifact of project {ctx.run.project_id}")
    if isinstance(parsed, IdentityRef):
        return parsed.sha256
    assert isinstance(parsed, AliasRef)
    sha = known_aliases(ctx).get(ref)
    if sha is None:
        raise ToolError(f"{ref}: no such artifact is bound for this run")
    return sha


async def _read(call: tools.ToolCall) -> tools.ToolOutput:
    ctx, ref = call.ctx, call.args.ref
    sha = artifact_bytes_sha(ctx, ref)
    data = await ctx.blobs.get_bytes(sha)
    return tools.ToolOutput(text=data.decode("utf-8", errors="replace"),
                            data={"ref": identity(ctx.run.project_id, sha), "sha256": sha, "size": len(data)})


# --- artifact.write ----------------------------------------------------------------------------------------------------------


class WriteArgs(_Args):
    name: Annotated[str, Field(pattern=NAME)]
    media_type: Annotated[str, Field(min_length=3, max_length=100)]
    text: str | None = None
    json_: Json = Field(default=None, alias="json")

    @model_validator(mode="after")
    def _one_body(self) -> WriteArgs:
        if (self.text is not None) == ("json_" in self.model_fields_set):
            raise ValueError("exactly one of text and json")
        return self


async def _write(call: tools.ToolCall) -> tools.ToolOutput:
    ctx, args = call.ctx, call.args
    outputs = {o.name for o in ctx.step.outputs}
    if args.name not in outputs and not args.name.startswith(SCRATCH_PREFIX):
        raise ToolError(f"artifact name {args.name!r} is not an output of step {ctx.step.id} "
                        f"({', '.join(sorted(outputs)) or 'none'}) and not a scratch name ({SCRATCH_PREFIX}...)")
    body = args.text.encode("utf-8") if args.text is not None else jcs(args.json_)
    sha = await ctx.blobs.put_bytes(body)
    alias = f"art://{ctx.run.project_id}/{ctx.run.run_id}/{ctx.step.id}/{args.name}"
    ref = identity(ctx.run.project_id, sha)
    return tools.ToolOutput(
        text=f"wrote {args.name}: {alias} (identity {ref}, sha256 {sha}, {len(body)} bytes)",
        data={"alias": alias, "ref": ref, "sha256": sha, "size": len(body), "media_type": args.media_type, "name": args.name},
        written=(OutputEntry(name=args.name, alias=alias, sha256=sha),))


# --- ask_owner ---------------------------------------------------------------------------------------------------------------


class AskItem(_Args):
    text: Annotated[str, Field(min_length=1, max_length=500)]
    options: tuple[Annotated[str, Field(min_length=1, max_length=64)], ...] = ()
    default_option: Annotated[str, Field(max_length=64)] | None = None
    consequence: Annotated[str, Field(max_length=300)] = ""


class AskOwnerArgs(_Args):
    questions: Annotated[tuple[AskItem, ...], Field(min_length=1, max_length=5)]


async def _ask(call: tools.ToolCall) -> tools.ToolOutput:
    raise RuntimeError("ask_owner is answered by the step runtime through ctx.questions, never run as a tool")


# --- tables.evaluate ---------------------------------------------------------------------------------------------------------


class EvaluateArgs(_Args):
    table: str                                      # the table key, "test_selector.csv"
    inputs: dict[str, Json] = {}
    choice_id: str | None = None
    column_refs: tuple[str, ...] = ()               # the input paths whose values are column names
    columns: tuple[str, ...] | None = None          # the input's columns, where they are known


def drop_null_literals(value: Any) -> Any:
    """The compiled `args.inputs` without every key, at any depth, whose value is null (M3a section 4.3 stage 4)."""
    if isinstance(value, Mapping):
        return {k: drop_null_literals(v) for k, v in value.items() if v is not None}
    return value


def _path(inputs: Mapping[str, Any], path: str) -> Any:
    node: Any = inputs
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def check_column_refs(inputs: Mapping[str, Any], column_refs: Collection[str], columns: Collection[str] | None) -> None:
    """Each input path of `column_refs` that holds a column name must name one of `columns`; with none, nothing is known."""
    if columns is None:
        return
    for path in column_refs:
        name = _path(inputs, path)
        if isinstance(name, str) and name not in columns:
            raise ColumnRefMissing(f"input {path}: column {name!r} is not among the input's columns")


def _param_columns(call: tools.ToolCall) -> list[str]:
    """The column names the plan's parameters give the step's cookbook (params of type column_ref or column_list), in order."""
    origin = call.ctx.step.origin
    book = None if origin is None or call.catalogue is None else call.catalogue.cookbooks.get(origin.cookbook)
    if book is None:
        return []
    given = call.ctx.plan.params.get(origin.cookbook, {})
    names: list[str] = []
    for param, spec in book.spec.params.items():
        value = given.get(param)
        if spec.type in ("column_ref", "column_list") and value is not None:
            names.extend([value] if isinstance(value, str) else [v for v in value if isinstance(v, str)])
    return names


async def _evaluate(call: tools.ToolCall) -> tools.ToolOutput:
    args = call.args
    if call.catalogue is None:
        raise ToolError("tables.evaluate needs the content catalogue")
    table = call.catalogue.tables.get(args.table)
    if table is None:
        raise ToolError(f"table {args.table!r} is not in the catalogue")
    if args.choice_id is not None:      # the plan's recorded choice (owner, tie or table) is the artifact: never evaluated again
        choice = next((c for c in call.ctx.plan.choices if c.choice_id == args.choice_id), None)
        if choice is None:
            raise ToolError(f"choice {args.choice_id!r} is not in the plan")
        recorded = choice.model_dump(mode="json")
        return tools.ToolOutput(text=jcs(recorded).decode("utf-8"), data=recorded)
    inputs = json.loads(json.dumps(args.inputs))
    check_column_refs(inputs, args.column_refs, args.columns)
    named = _param_columns(call)
    if args.columns is not None:
        missing = [n for n in named if n not in args.columns]
        if missing:
            raise ColumnRefMissing(f"parameter columns {missing} are not among the input's columns")
    warnings = ()
    refs = ", ".join([*args.column_refs, *named])
    if refs and args.columns is None:                # M3b-D33: the columns come from the DataProfile (M4-7); until then, named
        warnings = (("column_ref", f"columns unknown until a DataProfile supplies them; not checked: {refs}"),)
    try:
        record = evaluate_table(table, inputs)
    except TableError as error:
        raise ToolError(str(error)) from error
    out = MethodChoice(**record, choice_id=f"{call.ctx.step.id}:{table.key}", inputs=inputs, decided_by="table",
                       chosen=None).model_dump(mode="json")
    return tools.ToolOutput(text=jcs(out).decode("utf-8"), data=out, warnings=warnings)


def _register() -> None:
    for impl in (tools.ToolImpl("artifact.read", ReadArgs, _read), tools.ToolImpl("artifact.write", WriteArgs, _write),
                 tools.ToolImpl("ask_owner", AskOwnerArgs, _ask), tools.ToolImpl("tables.evaluate", EvaluateArgs, _evaluate)):
        if tools.implementation(impl.name) is None:      # importing twice (a reload) registers once
            tools.register(impl)


_register()
