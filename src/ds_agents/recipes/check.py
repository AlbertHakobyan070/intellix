"""``python -m ds_agents.recipes.check [--live]``: the Recipe Book's checks (docs/contracts/M5b.md section 9.2; M5b-D10).

Contract:
- `check_recipes(book, catalogue, *, profile=None, root=None)` is the hermetic half (no model, no network,
  no database), one `RecipeIssue` per
  failed rule, by recipe:
  - `template_slot_undefined`: a `{name}` of `template` is not a slot;
  - `cookbook_unknown`: `cookbook` is not in the catalogue (a cookbook file with load issues is left out of it);
    `cookbook_not_stable`: the cookbook is `draft` or `deprecated` (a dangling recipe); the cookbook rules stop there;
  - `tier_below_min`: `tier` is below the cookbook's `tier_min`;
  - `slot_not_a_param`: a slot that is not of type `attachment` is not a cookbook param name;
  - `slot_mismatch`: a slot cannot hold its param's type (`text` holds `string`, `column_ref`, `column_list`; `number` holds
    `int`, `float`; `date_range` holds `date`; `enum` holds `enum`, `bool`), or an enum slot offers a value its param refuses
    (a value outside the param's `values`, or not a JSON bool for a bool param);
  - `required_param_without_slot`: a `required: true` cookbook param has no slot;
  - `example_does_not_compile`: `plan.compiler.compile_plan` with `PlannerSelection(tier, [cookbook with the slots' values])`
    gives neither `Compiled` nor `NeedsChoice`. A slot's value is its `example`, else its `default`; a slot with neither (null is
    no value), and an attachment slot, give none. Every `requires` input is given, as a placeholder; the policy and the offline
    engines snapshot are `dsa cookbook test`'s (`cli_cookbook`), with no profile (Revision 4). A `NeedsChoice` is compiled
    again with each tie taken at its first option, for the next rule;
  - `table_no_row`: a compiled `tables.evaluate` step of the cookbook whose inputs read the profile step's output (`$profile`)
    gives no row on the fixture profile by section 8.3 (b)'s rule (lead ruling 2026-11-30, C1: an explicit `profile` argument
    is used for every recipe; otherwise `fixture_profile(root, cookbook)` is the cookbook's own
    `contracts/golden/data_profile.<cookbook>.json` when that file exists, else the shared `data_profile.v1.json`):
    its inputs resolved by `cli_cookbook`'s pure-half resolver, then `plan.tables.evaluate_table`; a reference with no value
    fails as no row;
  - `example_routes_elsewhere`: the deterministic T1 candidate path (`agents.intake.rules_classification` with one attachment
    per attachment slot, then `t1_candidates`, the degraded classify's route) does not put `cookbook` first. It checks the
    cookbook only: the rules' tier is not the model's (they give T1 to any request with a file, and T0 to a formula without
    one), so the tier is checked live (R1, M5b-D10). Only a `tier_min` T1 cookbook has T1 candidates; others are routed live.
- `live_check(book, catalogue, *, classify, draft)` is R1: each `example_request` through `classify` (the real
  `intake.classify` in `live_calls`) must give the recipe's `tier` (`live_tier`); at T1 its first `t1_candidates` entry, at T2 or
  T3 the first cookbook of `draft` (the real `plan.draft`) must be the recipe's (`live_cookbook`). An `llm.EngineError` is
  `live_error` with its type and scrubbed message, never a rules fallback.
- `main` prints each issue as `<path>: <code> <message>`, then `<n> recipes, <m> issues`; exit 0 without issues, else 1.
  `--live` resolves the active engines profile (`engines.registry.active_snapshot`) and runs `live_check` too. A missing
  `recipes` folder raises.

Recipes are content: nothing here runs a recipe or imports what it names."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import ds_agents
from ds_agents import cli_cookbook as pure
from ds_agents.agents.intake import rules_classification, t1_candidates
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, NeedsChoice, compile_plan
from ds_agents.plan.content import sha256_hex
from ds_agents.plan.cookbooks import ParamSpec
from ds_agents.plan.ir import PlanRevision, RunInput
from ds_agents.plan.selection import Classification, CookbookSelection, PlannerSelection
from ds_agents.plan.tables import TableError, evaluate_table, resolved
from ds_agents.redact import scrub_text
from ds_agents.tools.builtin import drop_null_literals

from . import LoadedRecipe, Recipe, RecipeBook, RecipeIssue, Slot, load_recipes

__all__ = ["Classify", "Draft", "check_recipes", "fixture_profile", "live_calls", "live_check", "main"]

Classify = Callable[[str, int], Awaitable[Classification]]
Draft = Callable[[str, Classification], Awaitable[PlannerSelection]]

_TIER = {"T1": 1, "T2": 2, "T3": 3}
_FITS = {"text": {"string", "column_ref", "column_list"}, "number": {"int", "float"}, "date_range": {"date"},
         "enum": {"enum", "bool"}}                  # the param types a slot type can hold (`slot_mismatch`)
_SLOT_REF = re.compile(r"\{([^{}]*)\}")
_OWNER_GATE = "owner:gate_" + "0" * 26              # a tie taken at its first option, as an owner would (never journaled)


def fixture_profile(root: Path, cookbook: str | None = None) -> dict[str, Any]:
    """The fixture profile of the table rule: the cookbook's own `data_profile.<cookbook>.json` golden when it exists, else the
    shared `data_profile.v1` golden."""
    golden = root / "contracts" / "golden"
    own = golden / f"data_profile.{cookbook}.json"
    path = own if cookbook is not None and own.is_file() else golden / "data_profile.v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _values(recipe: Recipe) -> dict[str, Any]:
    return {name: slot.example if slot.example is not None else slot.default
            for name, slot in recipe.slots.items()
            if slot.type != "attachment" and (slot.example is not None or slot.default is not None)}


def _mismatch(slot: Slot, param: ParamSpec) -> bool:
    if param.type not in _FITS[slot.type]:
        return True
    if slot.type != "enum":
        return False
    if param.type == "bool":
        return not all(isinstance(v, bool) for v in slot.values)
    return not all(isinstance(v, str) and v in param.values for v in slot.values)


def _compile(recipe: Recipe, catalogue: Catalogue, context: Any, snapshot: EnginesSnapshot) -> PlanRevision | str:
    """The compiled plan, or why the recipe's values do not compile."""
    spec = catalogue.cookbooks[recipe.cookbook].spec
    inputs = tuple(RunInput(name=r.name, kind=r.kind, sha256=sha256_hex(r.name.encode()),
                            alias=f"art://{pure.PROJECT}/{pure.RUN_ID}/_run/{r.name}") for r in spec.requires)
    request = CompileRequest(
        run_id=pure.RUN_ID, project=pure.PROJECT, goal=recipe.example_request, data_policy="local_only",
        selection=PlannerSelection(tier=recipe.tier, cookbooks=(CookbookSelection(id=recipe.cookbook, params=_values(recipe)),),
                                   rationale=f"recipe:{recipe.id}"),
        inputs=inputs, images={"ds-py": pure.IMAGE}, engines=snapshot)
    result = compile_plan(request, catalogue, context)
    if isinstance(result, NeedsChoice):
        choices = tuple(resolved(c, chosen=c.options[0], decided_by="owner", rationale=_OWNER_GATE) for c in result.choices)
        result = compile_plan(request.model_copy(update={"choices": choices}), catalogue, context)
    if isinstance(result, Compiled):
        return result.plan
    if result.status == "needs_answers":
        return "needs answers for " + ", ".join(f"{q.cookbook}.{q.param}" for q in result.questions)
    return f"{result.status}: " + "; ".join(f"{v.code} {v.message}" for v in getattr(result, "violations", ()))


