"""Recipe Book v1 (docs/contracts/M5b.md section 9; M5-9).

Hermetic: no network, no model. Part 1: `recipe.v1.json` is `Recipe.model_json_schema()` and the golden round-trips
(M1.md section 2.7; `DSA_WRITE_SCHEMAS=1` rewrites both). Part 2: the shipped recipes load and pass every hermetic rule of
section 9.2 against the real catalogue. Part 3: each rule fails on its own planted bad recipe. Part 4: the command's exit codes.
Part 5: `--live`'s plumbing with fake classify and draft callables (the routing itself is live row R1, M5b-D10)."""
import asyncio
import copy
import dataclasses
import json
import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.selection import Classification, CookbookCandidate, CookbookSelection, PlannerSelection
from ds_agents.recipes import SECTIONS, Recipe, load_recipes
from ds_agents.recipes.check import check_recipes, fixture_profile, live_check, main

ROOT = Path(__file__).resolve().parents[2]
SCHEMA, GOLDEN = ROOT / "contracts" / "schemas" / "recipe.v1.json", ROOT / "contracts" / "golden" / "recipe.v1.json"
CATALOGUE = load_catalogue(ROOT)
PROFILE = fixture_profile(ROOT)

SHIPPED = {"compare_groups": ("stats", "stats.hypothesis_test"),
           "ab_test_readout": ("stats", "stats.ab_test"), "chart_my_data": ("viz", "viz.chart"),
           "profile_my_data": ("eda", "eda.profile"), "predict_yes_no": ("ml", "ml.tabular_classification")}


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def front() -> dict:
    """A valid recipe for stats.hypothesis_test (every plant below changes one thing of it)."""
    return {
        "id": "groups", "title": "Do these groups differ?", "cookbook": "stats.hypothesis_test", "tier": "T1", "fit": "great",
        "good_for": ["two groups"], "not_for": ["survival outcomes"], "attach": ["one CSV"],
        "template": "Compare the groups in {data}: is the difference between groups significant? Outcome type {outcome_type}, "
                    "paired {paired}, layout {layout}.",
        "slots": {"data": {"type": "attachment", "required": True},
                  "outcome_type": {"type": "enum", "values": ["continuous", "ordinal", "binary", "count"], "required": True,
                                   "example": "continuous"},
                  "paired": {"type": "enum", "values": [True, False], "required": True, "example": False},
                  "layout": {"type": "enum", "values": ["long", "wide"], "required": True, "example": "long"},
                  "arm_column": {"type": "text", "example": "group"},
                  "outcome_column": {"type": "text", "example": "score"},
                  "alpha": {"type": "number", "default": 0.05}},
        "you_get": ["a report"], "typical": {"eta": "2-5 min", "cost_usd": "0.05-0.20", "gates": ["plan approval"]},
        "example_request": "Compare the groups in scores.csv: is the difference between groups significant?",
        "visual": {"studio_clip": None, "dag": "auto", "samples": []},
    }


def body(sections=SECTIONS) -> str:
    return "\n".join(f"## {name}\n\nSome text for {name}.\n" for name in sections)


def write(root: Path, data: dict, text: str | None = None, *, area: str = "stats", name: str | None = None) -> Path:
    folder = root / "recipes" / area
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name or data['id']}.md"
    path.write_text("---\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True) + "---\n" + (text or body()),
                    encoding="utf-8", newline="\n")
    return path


def codes(root: Path, catalogue=CATALOGUE, profile=PROFILE) -> list[str]:
    book = load_recipes(root)
    return sorted({i.code for i in [*book.issues, *check_recipes(book, catalogue, profile=profile)]})


# --- 1. the schema and the golden -------------------------------------------------------------------------------------------


def test_the_schema_file_is_the_generated_one_and_closed():
    check_file(SCHEMA, serialise(Recipe.model_json_schema()))
    assert json.loads(SCHEMA.read_bytes())["additionalProperties"] is False


def test_the_golden_validates_and_regenerates_byte_equal():
    built = Recipe.model_validate(front())
    check_file(GOLDEN, serialise(built.model_dump(mode="json")))
    again = Recipe.model_validate_json(GOLDEN.read_bytes())
    assert again == built
    assert again.typical.label == "rough"                    # labelled rough by the validator until M8 (section 9.1)


