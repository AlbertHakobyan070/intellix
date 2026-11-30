"""The Recipe Book routes (docs/contracts/M7.md sections 3.2, 10 and 32.11's UX-8; M7-12's acceptance).

`GET /api/recipes?area=&fit=&q=&data_kind=` and `GET /api/recipes/{id}` over M5-9's loader (`ds_agents.recipes.load_recipes`)
on the content root the api mounts (`paths().cookbooks.parent`: the repo's own `recipes/` and `cookbooks/`, through
test_routes_core's `catalogue` fixture, the container view). A test that needs other fits or ids patches the route's
`load_recipes` with a book built from the real recipes. Hermetic: no statement but the session check, no model call."""
from __future__ import annotations

import dataclasses
import logging

import pytest

from ds_agents.api.models import RecipeList, RecipeView
from ds_agents.api.render import render_markdown
from ds_agents.api.routes import recipes as route
from ds_agents.recipes import Recipe, RecipeBook, RecipeIssue, load_recipes
from tests.api import support, test_routes_core
from tests.api.test_routes_core import ROOT, TOKEN, Db, get

catalogue = test_routes_core.catalogue                                   # the fixture, by its name
pytestmark = pytest.mark.usefixtures("catalogue")


@pytest.fixture(autouse=True)
def watch(caplog):
    caplog.set_level(logging.DEBUG)
    yield
    assert support.leaks(caplog, [TOKEN]) == []


async def listed(path: str) -> tuple[int, dict]:
    db = Db()
    async with support.client_for(support.make_deps(db)) as client:
        status, body = await get(client, path)
    assert db.queries() == []                                            # the book is files: no statement
    return status, body


def ids(body: dict) -> list[str]:
    return [entry["recipe"]["id"] for entry in body["recipes"]]


# --- GET /api/recipes ----------------------------------------------------------------------------------------------------------


async def test_the_list_is_every_recipe_of_the_book_by_path_each_a_valid_recipe_with_its_folder_as_area():
    status, body = await listed("/api/recipes")
    book = load_recipes(ROOT)
    assert status == 200 and RecipeList.model_validate(body)
    assert ids(body) == [r.recipe.id for r in book.recipes] and ids(body)
    for entry, loaded in zip(body["recipes"], book.recipes, strict=True):
        assert Recipe.model_validate(entry["recipe"]) == loaded.recipe
        assert entry["area"] == loaded.area == loaded.path.split("/")[1]


async def test_area_fit_and_q_filter_and_q_is_a_case_folded_substring_of_title_good_for_and_example_request():
    book = load_recipes(ROOT)
    _, body = await listed("/api/recipes?area=stats")
    assert ids(body) == [r.recipe.id for r in book.recipes if r.area == "stats"] and ids(body)
    _, body = await listed("/api/recipes?fit=with_care")
    assert ids(body) == [r.recipe.id for r in book.recipes if r.recipe.fit == "with_care"]
    _, body = await listed("/api/recipes?q=GROUPS%20REALLY")                  # compare_groups' title, folded
    assert ids(body) == ["compare_groups"]
    _, body = await listed("/api/recipes?q=likert")                           # a good_for entry
    assert ids(body) == ["compare_groups"]
    _, body = await listed("/api/recipes?area=stats&q=zzz-nothing")
    assert body == {"recipes": []}


def book_of(*changes: tuple[str, str, str]) -> RecipeBook:
    """The real compare_groups recipe copied under each (id, fit, cookbook)."""
    base = next(r for r in load_recipes(ROOT).recipes if r.recipe.id == "compare_groups")
    made = []
    for rid, fit, cookbook in changes:
        recipe = base.recipe.model_copy(update={"id": rid, "fit": fit, "cookbook": cookbook})
        made.append(dataclasses.replace(base, recipe=recipe, path=f"recipes/{base.area}/{rid}.md"))
    return RecipeBook(recipes=tuple(sorted(made, key=lambda r: r.path)), issues=())


