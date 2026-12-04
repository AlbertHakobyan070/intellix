"""New, Recipes and Upload in a real browser: `views/new.js`, `recipes.js`, `upload.js` (docs/contracts/M7.md sections 3.2,
6.5, 7.1, 10, 32.3, 32.6, 32.7 and 32.11's UX-8; M7-5a's New-with-files acceptance; M7-12's).

The harness is tests/ui/test_home.py's (`make_lab`, `Api`): the console over fakes with the real static files and CSP. `Fake`
answers every route these screens read and write through `page.route`, each fixture validated by its model, and records
every write with its Idempotency-Key. The recipes are the repo's own (M5-9's loader); the run screen they open is the
harness's stand-in. A screenshot of each screen at each size and theme is written under `DSA_SHOTS` when it is set (the
test's tmp_path otherwise)."""
from __future__ import annotations

import json
import re
from collections import Counter, deque
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Route  # noqa: E402

from ds_agents.api.models import (  # noqa: E402
    Accepted,
    CommandView,
    CompilePreviewOut,
    CookbookDetail,
    DryRunOut,
    RecipeList,
    RecipeView,
    TablePreview,
    UploadOut,
)
from ds_agents.api.render import render_markdown  # noqa: E402
from ds_agents.recipes import load_recipes  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402
from tests.ui.conftest import axe, load_axe  # noqa: E402
from tests.ui.test_screens_c import preview as preview_of  # noqa: E402
from tests.ui.test_screens_c import project_card, projects  # noqa: E402

pytestmark = pytest.mark.ui

PHONE, SMALL, WIDE = (390, 844), (360, 640), harness.WIDE
WIDTHS = "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"
MODULES = ("common", "new", "recipes", "upload")
ROOT = harness.GOLDEN.parents[1]
UP = "up_" + "1" * 26
RUN = "run_" + "2" * 26
SHA = "ab" * 32
CHART = "viz.chart"
EXPIRES = "2026-11-27T09:00:00Z"
ALIAS = "col_1a2b3c4d"
HIDDEN = "personal-data column (name hidden)"
COLS = [{"input": "sales", "value": "month", "label": "month", "dtype": "datetime"},      # UploadOut.columns (redacted)
        {"input": "sales", "value": "revenue", "label": "revenue", "dtype": "float"},
        {"input": "sales", "value": ALIAS, "label": HIDDEN, "dtype": "string"}]


def upload_out(uid: str = UP, name: str = "sales.csv", *, ref: str | None = f"art://sales-2026/sha256/{SHA}", **changes: Any):
    base = {"upload_id": uid, "file_name": name, "size_bytes": 2048, "received": 2048, "status": "finished",
            "expires_at": EXPIRES, "command_id": 9,
            "file": {"ref": ref, "file_name": name, "media_type": "text/csv", "size_bytes": 2048},
            "withheld": [] if ref else ["file.ref"], "columns": COLS, "columns_state": "listed"}
    return UploadOut.model_validate({**base, **changes}).model_dump(mode="json")


def book(**changes: Any) -> dict[str, Any]:
    """A pinned cookbook with one param of each control kind (section 32.3)."""
    explain = {"plain": "What the chart answers.", "technical": "The first condition of chart_choice.csv."}
    params = [
        {"name": "question_kind", "type": "enum", "values": ["trend", "comparison"], "required": True, "default": "trend",
         "label": "What the chart should show", "explain": explain, "description": "the question kind",
         "value_labels": {"trend": "Change over time", "comparison": "Compare categories"}},
        {"name": "x_column", "type": "column_ref", "required": True, "label": "Main column",
         "explain": {"plain": "The column the chart is organised by.", "technical": "The x variable."},
         "description": "the x variable"},
        {"name": "group_columns", "type": "column_list", "label": "Group columns",
         "explain": {"plain": "Columns to split by.", "technical": "Facets."}, "description": "facets"},
        {"name": "paired", "type": "bool", "default": False, "label": "Same units in every group",
         "explain": {"plain": "Whether each unit is measured in every group.", "technical": "Paired design."}},
        {"name": "category_count", "type": "int", "min": 1, "max": 50, "default": None, "label": "Number of categories",
         "explain": {"plain": "How many categories, if you know.", "technical": "Read by chart_choice.csv."}},
        {"name": "alpha", "type": "float", "min": 0.001, "max": 0.2, "default": 0.05, "label": "Significance level",
         "explain": {"plain": "How sure the crew must be.", "technical": "The test's alpha."}},
        {"name": "period_start", "type": "date", "default": None, "label": "Start of the period",
         "explain": {"plain": "The first day the chart covers.", "technical": "With period_end."}},
        {"name": "draft_knob", "type": "string", "default": None, "description": "a draft's own words"},
    ]
    base = {"card": {"cookbook_id": CHART, "title": "Chart", "area": "viz", "version": "1.3.0", "status": "stable",
                     "tier_min": "T1"},
            "params": params, "steps": [{"id": "viz.chart.choose", "kind": "tool"}], "body_html": "<p>A chart.</p>"}
    return CookbookDetail.model_validate({**base, **changes}).model_dump(mode="json")


