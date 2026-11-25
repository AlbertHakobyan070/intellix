"""The Recipe Book routes (docs/contracts/M7.md sections 3.2 and 10; M7-12; section 32.11's UX-8).

Contract:
- The book is M5-9's `ds_agents.recipes.load_recipes` over the content root the api mounts (`paths().cookbooks.parent`, the
  folder that holds `cookbooks/` and `recipes/`, section 8.1), read in a worker thread on every request (a few small files).
  No `recipes` folder is 503 `unavailable` "the recipe book is not mounted"; a book with any `RecipeIssue` is 503
  `unavailable` naming how many files did not load (each issue's path and code go to the log), never a partial list.
- `GET /api/recipes?area=&fit=&q=&data_kind=` -> `RecipeList`, in the loader's order (by path) unless `data_kind` is given.
  `area` is the recipe's folder (`recipes/<area>/<id>.md`); `fit` its fit; `q` a case-folded substring of `title`, any
  `good_for` entry or `example_request`. `data_kind` K (UX-8) keeps the recipes whose cookbook's `match.data_kinds` holds a
  kind k with k == K or k under K (`k.startswith(K + ".")`: `tabular` finds `tabular.events`; the lead's note of 2026-11-26;
  the console sends `tabular` for a `dataset.tabular` or `table.parquet` file), leaves `not_a_fit` out, and orders
  `great`, then `with_care`, then by id; it reads the mounted catalogue as the cookbook routes do (503 when it does not
  load), and a recipe whose cookbook is not in it is left out. A query field that breaks its pattern is 400 naming it.
- `GET /api/recipes/{id}` -> `RecipeView`: the entry and the body's five sections through `render.render_markdown`. An id
  that is not `NAME` or not in the book is 404 `not_found`.
- `RecipeEntry.recipe` is `Recipe.model_dump(mode="json")`, so it validates against M5-9's `Recipe`. Reads files only: no
  statement, no command, no model call.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated, Literal

from aiohttp import web
from pydantic import Field

from ds_agents.api.models import RecipeEntry, RecipeList, RecipeView
from ds_agents.api.render import render_markdown
from ds_agents.api.routes import core
from ds_agents.api.routes.catalogue import _catalogue
from ds_agents.api.server import ApiFailure
from ds_agents.config import paths
from ds_agents.plan.ir import NAME, Frozen
from ds_agents.recipes import LoadedRecipe, load_recipes

__all__ = ["routes"]

log = logging.getLogger("ds_agents.api")
routes = web.RouteTableDef()

_ID = re.compile(NAME)
_FIT_ORDER = {"great": 0, "with_care": 1}


class _ListQuery(Frozen):
    area: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)] | None = None
    fit: Literal["great", "with_care", "not_a_fit"] | None = None
    q: Annotated[str, Field(max_length=200)] | None = None
    data_kind: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", max_length=64)] | None = None


async def _book() -> tuple[LoadedRecipe, ...]:
    try:
        book = await asyncio.to_thread(load_recipes, paths().cookbooks.parent)
    except FileNotFoundError:
        raise ApiFailure("unavailable", "the recipe book is not mounted") from None
    if book.issues:
        log.warning("the recipe book does not load: %s", "; ".join(f"{i.path} {i.code}" for i in book.issues))
        n = len(book.issues)
        raise ApiFailure("unavailable", f"the recipe book does not load: {n} file{'' if n == 1 else 's'} with "
                                        f"{'an issue' if n == 1 else 'issues'}")
    return book.recipes


def _entry(loaded: LoadedRecipe) -> RecipeEntry:
    return RecipeEntry(area=loaded.area, recipe=loaded.recipe.model_dump(mode="json"))


def _matches(loaded: LoadedRecipe, query: _ListQuery) -> bool:
    recipe = loaded.recipe
    if query.area is not None and loaded.area != query.area or query.fit is not None and recipe.fit != query.fit:
        return False
    if query.q is None:
        return True
    needle = query.q.casefold()
    return any(needle in text.casefold() for text in (recipe.title, *recipe.good_for, recipe.example_request))


@routes.get("/api/recipes")
async def recipe_list(request: web.Request) -> web.Response:
    query = core._query(request, _ListQuery)
    found = [r for r in await _book() if _matches(r, query)]
    if query.data_kind is not None:                                      # UX-8: what can I do with this file?
        cookbooks = (await _catalogue()).cookbooks
        found = sorted((r for r in found if r.recipe.fit != "not_a_fit" and r.recipe.cookbook in cookbooks
                        and any(k == query.data_kind or k.startswith(query.data_kind + ".")
                                for k in cookbooks[r.recipe.cookbook].spec.match.data_kinds)),
                       key=lambda r: (_FIT_ORDER[r.recipe.fit], r.recipe.id))
    return core._json(RecipeList(recipes=tuple(map(_entry, found))))


@routes.get("/api/recipes/{id}")
async def recipe(request: web.Request) -> web.Response:
    rid = core._path_id(request, "id", _ID, "recipe", max_length=64)
    core._query(request, core._NoQuery)
    loaded = next((r for r in await _book() if r.recipe.id == rid), None)
    if loaded is None:
        raise core._not_found("recipe")
    body_html = await asyncio.to_thread(render_markdown, loaded.body)
    return core._json(RecipeView(area=loaded.area, recipe=loaded.recipe.model_dump(mode="json"), body_html=body_html))