@pytest.mark.parametrize(("patch", "fragment"), [
    ({"fit": "fine"}, "fit"),
    ({"tier": "T0"}, "tier"),
    ({"slots": {"x": {"type": "bool"}}}, "type"),
    ({"slots": {"x": {"type": "enum"}}}, "values"),
    ({"slots": {"x": {"type": "text", "values": ["a"]}}}, "values"),
    ({"slots": {"x": {"type": "text", "maps_to": "y"}}}, "maps_to"),
    ({"visual": {"studio_clip": "clip.webm", "dag": "auto", "samples": []}}, "studio_clip"),
    ({"template": ""}, "template"),
    ({"slots": {"x": {"type": "enum", "values": ["long", "wide"], "example": "tidy"}}}, "values"),
    ({"slots": {"x": {"type": "enum", "values": ["long", "wide"], "default": "tidy"}}}, "values"),
    ({"slots": {"x": {"type": "enum", "values": ["long", "long"]}}}, "values"),
    ({"slots": {"x": {"type": "number", "example": "long"}}}, "number"),
    ({"slots": {"x": {"type": "number", "default": True}}}, "number"),
])
def test_the_model_refuses_what_section_9_1_does_not_allow(patch, fragment):
    with pytest.raises(ValidationError, match=fragment):
        Recipe.model_validate(front() | patch)


# --- 2. the shipped recipes -------------------------------------------------------------------------------------------------


def test_the_shipped_recipes_load_and_pass_every_hermetic_rule():
    book = load_recipes(ROOT)
    assert book.issues == ()
    assert {r.recipe.id: (r.area, r.recipe.cookbook) for r in book.recipes} == SHIPPED
    assert check_recipes(book, CATALOGUE, root=ROOT) == []


def test_the_shipped_recipes_pass_after_a_json_round_trip():
    """The JSON form (the golden, M7-12's `RecipeEntry.recipe`) writes `example: null`: null is no value, not a value."""
    book = load_recipes(ROOT)
    again = [dataclasses.replace(r, recipe=Recipe.model_validate_json(r.recipe.model_dump_json())) for r in book.recipes]
    assert check_recipes(dataclasses.replace(book, recipes=tuple(again)), CATALOGUE, root=ROOT) == []


def test_the_shipped_content_keeps_the_methodology_review_fixes():
    recipes = {r.recipe.id: r for r in load_recipes(ROOT).recipes}
    ab = recipes["ab_test_readout"].recipe
    assert {"time_column", "planned_days"} <= set(ab.slots)                    # the stop-rule check is not inert
    assert "equally" in ab.good_for[0] and any("unequal" in n for n in ab.not_for)   # SRM is against an equal split
    assert "unequal split" in recipes["ab_test_readout"].body and "95 % at the default" in ab.you_get[0]
    groups = recipes["compare_groups"].recipe
    assert "outcome_name" in groups.slots and "significant" not in groups.template + groups.example_request
    chart = recipes["chart_my_data"].recipe
    assert "empty_period" in chart.slots and "{agg}" not in chart.template and "is zero" in recipes["chart_my_data"].body
    assert "clean" not in recipes["profile_my_data"].recipe.title
    assert "derivation_check" not in recipes                # a text slot cannot carry math.derive_verify's json claims


def test_every_stable_wave_1_cookbook_that_loads_has_a_recipe():
    wave_1 = {"eda.profile", "stats.ab_test", "ml.tabular_classification", "report.analysis_or_slides", "ts.forecast_univariate",
              "knowledge.vault_answer", "data.ingest_files", "db.erd_normalized"}            # M5b section 7's eight
    stable = {i for i in wave_1 if i in CATALOGUE.cookbooks and CATALOGUE.cookbooks[i].spec.status == "stable"}
    assert stable <= {cookbook for _, cookbook in SHIPPED.values()}


def test_the_loader_lists_cookbook_slots_and_example_filterable_by_data_kind():
    tabular = [r.recipe.id for r in load_recipes(ROOT).recipes
               if "tabular" in CATALOGUE.cookbooks[r.recipe.cookbook].spec.match.data_kinds]
    assert sorted(tabular) == ["chart_my_data", "predict_yes_no", "profile_my_data"]
    chart = next(r for r in load_recipes(ROOT).recipes if r.recipe.id == "chart_my_data")
    assert chart.path == "recipes/viz/chart_my_data.md" and chart.recipe.example_request
    assert set(chart.recipe.slots) <= {"dataset", *CATALOGUE.cookbooks["viz.chart"].spec.params}
    assert "## When to use it" in chart.body