def _table_problems(plan: PlanRevision, cookbook: str, catalogue: Catalogue, profile: Mapping[str, Any]) -> list[str]:
    step = pure._profile_step(plan, cookbook)
    problems = []
    for s in plan.steps:
        if s.tool != "tables.evaluate" or not s.id.startswith(cookbook + "."):
            continue
        inputs = drop_null_literals(s.args.get("inputs", {}))
        if step is None or f'"$steps.{step.id}.' not in json.dumps(inputs):
            continue                                    # no $profile read: compile stage 4 evaluated it
        try:
            evaluate_table(catalogue.tables[s.args["table"]], pure._resolve(inputs, profile, step, s.id))
        except (pure.ReferenceMissing, pure.CookbookTestError, TableError) as error:
            problems.append(f"{s.id}: {error}")
    return problems


def _check_one(loaded: LoadedRecipe, catalogue: Catalogue, context: Any, snapshot: EnginesSnapshot,
               profile: Mapping[str, Any]) -> list[RecipeIssue]:
    recipe, issues = loaded.recipe, []

    def add(code: str, message: str) -> None:
        issues.append(RecipeIssue(loaded.path, code, message))

    undefined = sorted(set(_SLOT_REF.findall(recipe.template)) - set(recipe.slots))
    if undefined:
        add("template_slot_undefined", f"template names {undefined}, which are not slots")
    cookbook = catalogue.cookbooks.get(recipe.cookbook)
    if cookbook is None:
        add("cookbook_unknown", f"{recipe.cookbook} is not in the catalogue")
        return issues
    spec = cookbook.spec
    if spec.status != "stable":
        add("cookbook_not_stable", f"{recipe.cookbook} is {spec.status}: a recipe names stable cookbooks only")
        return issues
    if _TIER[recipe.tier] < _TIER[spec.tier_min]:
        add("tier_below_min", f"tier {recipe.tier} is below {recipe.cookbook}'s tier_min {spec.tier_min}")
    strays = sorted(n for n, s in recipe.slots.items() if s.type != "attachment" and n not in spec.params)
    if strays:
        add("slot_not_a_param", f"slots {strays} are not params of {recipe.cookbook} (nor attachments)")
    wrong = sorted(f"{n} ({s.type} -> {spec.params[n].type})" for n, s in recipe.slots.items()
                   if s.type != "attachment" and n in spec.params and _mismatch(s, spec.params[n]))
    if wrong:
        add("slot_mismatch", f"slots {wrong} cannot hold their param's type or offer values it refuses")
    missing = sorted(n for n, p in spec.params.items() if p.required and n not in recipe.slots)
    if missing:
        add("required_param_without_slot", f"required params {missing} of {recipe.cookbook} have no slot")
    plan = _compile(recipe, catalogue, context, snapshot)
    if isinstance(plan, str):
        add("example_does_not_compile", plan)
    else:
        for problem in _table_problems(plan, recipe.cookbook, catalogue, profile):
            add("table_no_row", f"{problem} (on the fixture profile)")
    if spec.tier_min == "T1":           # ponytail: only T1 cookbooks have T1 candidates; a T2-only cookbook is routed live (R1)
        attachments = sum(s.type == "attachment" for s in recipe.slots.values())
        first = t1_candidates(rules_classification(recipe.example_request, attachments, catalogue), catalogue)[:1]
        if first != (recipe.cookbook,):
            add("example_routes_elsewhere", f"the deterministic T1 candidate path picks {first[0] if first else 'nothing'}")
    return issues


