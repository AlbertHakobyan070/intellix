"""The schema checks of docs/contracts/M5a.md 6.4 as Revision 16 amends them (M5-2 rulings 13 and 17, N3, N4, S3; Revisions 3
and 4 for `schema.scheme_matches_choice`).

Contract (each a `PlatformCheck` registered in `PLATFORM_CHECKS`):
- `schema.json`: `args.output` names a written output, `args.schema` a schema id. The template is that of the one live pack that
  provides the id, read only once `pinned_pack` finds it pinned at its live digest, from the text the loader kept with the
  digest's bytes (`LoadedPack.templates`). With no live pack providing it, a pinned pack that is missing or changed ends the
  attempt (`pack_changed:<pack>`); otherwise the id is `error` (`schema_unpinned` when only `contracts/` holds it). The template
  is parsed strictly; a `$ref` or `$dynamicRef` that is not a local `#` fragment is `error` before validation, and the
  validator is `Draft202012Validator(template, registry=referencing.Registry())`, which resolves no remote reference; a
  `SchemaError` or an `Unresolvable` is `error`. Errors are sorted by `(jcs(list(error.absolute_path)), error.validator,
  error.message)` (N3). The message is the count and each error's keyword and schema path (template text, bare), never an
  error's own message, which echoes the instance; `details.errors` holds each error's instance path, keyword, schema path and
  the value found (a scalar as it is, an object or array as its sha256), the first `_ERRORS_KEPT` of them.
- `schema.method_choice_within_options` (ruling 17): each written `method_choice.json` output must validate as `MethodChoice`
  (else `error`), name a table the plan pins (else `error`) with the pin's digest (else `error`); the live table must have the
  pin's digest (else `pack_changed:<pack>`). Then `rule_id` must be a row of that table, `chosen`, when set, one of the row's
  parsed `out.options` (the record's own `options` never suffice), and, when the step has a `method_choice.json` input from a
  `tables.evaluate` step, the output must equal it in `runtime._TIE_FIELDS` by `jcs` (the one input, or the one with the
  output's `choice_id`); each broken rule fails, listed in `details.problems`.
- `schema.scheme_matches_choice`: `args.choice` is a bare `tables.evaluate` record (ruling 11). The expected scheme is its
  `selected.scheme`, except the two compound values, which map by its own `inputs.task.target_type` (`binary`/`multiclass`
  to the first, anything else to the second; no target type is `error`). The output `args.output` (a `spec.json`) must hold
  exactly that `scheme`; the found value is printed as `json.dumps` (a cell wrote it).
"""
from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from ds_agents.checks.registry import (
    CheckError,
    declared,
    output_json,
    pinned_pack,
    platform,
    platform_record,
    producer,
    read,
    result,
    shown,
    strict_json,
)
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.runtime import _TIE_FIELDS, resolve_inputs  # ruling 17: M5-R's names, imported, never copied
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import MethodChoice
from ds_agents.plan.tables import TableError, parse_cell

if TYPE_CHECKING:
    from ds_agents.checks.models import CheckResult
    from ds_agents.checks.registry import PlatformInputs
    from ds_agents.plan.ir import Json, PlanRevision
    from ds_agents.plan.tables import DecisionTable

__all__ = ["COMPOUND_SCHEMES"]

COMPOUND_SCHEMES = {"stratified_kfold_if_classification_else_kfold": ("stratified_kfold", "kfold"),          # Revision 4
                    "repeated_stratified_or_plain_kfold": ("repeated_stratified_kfold", "repeated_kfold")}
_CLASSIFICATION = ("binary", "multiclass")
_ERRORS_KEPT = 100              # ponytail: details keep the first 100 sorted errors (the count is whole); raise it if one helps


# --- schema.json (ruling 13) ----------------------------------------------------------------------------------------------------


def _remote(node: Any) -> bool:
    """A `$ref` or `$dynamicRef` anywhere in `node` that is not a local `#` fragment."""
    if isinstance(node, dict):
        return any((k in ("$ref", "$dynamicRef") and not (isinstance(v, str) and v.startswith("#"))) or _remote(v)
                   for k, v in node.items())
    return isinstance(node, list) and any(map(_remote, node))