# --- 3. every rule fails on its planted bad recipe ---------------------------------------------------------------------------


def test_the_valid_base_recipe_passes(tmp_path):
    write(tmp_path, front())
    assert codes(tmp_path) == []


@pytest.mark.parametrize(("patch", "code"), [
    ({"cookbook": "stats.no_such_cookbook"}, "cookbook_unknown"),
    ({"cookbook": "db.select_engine", "slots": {}, "template": "Pick a database.",
      "example_request": "Which database should I use?"}, "cookbook_not_stable"),
    ({"slots": front()["slots"] | {"colour": {"type": "text", "example": "red"}}}, "slot_not_a_param"),
    ({"slots": {k: v for k, v in front()["slots"].items() if k != "layout"},
      "template": "Compare the groups in {data}."}, "required_param_without_slot"),
    ({"template": front()["template"] + " Unit {unit}."}, "template_slot_undefined"),
    ({"slots": front()["slots"] | {"alpha": {"type": "text", "default": "0.05"}}}, "example_does_not_compile"),
    ({"slots": front()["slots"] | {"layout": {"type": "enum", "values": ["long", "wide"], "required": True}}},
     "example_does_not_compile"),
    ({"example_request": "Plot sales by month from sales.csv as a line chart."}, "example_routes_elsewhere"),
    ({"slots": front()["slots"] | {"layout": {"type": "enum", "values": ["long", "wide", "tidy"], "example": "long"}}},
     "slot_mismatch"),
    ({"slots": front()["slots"] | {"layout": {"type": "number", "example": 3}}}, "slot_mismatch"),
    ({"slots": front()["slots"] | {"paired": {"type": "text", "example": "no"}}}, "slot_mismatch"),
    ({"slots": front()["slots"] | {"paired": {"type": "enum", "values": [True, "maybe"], "example": True}}}, "slot_mismatch"),
    ({"slots": front()["slots"] | {"alpha": {"type": "enum", "values": [0.05], "default": 0.05}}}, "slot_mismatch"),
    ({"cookbook": "math.derive_verify", "slots": {"claims": {"type": "text", "required": True, "example": "d/dx x^2 = 2*x"}},
      "template": "{claims}. Verify it.", "example_request": "Derive the derivative of x^2 and verify it."}, "slot_mismatch"),
])
def test_each_rule_fails_on_its_planted_bad_recipe(tmp_path, patch, code):
    write(tmp_path, front() | patch)
    assert code in codes(tmp_path)


def test_a_tier_below_the_cookbooks_tier_min_fails(tmp_path):
    loaded = CATALOGUE.cookbooks["stats.hypothesis_test"]
    raised = loaded.model_copy(update={"spec": loaded.spec.model_copy(update={"tier_min": "T2"})})
    catalogue = dataclasses.replace(CATALOGUE, cookbooks={**CATALOGUE.cookbooks, "stats.hypothesis_test": raised})
    write(tmp_path, front())
    assert "tier_below_min" in codes(tmp_path, catalogue)
    write(tmp_path, front() | {"tier": "T2"})
    assert "tier_below_min" not in codes(tmp_path, catalogue)


def test_a_deprecated_cookbook_is_a_dangling_recipe(tmp_path):
    loaded = CATALOGUE.cookbooks["stats.hypothesis_test"]
    retired = loaded.model_copy(update={"spec": loaded.spec.model_copy(update={"status": "deprecated"})})
    catalogue = dataclasses.replace(CATALOGUE, cookbooks={**CATALOGUE.cookbooks, "stats.hypothesis_test": retired})
    write(tmp_path, front())
    assert "cookbook_not_stable" in codes(tmp_path, catalogue)


def test_a_table_step_that_gives_no_row_on_the_fixture_profile_fails(tmp_path):
    write(tmp_path, front())
    assert codes(tmp_path, profile={}) == ["table_no_row"]                    # `arms.n_min` has no value
    broken = copy.deepcopy(PROFILE)
    del broken["outcome"]["skew_severe"]
    assert codes(tmp_path, profile=broken) == ["table_no_row"]