async def test_data_kind_keeps_a_cookbook_holding_the_kind_or_a_kind_under_it_without_not_a_fit_by_fit_then_id(monkeypatch):
    """UX-8 and the lead's note of 2026-11-26: `?data_kind=K` keeps a recipe whose cookbook's `match.data_kinds` holds a k with
    k == K or k under K (`k.startswith(K + ".")`): `tabular` finds eda.profile and viz.chart (tabular) and
    stats.hypothesis_test (tabular.events, tabular.measurements); it drops `not_a_fit` and orders great, with_care, then id."""
    book = book_of(("a_care", "with_care", "viz.chart"), ("b_great", "great", "eda.profile"), ("c_no", "not_a_fit", "viz.chart"),
                   ("d_great", "great", "viz.chart"), ("e_under", "great", "stats.hypothesis_test"),
                   ("f_gone", "great", "nowhere.missing"))
    monkeypatch.setattr(route, "load_recipes", lambda root: book)
    status, body = await listed("/api/recipes?data_kind=tabular")
    assert status == 200 and ids(body) == ["b_great", "d_great", "e_under", "a_care"]
    _, body = await listed("/api/recipes?data_kind=tabular.events")
    assert ids(body) == ["e_under"]
    _, body = await listed("/api/recipes?data_kind=tabular&fit=with_care")
    assert ids(body) == ["a_care"]


async def test_data_kind_finds_no_cookbook_by_a_parent_kind_or_a_name_that_only_begins_the_same(monkeypatch):
    """The other side of the rule: a kind above K (`tabular` for K `tabular.events`) and a k that begins with K but not at a
    dot (`tabular` for K `tab`, `tabular.events` for K `tabular.event`) do not match."""
    book = book_of(("b_great", "great", "eda.profile"), ("e_under", "great", "stats.hypothesis_test"))
    monkeypatch.setattr(route, "load_recipes", lambda root: book)
    _, body = await listed("/api/recipes?data_kind=tabular.events")
    assert ids(body) == ["e_under"]                                      # eda.profile holds only tabular
    for kind in ("tab", "tabular.event", "tabular.events.daily"):
        _, body = await listed(f"/api/recipes?data_kind={kind}")
        assert ids(body) == [], kind


async def test_the_real_book_lists_its_tabular_recipes_for_a_table():
    _, body = await listed("/api/recipes?data_kind=tabular")
    great = sorted(["profile_my_data", "chart_my_data", "compare_groups", "ab_test_readout"])
    assert ids(body) == [*great, "predict_yes_no"]                       # by fit (great, then with_care), then id


@pytest.mark.parametrize(("query", "field"), [("fit=best", "fit"), ("area=Stats", "area"), ("data_kind=Tabular", "data_kind"),
                                               ("q=" + "x" * 201, "q"), ("x=1", "x")])
async def test_a_bad_query_is_400_naming_the_field(query, field):
    status, body = await listed(f"/api/recipes?{query}")
    assert (status, body["error"]["code"]) == (400, "bad_request") and field in body["error"]["message"]


async def test_a_book_with_an_issue_is_503_naming_the_count_never_a_partial_list(monkeypatch, caplog):
    real = load_recipes(ROOT)
    broken = RecipeBook(recipes=real.recipes[1:], issues=(RecipeIssue("recipes/stats/x.md", "recipe_invalid", "fit: bad"),))
    monkeypatch.setattr(route, "load_recipes", lambda root: broken)
    for path in ("/api/recipes", f"/api/recipes/{real.recipes[1].recipe.id}"):
        status, body = await listed(path)
        assert (status, body["error"]["code"]) == (503, "unavailable")
        assert body["error"]["message"] == "the recipe book does not load: 1 file with an issue"
    assert "recipes/stats/x.md recipe_invalid" in caplog.text


async def test_no_recipes_folder_is_503(monkeypatch):
    def missing(root):
        raise FileNotFoundError("no recipes folder")
    monkeypatch.setattr(route, "load_recipes", missing)
    status, body = await listed("/api/recipes")
    assert (status, body["error"]) == (503, {"code": "unavailable", "message": "the recipe book is not mounted"})


# --- GET /api/recipes/{id} -----------------------------------------------------------------------------------------------------


async def test_one_recipe_adds_its_five_sections_rendered():
    loaded = next(r for r in load_recipes(ROOT).recipes if r.recipe.id == "compare_groups")
    status, body = await listed("/api/recipes/compare_groups")
    view = RecipeView.model_validate(body)
    assert status == 200 and (view.area, Recipe.model_validate(view.recipe)) == ("stats", loaded.recipe)
    assert view.body_html == render_markdown(loaded.body) and "<h2>When to use it</h2>" in view.body_html


@pytest.mark.parametrize("rid", ["nothing_here", "Bad-Id", "x" * 200])
async def test_an_unknown_or_malformed_id_is_404(rid):
    status, body = await listed(f"/api/recipes/{rid}")
    assert refusal_of(status, body) == (404, "not_found")


def refusal_of(status: int, body: dict) -> tuple[int, str]:
    return status, body["error"]["code"]