def _template(inputs: PlatformInputs, schema_id: str) -> tuple[str, Json]:
    providers = sorted(name for name, pack in inputs.catalogue.packs.items() if schema_id in pack.schema_ids)
    shown_id = shown(inputs, "schema", schema_id)
    if not providers:
        for pack, pin in inputs.ctx.plan.pins.skills:            # a pinned pack that left or changed may have held it (N4)
            live = inputs.catalogue.packs.get(pack)
            if live is None or live.digest != pin:
                raise StepKindUnavailable(f"pack_changed:{pack}")
        reason = "schema_unpinned" if schema_id in inputs.catalogue.schema_ids else "schema_unknown"
        raise CheckError(f"no pinned pack provides the schema {shown_id}", reason, schema=schema_id)
    if len(providers) > 1:
        raise CheckError(f"more than one pack provides the schema {shown_id}", "schema_ambiguous", schema=schema_id,
                         packs=providers)
    pack = pinned_pack(inputs, providers[0])
    text = pack.templates.get(schema_id)
    if text is None:
        raise CheckError(f"the pack {providers[0]} kept no template for {shown_id}", "template_missing", schema=schema_id)
    try:
        template = strict_json(text.encode("utf-8"))
    except (ValueError, RecursionError):
        raise CheckError(f"the template of {shown_id} is not strict JSON", "template_not_strict_json", schema=schema_id) from None
    if _remote(template):
        raise CheckError(f"the template of {shown_id} has a $ref that is not local", "non_local_ref", schema=schema_id)
    return providers[0], template


def _pointer(path: Any) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path) or "the root"


def _found(instance: Any) -> Json:
    if isinstance(instance, dict | list):
        return {"sha256": hashlib.sha256(jcs(instance)).hexdigest()}
    return instance


@platform("schema.json")
async def schema_json(inputs: PlatformInputs) -> CheckResult:
    output, schema_id = inputs.args.get("output"), inputs.args.get("schema")
    if not isinstance(output, str) or not isinstance(schema_id, str):
        raise CheckError("args.output and args.schema must name an output and a schema", "bad_args")
    entry = next((o for o in inputs.outputs if o.name == output), None)
    if entry is None:
        raise CheckError(f"output {shown(inputs, 'output', output)} was not written", "output_missing", output=output)
    pack, template = _template(inputs, schema_id)
    instance = await output_json(inputs, entry)
    try:
        Draft202012Validator.check_schema(template)
        errors = sorted(Draft202012Validator(template, registry=Registry()).iter_errors(instance),
                        key=lambda e: (jcs(list(e.absolute_path)), e.validator, e.message))
    except SchemaError:
        raise CheckError(f"the template of {shown(inputs, 'schema', schema_id)} is not a valid JSON Schema", "schema_error",
                         schema=schema_id, pack=pack) from None
    except Unresolvable:
        raise CheckError(f"the template of {shown(inputs, 'schema', schema_id)} has a $ref that does not resolve",
                         "unresolvable", schema=schema_id, pack=pack) from None
    out_name, schema_name = shown(inputs, "output", output), shown(inputs, "schema", schema_id)
    if not errors:
        return result("schema.json", "pass", f"output {out_name} matches {schema_name}")
    listed = ", ".join(f"{e.validator} at {_pointer(e.absolute_schema_path)}" for e in errors)
    return result("schema.json", "fail", f"{len(errors)} schema errors: {listed}", schema=schema_id, pack=pack, output=output,
                  count=len(errors), errors=[{"path": list(e.absolute_path), "keyword": e.validator,
                                              "schema_path": list(e.absolute_schema_path), "found": _found(e.instance)}
                                             for e in errors[:_ERRORS_KEPT]])


# --- schema.method_choice_within_options (ruling 17) ----------------------------------------------------------------------------


def _table_pack(plan: PlanRevision, key: str) -> str:
    """The pack of a pinned table the live catalogue lost: the one a `tables.evaluate` step of the plan reads it from (else the
    key stands in for it)."""
    for s in plan.steps:
        path = s.args.get("table") if s.kind == "tool" and s.tool == "tables.evaluate" else None
        if isinstance(path, str) and path.startswith("skills/") and path.endswith(f"/tables/{key}"):
            return path.split("/")[1]
    return key


def _pinned_table(inputs: PlatformInputs, key: str, pin: str) -> DecisionTable:
    live = inputs.catalogue.tables.get(key)
    if live is None or live.digest != pin:
        raise StepKindUnavailable(f"pack_changed:{live.pack if live is not None else _table_pack(inputs.ctx.plan, key)}")
    return live


def _options(row: dict[str, str]) -> list[str]:
    try:
        cell = parse_cell(row.get("out.options", "*"))
    except TableError:
        return []
    return [str(v) for v in cell.value] if cell.kind == "in" else []


async def _platform_inputs(inputs: PlatformInputs) -> list[MethodChoice]:
    """The step's inputs a `tables.evaluate` step produced, as records (read bounded and strict)."""
    bound, out = resolve_inputs(inputs.ctx), []
    for b in inputs.ctx.step.inputs:
        step = producer(inputs.ctx.plan, b)
        if step is None or step.kind != "tool" or step.tool != "tables.evaluate" or b.source not in bound:
            continue
        data = await read(inputs, bound[b.source].sha256, input=b.name)
        try:
            out.append(MethodChoice.model_validate(strict_json(data)))
        except (ValueError, RecursionError):
            raise CheckError(f"input {b.name} is not a method record", "input_not_a_method_choice", input=b.name) from None
    return out