def table_preview(**changes: Any) -> dict[str, Any]:
    cols = [{"name": "month", "dtype": "datetime", "pii": False, "masked": False, "n_null": 0, "n_unique": 12, "numeric": None},
            {"name": "revenue", "dtype": "float", "pii": False, "masked": False, "n_null": 0, "n_unique": 12,
             "numeric": {"q25": 1.0, "q50": 2.0, "q75": 3.0, "mean": 2.0, "std": 1.0, "min": None, "max": None}},
            {"name": ALIAS, "dtype": "string", "pii": True, "masked": True, "n_null": 0, "n_unique": 12, "numeric": None}]
    base = {"ref": f"sales-2026/sha256/{SHA}", "columns": cols, "n_rows": 12, "withheld": None,
            "head": [{"n": 1, "cells": ["2026-01", "1.0", "***"]}], "tail": [{"n": 12, "cells": ["2026-12", "3.0", "***"]}]}
    return TablePreview.model_validate({**base, **changes}).model_dump(mode="json")


def choice(step: str = "viz.chart.choose", **changes: Any) -> dict[str, Any]:
    base = {"table": "chart_choice.csv", "digest": "c" * 64, "rule_id": "trend_line", "selected": {"out.chart": "line"},
            "alternatives": [{"rule_id": "trend_bar", "out.chart": "bar"}], "rule_or_rationale": "trend_line",
            "why_not": "trend_bar: fewer than 13 periods read better as a line", "source": "Cleveland 1985",
            "tie": False, "options": [], "missing_inputs": [], "choice_id": f"{step}:chart_choice.csv",
            "inputs": {"question_kind": "trend"}, "decided_by": "table"}
    return {**base, **changes}


def compiled(**changes: Any) -> dict[str, Any]:
    step = preview_of()["steps"][0]
    steps = [{**step, "step_id": "viz.chart.choose", "title": "Choose the chart", "agent": None},
             {**step, "step_id": "viz.chart.draw", "title": "Draw the chart", "agent": "analyst", "depth": 1}]
    late = [{"step_id": "viz.chart.scale", "table": "scale_choice.csv",
             "candidates": [{"rule_id": "log_scale", "out.scale": "log", "why_not": "only when the values span 3 decades"},
                            {"rule_id": "linear", "out.scale": "linear", "why_not": ""}]}]
    out = preview_of(steps=steps, choices=[choice()], late_choices=late)
    return CompilePreviewOut.model_validate({**out, **changes}).model_dump(mode="json")


def dry(**changes: Any) -> dict[str, Any]:
    base = {"tier": "T1", "confidence": None, "cookbooks": [CHART], "missing_params": [], "data_policy": "redacted",
            "estimate": {"cap_usd": 0.5, "eta_p50_s": None, "eta_p80_s": None, "eta_source": None}}
    return DryRunOut.model_validate({**base, **changes}).model_dump(mode="json")


def command(cid: int, *, status: str = "done", ok: bool = True, code: str = "applied", message: str = "Saved.",
            kind: str = "ingest", run_id: str | None = None) -> dict[str, Any]:
    result = None if status in ("new", "taken") else {"ok": ok, "code": code, "message": message, "run_id": run_id,
                                                       "candidates": []}
    return CommandView.model_validate({"id": cid, "kind": kind, "status": status, "run_id": run_id, "result": result,
                                       "created_at": "2026-11-26T09:00:00Z",
                                       "done_at": None if result is None else "2026-11-26T09:00:01Z"}).model_dump(mode="json")


def recipe_entries() -> list[dict[str, Any]]:
    return [{"area": r.area, "recipe": r.recipe.model_dump(mode="json")} for r in load_recipes(ROOT).recipes]