@pytest.mark.parametrize(("sections", "text"), [
    (SECTIONS[:4], None),
    (SECTIONS[::-1], None),
    (SECTIONS, body().replace("Some text for Pitfalls.", "")),
])
def test_the_five_sections_must_exist_in_order_and_be_non_empty(tmp_path, sections, text):
    write(tmp_path, front(), text or body(sections))
    assert codes(tmp_path) == ["recipe_sections"]


def test_bad_front_matter_a_wrong_file_name_and_a_repeated_id_are_named(tmp_path):
    write(tmp_path, front() | {"slots": {"x": {"type": "bool"}}}, name="groups")
    assert codes(tmp_path) == ["recipe_invalid"]
    other = tmp_path / "b"
    write(other, front(), name="not_groups")
    assert codes(other) == ["recipe_path"]
    third = tmp_path / "c"
    write(third, front(), area="stats")
    write(third, front(), area="math")
    assert codes(third) == ["recipe_path"]
    (third / "recipes" / "stray.md").write_text("x", encoding="utf-8")
    assert "recipe_path" in codes(third)


@pytest.mark.parametrize("name", ["other.yaml", "other.MD", "other.md.txt"])
def test_a_file_that_is_not_a_md_recipe_is_named_never_skipped(tmp_path, name):
    write(tmp_path, front())
    (tmp_path / "recipes" / "stats" / name).write_text("x", encoding="utf-8")
    book = load_recipes(tmp_path)
    assert [(i.path, i.code) for i in book.issues] == [(f"recipes/stats/{name}", "recipe_path")]
    assert [r.recipe.id for r in book.recipes] == ["groups"]


def test_a_missing_recipes_folder_is_an_error_never_an_empty_pass(tmp_path):
    with pytest.raises(FileNotFoundError, match="recipes"):
        load_recipes(tmp_path)


# --- 4. the command -----------------------------------------------------------------------------------------------------------


def test_the_command_exits_0_on_the_shipped_tree(capsys):
    assert main([]) == 0
    assert f"{len(SHIPPED)} recipes" in capsys.readouterr().out


def test_the_command_exits_1_and_names_each_issue(tmp_path, capsys):
    write(tmp_path, front() | {"cookbook": "stats.no_such_cookbook"})
    assert main([], root=tmp_path, catalogue=CATALOGUE, profile=PROFILE) == 1
    out = capsys.readouterr().out
    assert "recipes/stats/groups.md: cookbook_unknown" in out


# --- 5. --live, with fakes ------------------------------------------------------------------------------------------------------


def fake(tier: str, first: str, drafted: str | None = None):
    seen = []

    async def classify(text: str, attachments: int) -> Classification:
        seen.append(("classify", text, attachments))
        return Classification(tier=tier, confidence=0.9, cookbook_candidates=(CookbookCandidate(id=first, score=0.9),))

    async def draft(text: str, classification: Classification) -> PlannerSelection:
        seen.append(("draft", text, classification.tier))
        return PlannerSelection(tier="T2", cookbooks=(CookbookSelection(id=drafted or first),))
    return classify, draft, seen


def live_codes(tmp_path: Path, data: dict, classify, draft) -> list[str]:
    write(tmp_path, data)
    return sorted(i.code for i in asyncio.run(live_check(load_recipes(tmp_path), CATALOGUE, classify=classify, draft=draft)))


def test_live_a_t1_recipe_passes_on_its_tier_and_first_t1_candidate(tmp_path):
    classify, draft, seen = fake("T1", "stats.hypothesis_test")
    assert live_codes(tmp_path, front(), classify, draft) == []
    assert seen == [("classify", front()["example_request"], 1)]          # one attachment slot; plan.draft is T2's only


@pytest.mark.parametrize(("tier", "first", "code"), [("T2", "stats.hypothesis_test", "live_tier"),
                                                      ("T1", "viz.chart", "live_cookbook")])
def test_live_a_wrong_tier_or_cookbook_fails(tmp_path, tier, first, code):
    classify, draft, _ = fake(tier, first)
    assert code in live_codes(tmp_path, front(), classify, draft)