def check_recipes(book: RecipeBook, catalogue: Catalogue, *, profile: Mapping[str, Any] | None = None,
                  root: Path | None = None) -> list[RecipeIssue]:
    """Section 9.2's hermetic rules over every loaded recipe (the module contract). An explicit `profile` serves every recipe;
    without one, `root` is needed and each recipe gets `fixture_profile(root, its cookbook)`."""
    if profile is None and root is None:
        raise ValueError("check_recipes needs a profile or a root")
    context = pure._context()
    snapshot = pure._snapshot(context)
    return [issue for loaded in book.recipes
            for issue in _check_one(loaded, catalogue, context, snapshot,
                                    profile if profile is not None else fixture_profile(root, loaded.recipe.cookbook))]


async def live_check(book: RecipeBook, catalogue: Catalogue, *, classify: Classify, draft: Draft) -> list[RecipeIssue]:
    """R1 over every loaded recipe (the module contract)."""
    from ds_agents import llm

    issues = []
    for loaded in book.recipes:
        recipe = loaded.recipe
        attachments = sum(s.type == "attachment" for s in recipe.slots.values())
        try:
            classification = await classify(recipe.example_request, attachments)
            if classification.tier != recipe.tier:
                issues.append(RecipeIssue(loaded.path, "live_tier", f"classified {classification.tier}, not {recipe.tier}"))
                continue
            if recipe.tier == "T1":
                first = t1_candidates(classification, catalogue)[:1]
            else:
                first = tuple(c.id for c in (await draft(recipe.example_request, classification)).cookbooks[:1])
        except llm.EngineError as error:
            issues.append(RecipeIssue(loaded.path, "live_error", f"{type(error).__name__}: {scrub_text(str(error))[:300]}"))
            continue
        if first != (recipe.cookbook,):
            issues.append(RecipeIssue(loaded.path, "live_cookbook", f"routed to {first[0] if first else 'nothing'}"))
    return issues