@platform("schema.method_choice_within_options")
async def method_choice_within_options(inputs: PlatformInputs) -> CheckResult:
    written = [(name, entry) for name, entry in declared(inputs, "method_choice.json") if entry is not None]
    if not written:
        raise CheckError("the step wrote no method_choice.json output", "no_output")
    platform_inputs = await _platform_inputs(inputs)
    pins = dict(inputs.ctx.plan.pins.tables)
    problems: list[Json] = []
    items: list[str] = []
    for name, entry in written:
        value = await output_json(inputs, entry)
        try:
            record = MethodChoice.model_validate(value)
        except ValueError:
            raise CheckError(f"output {name}: not a method record", "not_a_method_choice", output=name) from None
        pin = pins.get(record.table)
        if pin is None:
            raise CheckError(f"output {name}: its table is not pinned by the plan", "table_unpinned", output=name,
                             table=record.table)
        if record.digest != pin:
            raise CheckError(f"output {name}: its digest is not the plan's pin", "digest_not_pinned", output=name,
                             digest=record.digest, pin=pin)
        table = _pinned_table(inputs, record.table, pin)
        row = next((r for r in table.rows if r.get("rule_id") == record.rule_id), None)
        if row is None:
            problems.append({"output": name, "rule": "rule_id_not_a_row", "rule_id": record.rule_id})
            items.append(f"output {name}: rule_id {json.dumps(record.rule_id)} is not a row of {record.table}")
        elif record.chosen is not None and record.chosen not in (options := _options(row)):
            problems.append({"output": name, "rule": "chosen_not_an_option", "rule_id": record.rule_id, "chosen": record.chosen,
                             "options": options})
            items.append(f"output {name}: chosen {json.dumps(record.chosen)} is not an option of row {record.rule_id}")
        same = [r for r in platform_inputs if r.choice_id == record.choice_id]
        source = platform_inputs[0] if len(platform_inputs) == 1 else same[0] if same else None
        if platform_inputs:
            a = record.model_dump(mode="json")
            fields = ["choice_id"] if source is None else [
                f for f in _TIE_FIELDS if jcs(a[f]) != jcs(source.model_dump(mode="json")[f])]
            if fields:
                problems.append({"output": name, "rule": "differs_from_input", "fields": fields})
                items.append(f"output {name}: differs from its tables.evaluate input in {', '.join(fields)}")
    if not problems:
        return result("schema.method_choice_within_options", "pass", "every method record keeps its pinned row's options")
    return result("schema.method_choice_within_options", "fail", "; ".join(items), problems=problems)


# --- schema.scheme_matches_choice (Revisions 3 and 4) ---------------------------------------------------------------------------


@platform("schema.scheme_matches_choice")
async def scheme_matches_choice(inputs: PlatformInputs) -> CheckResult:
    output = inputs.args.get("output")
    if not isinstance(output, str):
        raise CheckError("args.output must name a spec.json output", "bad_args", argument="output")
    record, path, _ = await platform_record(inputs, "choice")
    if path:
        raise CheckError("args.choice must be the record, not a path into it", "bad_args", argument="choice")
    selected, target = record.selected.get("scheme"), None
    if selected is None:
        raise CheckError("args.choice has no selected.scheme", "no_scheme", rule_id=record.rule_id)
    expected = selected
    if selected in COMPOUND_SCHEMES:
        task = record.inputs.get("task")
        target = task.get("target_type") if isinstance(task, dict) else None
        if not isinstance(target, str):
            raise CheckError(f"args.choice: {selected} needs inputs.task.target_type", "no_target_type", rule_id=record.rule_id)
        expected = COMPOUND_SCHEMES[selected][0 if target in _CLASSIFICATION else 1]
    entry = next((o for o in inputs.outputs if o.name == output), None)
    if entry is None:
        raise CheckError(f"output {shown(inputs, 'output', output)} was not written", "output_missing", output=output)
    spec = await output_json(inputs, entry)
    found = spec.get("scheme") if isinstance(spec, dict) else None
    out_name = shown(inputs, "output", output)
    if found == expected:
        return result("schema.scheme_matches_choice", "pass", f"output {out_name}: scheme {expected} is the choice's")
    return result("schema.scheme_matches_choice", "fail",
                  f"output {out_name}: scheme {json.dumps(found)} is not {expected} (row {record.rule_id})",
                  output=output, rule_id=record.rule_id, selected=selected, target_type=target, expected=expected, found=found)