class Fake(harness.Api):
    """Every read and write of New, Recipes and Upload, scripted. `over[path]` refuses (or holds) a read of that path;
    `run_plan` the answers of POST /api/runs in order (a refusal, or None for 202); `commands[id]` the views a command
    answers in order (the last one repeats)."""

    def __init__(self) -> None:
        super().__init__()
        self.projects = projects(project_card(), project_card("other-one", title="Other", default=False, data_policy="cloud_ok"))
        self.book = book()
        self.uploads: dict[str, dict[str, Any]] = {UP: upload_out()}
        self.table = table_preview()
        self.compiled = compiled()
        self.dry = dry()
        self.recipes = RecipeList.model_validate({"recipes": recipe_entries()}).model_dump(mode="json")
        self.over: dict[str, Any] = {}
        self.run_plan: deque[Any] = deque()
        self.commands: dict[int, deque[dict[str, Any]]] = {}
        self.writes: list[tuple[str, str, Any, str | None]] = []     # (method, path, body, Idempotency-Key)
        self.posts: list[tuple[str, Any]] = []                        # every POST, reads included, in order
        self.gets: Counter[str] = Counter()
        self.made = 0

    def say(self, cid: int, *views: dict[str, Any]) -> None:
        self.commands[cid] = deque(views)

    def __call__(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = unquote(url.path)
        self.seen.append((path, {k: v[0] for k, v in parse_qs(url.query).items()}))
        method = request.method
        if method == "GET":
            self.gets[path] += 1
        if path in self.over and method == "GET":
            self._answer(route, self.over[path], None)
            return
        if method == "POST" and path in ("/api/requests/dry_run",) or path.endswith("/compile_preview"):
            self.posts.append((path, request.post_data_json))
            body = self.dry if path == "/api/requests/dry_run" else self.compiled
            self._answer(route, self.over.get(path), body)
            return
        if method in ("POST", "PUT"):
            raw = request.post_data_buffer if method == "PUT" else None
            body = None if method == "PUT" or not request.post_data else request.post_data_json
            self.writes.append((method, path, body if raw is None else len(raw), request.headers.get("idempotency-key")))
            self.posts.append((path, body))
            self.write(route, method, path, body, raw, url.query)
            return
        if path == "/api/projects":
            harness._json(route, self.projects)
        elif path.startswith("/api/cookbooks/"):
            harness._json(route, self.book)
        elif path.startswith("/api/uploads/"):
            found = self.uploads.get(path.rsplit("/", 1)[1])
            self._answer(route, None if found else (404, "not_found", "no such upload"), found)
        elif path.startswith("/api/artifacts/") and path.endswith("/preview"):
            harness._json(route, self.table)
        elif path.startswith("/api/commands/"):
            views = self.commands.get(int(path.rsplit("/", 1)[1])) or deque([command(int(path.rsplit("/", 1)[1]))])
            harness._json(route, views.popleft() if len(views) > 1 else views[0])
        elif path == "/api/recipes":
            query = parse_qs(url.query)
            entries = [e for e in self.recipes["recipes"] if "q" not in query
                       or query["q"][0].casefold() in e["recipe"]["title"].casefold()]
            harness._json(route, {"recipes": entries})
        elif path.startswith("/api/recipes/"):
            rid = path.rsplit("/", 1)[1]
            loaded = next((r for r in load_recipes(ROOT).recipes if r.recipe.id == rid), None)
            if loaded is None:
                harness._refuse(route, (404, "not_found", "no such recipe"))
                return
            harness._json(route, RecipeView(area=loaded.area, recipe=loaded.recipe.model_dump(mode="json"),
                                            body_html=render_markdown(loaded.body)).model_dump(mode="json"))
        else:
            super().__call__(route)

    def write(self, route: Route, method: str, path: str, body: Any, raw: bytes | None, query: str) -> None:
        if path == "/api/runs":
            plan = self.run_plan.popleft() if self.run_plan else None
            if plan is not None:
                harness._refuse(route, plan)
                return
            route.fulfill(status=202, content_type="application/json",
                          body=Accepted(command_id=70, kind="start_run", run_id=RUN).model_dump_json())
        elif path == "/api/uploads":
            self.made += 1
            uid = "up_" + str(self.made) * 26
            out = upload_out(uid, body["file_name"], status="open", received=0, command_id=None, file=None,
                             size_bytes=body["size_bytes"])
            self.uploads[uid] = out
            route.fulfill(status=201, content_type="application/json", body=json.dumps(out))
        elif method == "PUT":
            uid = path.split("/")[3]
            offset = int(parse_qs(query)["offset"][0])
            self.uploads[uid] = {**self.uploads[uid], "received": offset + len(raw)}
            harness._json(route, self.uploads[uid])
        elif path.endswith("/finish"):
            uid = path.split("/")[3]
            route.fulfill(status=202, content_type="application/json",
                          body=Accepted(command_id=100 + int(uid[3]), kind="ingest", run_id=None).model_dump_json())
        else:
            harness._refuse(route, (404, "not_found", f"the fake has no {method} {path}"))


@pytest.fixture
def lab(chromium, console, local_init_data, monkeypatch):
    monkeypatch.setattr(harness, "OWN", MODULES)
    monkeypatch.setattr(harness, "_faked", lambda path: path not in ("/api/me", "/api/session"))
    yield from harness.make_lab(chromium, console, local_init_data)


def open_at(lab, api: Fake, route: str, ready: str = "#view .runs-page, #view [data-panel]", **options):
    view = lab(api, route, **options)
    view.until(lambda: view.page.locator(ready).count() >= 1, f"the screen at {route}")
    return view


PINNED = f"/new?cookbook={CHART}&upload={UP}&project=sales-2026&text=Plot%20this%20for%20me&recipe=chart_my_data"


def pinned_view(lab, api: Fake, **options):
    view = open_at(lab, api, PINNED, ready="#view [data-name=params]", **options)
    view.until(lambda: view.page.locator("#view .cb-result").count() == 1, "the preview")
    return view


def no_scroll(view, width: int) -> None:
    scroll, client = view.get(WIDTHS)
    assert client == width and scroll <= client, (scroll, client)


def writes(api: Fake, path: str) -> list[tuple[str, str, Any, str | None]]:
    return [w for w in api.writes if w[1] == path]


# --- Recipes: what can I do with this file? -------------------------------------------------------------------------------------


def test_a_recipe_tap_opens_new_with_the_file_and_the_cookbook_pinned(lab):
    api = Fake()
    view = open_at(lab, api, f"/recipes?upload={UP}&project=sales-2026&data_kind=tabular", ready="#view .runlist")
    page = view.page
    assert view.text("#view h1") == "What can I do with it?" and "sales.csv" in page.locator("#view").text_content()
    assert ("/api/recipes", {"data_kind": "tabular"}) in api.seen
    page.locator("#view a.run-row[data-recipe=chart_my_data]").click()
    want = (f"#/new?cookbook=viz.chart&upload={UP}&text=Plot+this+for+me%3A+one+clear+chart+from+a+table&recipe=chart_my_data"
            "&project=sales-2026")
    view.at(want)
    view.until(lambda: page.locator("#view [data-name=params]").count() == 1, "the pinned form")
    assert "sales.csv" in view.text("#view .cb-form") and page.locator("#view select[name=project]").is_disabled()
    assert page.locator("#view textarea").input_value() == "Plot this for me: one clear chart from a table"
    assert api.writes == []
    view.clean()


def test_the_chats_data_card_link_lists_by_kind_and_opens_each_recipes_page_unpinned(lab):
    """publisher.py's button: #/recipes?data_kind=tabular&file=<hex>. A hash names no upload, so nothing is pinned (S3-1)."""
    api = Fake()
    view = open_at(lab, api, f"/recipes?data_kind=tabular&file={SHA}", ready="#view .runlist")
    assert view.text("#view h1") == "What can I do with it?" and ("/api/recipes", {"data_kind": "tabular"}) in api.seen
    view.page.locator("#view a.run-row[data-recipe=chart_my_data]").click()
    view.at("#/recipes/chart_my_data")
    view.clean()


def test_the_recipe_book_lists_searches_and_fills_the_template_with_every_slot(lab):
    api = Fake()
    view = open_at(lab, api, "/recipes?project=sales-2026", ready="#view .runlist")
    page = view.page
    assert view.text("#view h1") == "Recipes" and page.locator("#view a.run-row").count() == len(recipe_entries())
    page.get_by_label("Search recipes").fill("groups")
    view.until(lambda: page.locator("#view a.run-row").count() == 1, "the search")
    page.locator("#view a.run-row").click()
    view.at("#/recipes/compare_groups?project=sales-2026")                                 # the list keeps the project
    view.until(lambda: page.locator("#view .cb-body h2").count() == 5, "the five sections")
    page.get_by_label("outcome column (optional)").fill("score")
    page.locator("#main-action").click()
    query = parse_qs(urlsplit(view.hash[1:]).query)
    assert view.hash.startswith("#/new?") and query["project"] == ["sales-2026"]
    assert "{" not in query["text"][0] and "The outcome is score (ordinal)" in query["text"][0]
    assert "Significance level 0.05" in query["text"][0]
    view.until(lambda: page.locator("#view textarea").count() == 1, "New")
    assert page.locator("#view textarea").input_value() == query["text"][0]
    view.clean()


def test_a_required_slot_left_empty_keeps_use_this_recipe_off(lab):
    api = Fake()
    view = open_at(lab, api, "/recipes/compare_groups", ready="#view .cb-body")
    assert view.page.locator("#main-action").is_enabled()
    view.page.get_by_label("outcome type").select_option("")
    assert view.page.locator("#main-action").is_disabled()


def test_an_empty_list_and_a_refused_list_are_named(lab):
    api = Fake()
    api.recipes = {"recipes": []}
    view = open_at(lab, api, f"/recipes?upload={UP}&data_kind=tabular", ready="#view .empty")
    assert view.text("#view .empty") == "No recipe fits this file yet"
    api.over["/api/recipes"] = (503, "unavailable", "the recipe book does not load: 1 file with an issue")
    view = open_at(lab, api, "/recipes")
    panel = view.page.locator("#view [data-panel=problem]")
    assert panel.get_attribute("data-code") == "unavailable" and "1 file with an issue" in panel.text_content()
    api.over.clear()
    api.recipes = RecipeList.model_validate({"recipes": recipe_entries()}).model_dump(mode="json")
    view.page.get_by_role("button", name="Try again").click()
    view.until(lambda: view.page.locator("#view .runlist").count() == 1, "the list after the retry")


def test_a_401_is_the_expired_panel(lab):
    api = Fake()
    api.over["/api/recipes"] = (401, "expired", "the session ended")
    view = open_at(lab, api, "/recipes", ready="#view [data-panel=expired]")
    assert view.page.locator("[data-panel=expired]").count() == 1


# --- New, pinned: the params, the preview, Start --------------------------------------------------------------------------------


def test_the_params_are_section_32_3s_controls_and_columns_are_the_uploads(lab):
    api = Fake()
    view = pinned_view(lab, api)
    page = view.page
    kind = page.locator("#view fieldset[data-name=question_kind]")
    assert view.texts("#view fieldset[data-name=question_kind] .gate-opt span") == ["Change over time", "Compare categories"]
    assert kind.locator("input[type=radio]").first.is_checked() and "Default: Change over time" in kind.text_content()
    tech = kind.locator("details.gate-tech")
    assert tech.get_attribute("open") is None
    for text in ("The first condition of chart_choice.csv.", "the question kind", "Parameter: viz.chart.question_kind"):
        assert text in tech.text_content()
    x = page.locator("#view fieldset[data-name=x_column] select")             # GET /api/uploads/{id}'s columns, no rows
    assert x.get_attribute("multiple") is None and x.input_value() == ""
    assert x.locator("option").all_text_contents() == ["Choose a column", "month · datetime", "revenue · float",
                                                       f"{ALIAS} · string · {HIDDEN}"]
    assert page.locator("#view fieldset[data-name=group_columns] select").get_attribute("multiple") is not None
    assert page.locator("#view [data-code=columns_unlisted]").count() == 0
    assert view.texts("#view fieldset[data-name=paired] .gate-opt span") == ["Yes", "No"]
    assert page.locator("#view fieldset[data-name=paired] input").nth(1).is_checked()
    count = page.locator("#view fieldset[data-name=category_count] input")
    assert (count.get_attribute("type"), count.get_attribute("min"), count.get_attribute("max")) == ("number", "1", "50")
    assert page.locator("#view fieldset[data-name=alpha] input").input_value() == "0.05"
    assert page.locator("#view fieldset[data-name=period_start] input").get_attribute("type") == "date"
    draft = page.locator("#view fieldset[data-name=draft_knob]")
    assert draft.locator("[data-code=no_plain_explanation]").count() == 1 and "draft_knob (optional)" in draft.text_content()
    view.clean()


@pytest.mark.parametrize(("state", "says"), [("not_profiled", "not profiled yet"), ("withheld:local_only", "open it on the PC")])
def test_columns_absent_or_withheld_give_a_text_box_and_the_named_columns_unlisted_state(lab, state, says):
    """A staged upload has no profile, and under local_only the api lists no column: each column param is a text box (a list
    separated by commas) with the named state `columns_unlisted` saying why, and what is typed is sent as names."""
    api = Fake()
    api.uploads[UP] = upload_out(columns=[], columns_state=state)
    view = pinned_view(lab, api)
    page = view.page
    for name in ("x_column", "group_columns"):
        col = page.locator(f"#view fieldset[data-name={name}]")
        assert col.locator("select").count() == 0 and col.locator("input[type=text]").count() == 1
        assert says in col.locator("[data-code=columns_unlisted]").text_content()
    assert "separated by commas" in page.locator("#view fieldset[data-name=group_columns]").text_content()
    page.locator("#view fieldset[data-name=x_column] input").fill("month")
    page.locator("#view fieldset[data-name=group_columns] input").fill("region, plan")
    view.until(lambda: any(b["params"].get("group_columns") for p, b in api.posts if p.endswith("/compile_preview")),
               "a preview of the typed names")
    (*_, (_, body)) = [p for p in api.posts if p[0].endswith("/compile_preview")]
    assert body["params"] == {"x_column": "month", "group_columns": ["region", "plan"]}
    assert [p for p, _ in api.seen if p.startswith("/api/artifacts/")] == []
    view.clean()


@pytest.mark.parametrize("ref", [f"art://sales-2026/sha256/{SHA}", None], ids=["ref", "withheld"])
def test_a_pinned_new_never_reads_the_rows_route(lab, ref):
    """The table preview serves rows under cloud_ok and records `data.rows_viewed` before it answers (section 32.9): New,
    which shows no row, never asks it, so opening a recipe marks no file as seen before a lock."""
    api = Fake()
    api.uploads[UP] = upload_out(ref=ref)
    view = pinned_view(lab, api)
    view.page.locator("#view fieldset[data-name=x_column] select").select_option("revenue")
    view.until(lambda: len([p for p in api.posts if p[0].endswith("/compile_preview")]) >= 2, "a preview of the change")
    assert [p for p, _ in api.seen if p.startswith("/api/artifacts/")] == [] and api.gets[f"/api/uploads/{UP}"] == 1
    view.clean()


def test_the_preview_shows_steps_choices_late_choices_cap_eta_and_policy(lab):
    api = Fake()
    view = pinned_view(lab, api)
    text = view.text("#view .cb-result")
    assert view.texts("#view .cb-result .gate-steps .run-t") == ["Choose the chart", "Draw the chart"]
    assert "line, by chart_choice.csv (rule trend_line)" in text
    assert "Why not the others: trend_bar: fewer than 13 periods read better as a line" in text and "Cleveland 1985" in text
    assert "Chosen after the run profiles your data, by scale_choice.csv" in text
    assert "log (rule log_scale)" in text and "only when the values span 3 decades" in text
    view.until(lambda: view.page.locator("#view [data-name=estimate]").count() == 1, "the estimate")
    facts = view.text("#view [data-name=estimate]")
    assert "$0.50" in facts and "no estimate yet" in facts and "redacted" in facts
    (path, body), = [p for p in api.posts if p[0].endswith("/compile_preview")]
    assert path == f"/api/cookbooks/{CHART}/compile_preview"
    assert body == {"params": {}, "tier": "T1", "project_id": "sales-2026", "uploads": [UP]}      # every default: none sent
    (_, dry_body), = [p for p in api.posts if p[0] == "/api/requests/dry_run"]
    assert dry_body["cookbook"] == CHART and dry_body["project_id"] == "sales-2026"


def test_an_unbindable_preview_says_the_file_does_not_fit_and_a_refused_one_retries(lab):
    api = Fake()
    api.compiled = compiled(status="invalid", digest=None, steps=[], choices=[], late_choices=[],
                            messages=["cookbook_unbindable: requires a table with a time column"])
    view = pinned_view(lab, api)
    box = view.page.locator("#view [data-name=unbindable]")
    assert "cannot use the file you chose" in box.text_content() and "requires a table with a time column" in box.text_content()
    api.over[f"/api/cookbooks/{CHART}/compile_preview"] = (503, "unavailable", "the catalogue is not mounted")
    view.page.locator("#view fieldset[data-name=alpha] input").fill("0.01")
    view.until(lambda: view.page.locator("#view [data-panel=problem]").count() == 1, "the refused preview")
    api.over.clear()
    api.compiled = compiled()
    view.page.get_by_role("button", name="Try again").click()
    view.until(lambda: view.page.locator("#view .gate-steps").count() == 1, "the preview again")


def test_only_start_writes_and_it_sends_the_pin_the_changed_params_and_opens_the_run(lab):
    api = Fake()
    view = pinned_view(lab, api)
    page = view.page
    page.locator("#view fieldset[data-name=question_kind] input").nth(1).check()
    page.locator("#view fieldset[data-name=x_column] select").select_option(ALIAS)      # the alias, as the api lists it
    page.locator("#view fieldset[data-name=group_columns] select").select_option(["month", "revenue"])
    page.locator("#view fieldset[data-name=alpha] input").fill("0.01")
    view.until(lambda: len([p for p in api.posts if p[0].endswith("/compile_preview")]) >= 2, "a preview of the change")
    assert api.writes == []                                                              # reads only, until Start
    api.say(70, command(70, status="taken", kind="start_run"), command(70, kind="start_run", run_id=RUN, message="Created."))
    page.locator("#main-action").click()
    view.at(f"#/run/{RUN}")
    (method, path, body, key), = api.writes
    assert (method, path) == ("POST", "/api/runs") and re.fullmatch(r"[A-Za-z0-9_-]{16,64}", key)
    assert body == {"text": "Plot this for me", "project_id": "sales-2026", "uploads": [UP], "cookbook": CHART,
                    "params": {"question_kind": "comparison", "x_column": ALIAS, "group_columns": ["month", "revenue"],
                               "alpha": 0.01}}
    view.clean()


def test_a_rejected_start_run_shows_its_message_and_keeps_the_form(lab):
    api = Fake()
    view = pinned_view(lab, api)
    api.say(70, command(70, status="rejected", ok=False, code="invalid_payload", kind="start_run",
                        message="cookbook_unbindable: viz.chart needs one table"))
    view.page.locator("#main-action").click()
    view.until(lambda: view.page.locator("#view [data-panel=problem]").count() == 1, "the refusal")
    assert "cookbook_unbindable: viz.chart needs one table" in view.text("#view [data-panel=problem]")
    assert view.hash.startswith("#/new?") and view.page.locator("#view textarea").input_value() == "Plot this for me"


# --- New with files (M7-5a's acceptance on the real upload.js) ------------------------------------------------------------------


CSV = {"name": "a.csv", "mimeType": "text/csv", "buffer": b"arm,y\na,1\nb,2\n"}
CSV2 = {"name": "b.csv", "mimeType": "text/csv", "buffer": b"arm,y\nc,3\n"}


def test_new_with_two_files_stages_each_waits_for_both_ingests_then_starts_one_run_retrying_a_409(lab):
    api = Fake()
    api.say(101, command(101, status="taken"), command(101, message="Saved a.csv."))
    api.say(102, command(102, message="Saved b.csv."))
    api.run_plan.append((409, "conflict", "an upload's ingest is not done yet"))
    api.say(70, command(70, kind="start_run", run_id=RUN, message="Created."))
    view = open_at(lab, api, "/new?text=compare%20the%20arms", ready="#view textarea")
    page = view.page
    assert page.locator("#view select[name=project]").input_value() == "sales-2026"        # the default project
    page.get_by_label("Attach files").set_input_files([CSV, CSV2])
    view.until(lambda: len(view.texts("#view .cb-form .gate-list li")) == 2, "two attachments")
    assert api.writes == []
    page.locator("#main-action").click()
    view.at(f"#/run/{RUN}")
    creates = [w[2] for w in writes(api, "/api/uploads")]
    assert [c["file_name"] for c in creates] == ["a.csv", "b.csv"]
    for c in creates:
        assert c["staged"] is True and c["project_id"] == "sales-2026" and "request" not in c and len(c["sha256"]) == 64
    runs = writes(api, "/api/runs")
    assert len(runs) == 2 and runs[0][3] == runs[1][3]                                    # the 409 retried with its key
    assert runs[1][2] == {"text": "compare the arms", "project_id": "sales-2026", "uploads": ["up_" + "1" * 26, "up_" + "2" * 26]}
    order = [p for p, _ in api.seen if p.startswith(("/api/commands/", "/api/runs"))]
    assert order.index("/api/runs") > max(i for i, p in enumerate(order) if p in ("/api/commands/101", "/api/commands/102"))
    view.clean("/api/runs")                                                               # the 409's own console line


def test_a_rejected_ingest_shows_its_message_and_sends_no_run(lab):
    api = Fake()
    api.say(101, command(101, status="rejected", ok=False, code="invalid_payload", message="a.csv does not match what was sent"))
    view = open_at(lab, api, "/new?text=look", ready="#view textarea")
    view.page.get_by_label("Attach files").set_input_files([CSV])
    view.until(lambda: len(view.texts("#view .cb-form .gate-list li")) == 1, "the attachment")
    view.page.locator("#main-action").click()
    view.until(lambda: view.page.locator("#view [data-panel=problem]").count() == 1, "the refusal")
    assert "a.csv does not match what was sent" in view.text("#view [data-panel=problem]") and writes(api, "/api/runs") == []


def test_with_upload_js_missing_attaching_is_named_and_off_and_new_still_starts_a_run(lab):
    api = Fake()
    api.say(70, command(70, kind="start_run", run_id=RUN, message="Created."))
    view = open_at(lab, api, "/new?text=hello", ready="#view textarea")
    page = view.page
    page.route("**/static/views/upload.js", lambda r: r.fulfill(status=404, body=""))
    page.get_by_label("Attach files").set_input_files([CSV])
    view.until(lambda: page.locator("#view [data-code=unavailable]").count() == 1, "the named state")
    assert view.text("#view [data-code=unavailable]") == "Attachments are not available yet"
    assert page.get_by_label("Attach files").is_disabled() and view.texts("#view .cb-form .gate-list li") == []
    page.locator("#main-action").click()
    view.at(f"#/run/{RUN}")
    assert [w[1] for w in api.writes] == ["/api/runs"] and api.writes[0][2] == {"text": "hello", "project_id": "sales-2026"}
    view.clean("upload.js")


def test_a_file_and_no_project_keeps_start_off(lab):
    api = Fake()
    api.projects = projects(project_card(default=False))
    view = open_at(lab, api, "/new?text=hello", ready="#view textarea")
    page = view.page
    assert page.locator("#view select[name=project]").input_value() == "" and page.locator("#main-action").is_enabled()
    page.get_by_label("Attach files").set_input_files([CSV])
    view.until(lambda: page.locator("#main-action").is_disabled(), "Start off")
    page.locator("#view select[name=project]").select_option("sales-2026")
    view.until(lambda: page.locator("#main-action").is_enabled(), "Start on")


def test_the_dry_run_names_the_tier_cookbook_cap_and_policy_and_a_refusal_blocks_nothing(lab):
    api = Fake()
    api.dry = dry(tier="T2", confidence=0.82, cookbooks=["stats.ab_test"], data_policy="cloud_ok",
                  estimate={"cap_usd": 3.0, "eta_p50_s": 600, "eta_p80_s": 1500, "eta_source": "prior"})
    view = open_at(lab, api, "/new?text=is%20the%20test%20real", ready="#view [data-name=estimate]")
    facts = view.text("#view [data-name=estimate]")
    assert "T2 (rules, confidence 0.82)" in facts and "stats.ab_test" in facts and "$3.00" in facts and "cloud_ok" in facts
    assert "~10 min 00 s, at the latest ~25 min 00 s (rough estimate, prior)" in facts
    api.over["/api/requests/dry_run"] = (404, "not_found", "no default project")
    view.page.locator("#view textarea").fill("something else")
    view.until(lambda: view.page.locator("#view [data-code=no_estimate]").count() == 1, "the named state")
    assert "no default project" in view.text("#view [data-code=no_estimate]") and view.page.locator("#main-action").is_enabled()


# --- Upload ---------------------------------------------------------------------------------------------------------------------


def test_the_upload_screen_sends_an_unstaged_file_and_offers_its_run_and_the_recipes(lab):
    api = Fake()
    api.say(101, command(101, message="Saved a.csv. Profiling it now: the data card follows.", run_id=RUN))
    view = open_at(lab, api, "/upload?project=other-one")
    page = view.page
    assert page.locator("#view select[name=project]").input_value() == "other-one"
    page.locator("#view input[type=file]").set_input_files([CSV])
    page.locator("#main-action").click()
    view.until(lambda: page.locator("#view [data-name=uploaded]").count() == 1, "the result")
    (create,) = [w[2] for w in writes(api, "/api/uploads")]
    assert "staged" not in create and "request" not in create and create["project_id"] == "other-one"
    assert "the data card follows" in view.text("#view [data-name=uploaded]")
    assert page.get_by_role("link", name="Open its run").get_attribute("href") == f"#/run/{RUN}"
    what = page.get_by_role("link", name="What can I do with it?").get_attribute("href")
    assert what == f"#/recipes?upload={'up_' + '1' * 26}&project=other-one&data_kind=tabular"
    view.clean()


def test_the_picker_is_off_while_sending_and_the_links_keep_the_files_project(lab):
    api = Fake()
    api.say(101, command(101, status="taken"), command(101, message="Saved a.csv.", run_id=RUN))
    view = open_at(lab, api, "/upload?project=other-one")
    page = view.page
    picker = page.locator("#view select[name=project]")
    page.locator("#view input[type=file]").set_input_files([CSV])
    page.locator("#main-action").click()
    view.until(lambda: api.gets["/api/commands/101"] >= 1, "the ingest polled")
    assert picker.is_disabled()
    picker.evaluate("e => { e.value = 'sales-2026'; }")                                 # the picker moved mid-send
    view.until(lambda: page.locator("#view [data-name=uploaded]").count() == 1, "the result")
    assert not picker.is_disabled()
    what = page.get_by_role("link", name="What can I do with it?").get_attribute("href")
    assert what == f"#/recipes?upload={'up_' + '1' * 26}&project=other-one&data_kind=tabular"
    view.clean()


# --- every screen at each size and theme ---------------------------------------------------------------------------------------

SCREENS = {
    "new": ("/new", "New request", "Start"),
    "new-pinned": (PINNED, "New request", "Start"),
    "recipes": ("/recipes", "Recipes", None),
    "recipes-file": (f"/recipes?upload={UP}&project=sales-2026&data_kind=tabular", "What can I do with it?", None),
    "recipe": ("/recipes/compare_groups", "Do these groups really differ?", "Use this recipe"),
    "upload": ("/upload", "Upload", "Upload"),
}


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [SMALL, WIDE], ids=["360x640", "1280x800"])
@pytest.mark.parametrize("screen", list(SCREENS))
def test_each_screen_at_each_size_and_theme(lab, tmp_path, screen, size, theme):
    """Every screen paints its h1, shows its one MainButton (or none), never scrolls sideways and breaks no CSP rule."""
    route, title, main = SCREENS[screen]
    api = Fake()
    view = open_at(lab, api, route, size=size, theme=theme)
    page = view.page
    if screen == "new-pinned":
        view.until(lambda: page.locator("#view .cb-result").count() == 1, "the preview")
    view.until(lambda: page.locator("#view .skel").count() == 0, "no skeleton left")
    assert view.text("#view h1").strip() == title
    if main:
        assert view.text("#main-action") == main
    else:
        assert page.locator("#main-action").count() == 0
    assert page.locator("#view [data-panel]").count() == 0
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"ux8-{screen}-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    view.clean()


@pytest.mark.parametrize("screen", ["new", "new-pinned", "recipes-file", "recipe", "upload"])
def test_every_screen_passes_axe_on_the_phone_in_both_lab_themes(lab, screen):
    route, _, _ = SCREENS[screen]
    api = Fake()
    for theme in ("lab-night", "lab-day"):
        view = open_at(lab, api, route, size=PHONE, theme=theme)
        if screen == "new-pinned":
            view.until(lambda v=view: v.page.locator("#view .cb-result").count() == 1, "the preview")
        load_axe(view.page, view.page.url.split("/#")[0])
        found = axe(view.page)
        assert found["violations"] == [], (screen, theme, found["violations"])