def live_calls(catalogue: Catalogue, engines: EnginesSnapshot) -> tuple[Classify, Draft]:
    """The real `intake.classify` and `plan.draft` calls, with the messages intake and the planner send (no file parts: an
    example carries no file). Each is one `llm.acomplete`; nothing is journaled or charged to a run."""
    from ds_agents import llm
    from ds_agents.agents import intake, planner
    from ds_agents.engine.runtime import _neutral

    charters = Path(intake.__file__).parent / "charters"

    def body(result: Any) -> dict[str, Any]:
        return result.parsed if isinstance(result.parsed, dict) else json.loads(result.text)

    async def classify(text: str, attachments: int) -> Classification:
        system = (charters / "intake.md").read_text(encoding="utf-8") + "\n" + intake.t1_catalogue_block(catalogue)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
        result = await llm.acomplete("intake.classify", messages, engines=engines, data_policy="cloud_ok",
                                     validate=intake._classification_json)
        return intake._from_model(body(result), text, attachments)

    async def draft(text: str, classification: Classification) -> PlannerSelection:
        enumerated, other = planner._message_fields(classification, catalogue)
        parts = (("request", "owner", scrub_text(text)), ("classification", "llm", other))
        wrapped = [f'<data source="{source}" provenance="{provenance}" sha256="{sha256_hex(part.encode())}">\n'
                   f"{_neutral(part)}\n</data>" for source, provenance, part in parts]
        user = scrub_text("\n\n".join([planner.DRAFT_INSTRUCTIONS + "\n" + enumerated, *wrapped]))
        messages = [{"role": "system", "content": planner._system(planner._charter(charters), catalogue)},
                    {"role": "user", "content": user}]
        result = await llm.acomplete("plan.draft", messages, engines=engines, data_policy="cloud_ok", skip_grounding=True,
                                     validate=planner._selection_hook(catalogue, frozenset({"T2"})),
                                     max_tokens=planner.PLAN_MAX_TOKENS)
        return PlannerSelection.model_validate(body(result))

    return classify, draft


async def _live(book: RecipeBook, catalogue: Catalogue) -> list[RecipeIssue]:
    from ds_agents.engines import registry

    classify, draft = live_calls(catalogue, await registry.active_snapshot())
    return await live_check(book, catalogue, classify=classify, draft=draft)


def main(argv: list[str] | None = None, *, root: Path | None = None, catalogue: Catalogue | None = None,
         profile: Mapping[str, Any] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ds_agents.recipes.check", description="Check the Recipe Book (M5b 9.2).")
    parser.add_argument("--live", action="store_true", help="also classify each example on the configured engines (R1)")
    args = parser.parse_args(argv)
    root = root or Path(ds_agents.__file__).resolve().parents[2]          # the checkout (src/ds_agents/__init__.py)
    book = load_recipes(root)
    catalogue = catalogue if catalogue is not None else load_catalogue(root)
    issues = [*book.issues, *check_recipes(book, catalogue, profile=profile, root=root)]
    if args.live:
        issues += asyncio.run(_live(book, catalogue))
    for issue in issues:
        print(issue)
    print(f"{len(book.recipes)} recipes, {len(issues)} issues" + (" (hermetic and live)" if args.live else " (hermetic)"))
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
