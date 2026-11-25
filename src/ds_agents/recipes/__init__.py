"""The Recipe Book: the owner-facing recipes and their loader (docs/contracts/M5b.md section 9.1; docs/RECIPE_BOOK.md section 2).

Contract:
- A recipe is `recipes/<area>/<id>.md` below the content root (the folder that holds `cookbooks/`): YAML front matter, then a
  body with RECIPE_BOOK's five `##` sections (`SECTIONS`), in that order, each non-empty, and no other `##` heading.
- `Recipe` is the front matter field for field (`contracts/schemas/recipe.v1.json`), closed: `slots` are `Slot`s whose `type`
  is `attachment | text | enum | date_range | number`; an enum slot has a non-empty `values` without repeats, no other slot has
  `values`. `example` and `default` are JSON values passed to the cookbook as its params' values; null is no value (the JSON
  form writes both keys), so the JSON round trip keeps a recipe's meaning. A non-null example or default of an enum slot is one
  of its `values`; of a number slot, a number (not a bool).
  `typical.label` is always `rough` (until M8 refreshes `typical` from history); `visual.studio_clip` is null in M5.
- `load_recipes(root)` reads every file below `root/recipes` in sorted order and returns a `RecipeBook`: the recipes that
  loaded, and one `RecipeIssue` per problem of a file that did not, with codes `recipe_invalid` (front matter: YAML, the subset
  of `plan.content`, the model), `recipe_sections` and `recipe_path` (not `recipes/<area>/<id>.md` with a lower-case `.md` on
  every platform, a link, or an id repeated in another file: every file with that id is left out). It is never silently
  partial; a missing `recipes` folder raises `FileNotFoundError`. It does not read the catalogue: `ds_agents.recipes.check`
  checks recipes against cookbooks.
- Recipes are content, never code: nothing here runs or imports what a recipe names.

Reads files only; no clock, no network."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from ds_agents.plan.content import ContentError, describe, normalise_text, parse_yaml
from ds_agents.plan.cookbooks import front_matter_end, refuse_links
from ds_agents.plan.ir import CookbookIdStr, Frozen, Json, NameStr

__all__ = ["SECTIONS", "LoadedRecipe", "Recipe", "RecipeBook", "RecipeIssue", "Slot", "Typical", "Visual", "load_recipes"]

SECTIONS = ("When to use it", "How to phrase it (good and bad examples)", "What the crew will ask you",
            "What you get, and how to read it", "Pitfalls")

Text = Annotated[str, Field(min_length=1)]


class Slot(Frozen):
    type: Literal["attachment", "text", "enum", "date_range", "number"]
    required: bool = False
    example: Json = None                    # null is no value: the JSON form writes the key either way
    default: Json = None
    values: Annotated[tuple[Json, ...], Field(min_length=1)] | None = None     # enum only, and required for enum

    @model_validator(mode="after")
    def _values(self) -> Slot:
        if (self.type == "enum") != (self.values is not None):
            raise ValueError("`values` is required for an enum slot and only allowed there")
        given = [v for v in (self.example, self.default) if v is not None]
        if self.values is not None:
            keys = [json.dumps(v, sort_keys=True) for v in self.values]        # type-strict: true is not 1
            if len(set(keys)) != len(keys):
                raise ValueError("an enum slot's `values` repeat")
            if any(json.dumps(v, sort_keys=True) not in keys for v in given):
                raise ValueError("an enum slot's example and default are among its `values`")
        if self.type == "number" and any(isinstance(v, bool) or not isinstance(v, int | float) for v in given):
            raise ValueError("a number slot's example and default are numbers")
        return self


class Typical(Frozen):
    eta: Text
    cost_usd: Text
    gates: tuple[Text, ...] = ()
    label: Literal["rough"] = "rough"       # section 9.1: labelled rough by the validator until M8 refreshes it


class Visual(Frozen):                       # filled in the visual phase (RECIPE_BOOK section 5)
    studio_clip: None = None
    dag: Literal["auto"] | None = None
    samples: tuple[Text, ...] = ()


class Recipe(Frozen):
    id: NameStr
    title: Text
    cookbook: CookbookIdStr
    tier: Literal["T1", "T2", "T3"]
    fit: Literal["great", "with_care", "not_a_fit"]
    good_for: tuple[Text, ...]
    not_for: tuple[Text, ...]
    attach: tuple[Text, ...]
    template: Text
    slots: dict[NameStr, Slot]
    you_get: tuple[Text, ...]
    typical: Typical
    example_request: Text
    visual: Visual | None = None


@dataclass(frozen=True)
class LoadedRecipe:
    area: str                               # the folder: recipes/<area>/<id>.md (Recipe has no area field)
    path: str                               # "recipes/<area>/<id>.md", POSIX, relative to the content root
    recipe: Recipe
    body: str                               # the Markdown after the front matter


@dataclass(frozen=True)
class RecipeIssue:
    path: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.code} {self.message}"


@dataclass(frozen=True)
class RecipeBook:
    recipes: tuple[LoadedRecipe, ...]       # sorted by path
    issues: tuple[RecipeIssue, ...]         # every file that did not load, by path


_HEADING = re.compile(r"^## (.+?)\s*$", re.MULTILINE)


def _sections(body: str) -> str | None:
    """Why the body does not hold exactly SECTIONS, in order, each non-empty; None when it does."""
    found = list(_HEADING.finditer(body))
    names = tuple(m.group(1) for m in found)
    if names != SECTIONS:
        return f"the `##` sections must be exactly {list(SECTIONS)}, in that order; found {list(names)}"
    ends = [m.start() for m in found[1:]] + [len(body)]
    empty = [m.group(1) for m, end in zip(found, ends, strict=True) if not body[m.end():end].strip()]
    return f"empty sections: {empty}" if empty else None


def _load(path: Path, root: Path, rel: str) -> LoadedRecipe | RecipeIssue:
    parts = rel.split("/")
    if len(parts) != 3:
        return RecipeIssue(rel, "recipe_path", "a recipe is recipes/<area>/<id>.md")
    try:
        refuse_links(root, rel)
        lines = normalise_text(path.read_bytes(), path=rel, require_nfc=True).split("\n")
        close = front_matter_end(lines, rel)
        data, _ = parse_yaml("\n".join(lines[1:close]), path=rel, first_line=2)
    except ContentError as error:
        return RecipeIssue(rel, "recipe_invalid", "; ".join(describe(i) for i in error.issues))
    try:
        recipe = Recipe.model_validate(data)
    except ValidationError as error:
        problems = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors(include_url=False)]
        return RecipeIssue(rel, "recipe_invalid", "; ".join(problems))
    if parts[2] != f"{recipe.id}.md":
        return RecipeIssue(rel, "recipe_path", f"the file of recipe {recipe.id!r} is recipes/{parts[1]}/{recipe.id}.md")
    body = "\n".join(lines[close + 1:])
    problem = _sections(body)
    if problem:
        return RecipeIssue(rel, "recipe_sections", problem)
    return LoadedRecipe(area=parts[1], path=rel, recipe=recipe, body=body)


def load_recipes(root: Path) -> RecipeBook:
    """Every recipe below `root/recipes`, and the issues of those that did not load (see the module contract)."""
    folder = root / "recipes"
    if not folder.is_dir():
        raise FileNotFoundError(f"no recipes folder at {folder.as_posix()}")
    loaded: list[LoadedRecipe] = []
    issues: list[RecipeIssue] = []
    for path in sorted(p for p in folder.rglob("*") if not p.is_dir()):
        rel = path.relative_to(root).as_posix()
        result = (_load(path, root, rel) if rel.endswith(".md")
                  else RecipeIssue(rel, "recipe_path", "a recipe is recipes/<area>/<id>.md"))
        (loaded if isinstance(result, LoadedRecipe) else issues).append(result)
    repeated = {i for i, n in Counter(r.recipe.id for r in loaded).items() if n > 1}
    issues += [RecipeIssue(r.path, "recipe_path", f"recipe id {r.recipe.id!r} is used by more than one file")
               for r in loaded if r.recipe.id in repeated]
    return RecipeBook(recipes=tuple(r for r in loaded if r.recipe.id not in repeated),
                      issues=tuple(sorted(issues, key=lambda i: (i.path, i.code, i.message))))