def test_live_a_t2_recipe_is_drafted_and_the_draft_must_select_its_cookbook(tmp_path):
    classify, draft, seen = fake("T2", "stats.hypothesis_test")
    assert live_codes(tmp_path, front() | {"tier": "T2"}, classify, draft) == []
    assert [s[0] for s in seen] == ["classify", "draft"]
    classify, draft, _ = fake("T2", "stats.hypothesis_test", drafted="stats.ab_test")
    assert live_codes(tmp_path / "x", front() | {"tier": "T2"}, classify, draft) == ["live_cookbook"]


def test_live_an_engine_error_is_named_never_a_rules_fallback(tmp_path):
    from ds_agents import llm

    async def classify(text: str, attachments: int) -> Classification:
        raise llm.EngineDegraded("every engine failed", role="intake.classify", attempts=[], degradation="rules")

    _, draft, _ = fake("T1", "stats.hypothesis_test")
    assert live_codes(tmp_path, front(), classify, draft) == ["live_error"]


def test_live_calls_send_intakes_and_the_planners_messages_through_acomplete(monkeypatch):
    from types import SimpleNamespace

    from ds_agents import cli_cookbook, llm
    from ds_agents.recipes.check import live_calls

    sent = []

    async def acomplete(role, messages, **kwargs):
        sent.append((role, messages, kwargs))
        if role == "intake.classify":
            return SimpleNamespace(parsed={"tier": "T2", "confidence": 0.9, "cookbook_candidates": []}, text="")
        return SimpleNamespace(parsed={"schema_v": 1, "tier": "T2", "cookbooks": [{"id": "stats.ab_test"}]}, text="")

    monkeypatch.setattr(llm, "acomplete", acomplete)
    engines = cli_cookbook._snapshot(cli_cookbook._context())
    classify, draft = live_calls(CATALOGUE, engines)
    text = "Analyse the A/B test in experiment.csv."
    classification = asyncio.run(classify(text, 1))
    assert classification.tier == "T2" and classification.signals["attachments"] == 1
    selection = asyncio.run(draft(text, classification))
    assert [c.id for c in selection.cookbooks] == ["stats.ab_test"]
    (r1, m1, k1), (r2, m2, k2) = sent
    assert (r1, r2) == ("intake.classify", "plan.draft")
    assert "T1 catalogue." in m1[0]["content"] and m1[1]["content"] == text
    assert "T2 catalogue." in m2[0]["content"] and '<data source="request" provenance="owner"' in m2[1]["content"]
    assert text in m2[1]["content"] and k1["engines"] is engines and k2["skip_grounding"] is True


def test_a_recipe_is_checked_against_its_cookbooks_own_fixture_profile():
    cid = "ml.tabular_classification"
    own = fixture_profile(ROOT, cid)
    assert own != PROFILE and own["target"]["type"] == "binary"
    # no own file: the shared one
    assert fixture_profile(ROOT, "stats.hypothesis_test") == PROFILE and fixture_profile(ROOT) == PROFILE
    (loaded,) = [r for r in load_recipes(ROOT).recipes if r.recipe.cookbook == cid]
    assert check_recipes(dataclasses.replace(load_recipes(ROOT), recipes=(loaded,)), CATALOGUE, root=ROOT) == []
    # the shared A/B profile gives cv_select no row: it is the own fixture that makes the rule meaningful
    shared = check_recipes(dataclasses.replace(load_recipes(ROOT), recipes=(loaded,)), CATALOGUE, profile=PROFILE)
    assert {i.code for i in shared} == {"table_no_row"}


def test_a_cookbook_without_its_own_fixture_still_uses_the_shared_profile(tmp_path):
    (tmp_path / "contracts" / "golden").mkdir(parents=True)
    (tmp_path / "contracts" / "golden" / "data_profile.v1.json").write_text('{"shared": true}', encoding="utf-8")
    (tmp_path / "contracts" / "golden" / "data_profile.ml.other.json").write_text('{"own": true}', encoding="utf-8")
    assert fixture_profile(tmp_path, "stats.ab_test") == {"shared": True} == fixture_profile(tmp_path)
    assert fixture_profile(tmp_path, "ml.other") == {"own": True}
    with pytest.raises(ValueError):
        check_recipes(load_recipes(ROOT), CATALOGUE)
