"""Tests of Classification, PlannerSelection and t1_selection (docs/contracts/M3a.md section 3, M3-1), and of the four
schema files this work package owns (section 9): cookbook.v1.json, skill_pack.v1.json, classification.v1.json and
planner_selection.v1.json.

Hermetic: the catalogue the tests select from is built in memory from the fixture content root under tests/fixtures/cookbooks."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.cookbooks import FREE_DEPENDENCY, FREE_SOURCE, SOURCE, CookbookSpec, LoadedCookbook, StepSpec
from ds_agents.plan.ir import NAME
from ds_agents.plan.selection import Classification, CookbookCandidate, CookbookSelection, PlannerSelection, t1_selection
from ds_agents.plan.skills import PackSpec

from .golden import SCHEMAS

BASIC = Path(__file__).resolve().parents[1] / "fixtures" / "cookbooks" / "basic"


def classification(**fields) -> Classification:
    return Classification(**{"tier": "T1", "confidence": 0.9, **fields})


# --- Classification ----------------------------------------------------------------------------------------------------------


def test_a_classification_has_the_contracts_fields_and_defaults():
    c = classification()
    assert [name for name in Classification.model_fields] == [
        "schema_v",
        "tier",
        "confidence",
        "cookbook_candidates",
        "params",
        "missing_params",
        "risk_flags",
        "route_hints",
        "signals",
        "forced",
        "degraded",
    ]
    assert (c.schema_v, c.tier, c.confidence, c.forced, c.degraded) == (1, "T1", 0.9, False, False)
    assert (c.cookbook_candidates, c.params, c.missing_params, c.risk_flags, c.route_hints, c.signals) == ((), {}, (), (), (), {})


def test_a_classification_takes_every_field():
    c = classification(
        tier="T3",
        confidence=0.4,
        cookbook_candidates=[{"id": "stats.ab_test", "score": 0.8}, {"id": "stats.other", "score": 0.1}],
        params={"stats.ab_test": {"alpha": 0.05, "metrics": ["a", "b"], "nested": {"k": [1, None]}}},
        missing_params=["stats.ab_test.metric"],
        risk_flags=["pii", "paid_action"],
        route_hints=["needs_data"],
        signals={"n_words": 12, "has_table": True, "kinds": ["csv"]},
        forced=True,
        degraded=True,
    )
    assert c.cookbook_candidates == (
        CookbookCandidate(id="stats.ab_test", score=0.8),
        CookbookCandidate(id="stats.other", score=0.1),
    )
    assert c.params["stats.ab_test"]["metrics"] == ("a", "b") and c.params["stats.ab_test"]["nested"] == {"k": (1, None)}
    assert (c.missing_params, c.risk_flags, c.route_hints, c.forced, c.degraded) == (
        ("stats.ab_test.metric",),
        ("pii", "paid_action"),
        ("needs_data",),
        True,
        True,
    )


def test_a_classification_is_frozen_and_closed():
    c = classification()
    with pytest.raises(ValidationError):
        c.tier = "T2"
    with pytest.raises(ValidationError):
        classification(surprise=1)
    with pytest.raises(ValidationError):
        classification(schema_v=2)
    assert classification(schema_v=1) == c


@pytest.mark.parametrize("tier", ["T0", "T1", "T2", "T3"])
def test_the_tier_is_a_run_tier_and_t0_is_a_classification(tier):
    assert classification(tier=tier).tier == tier


@pytest.mark.parametrize("tier", ["T4", "t1", "", None, 1])
def test_a_tier_outside_the_run_tiers_is_refused(tier):
    with pytest.raises(ValidationError):
        classification(tier=tier)


@pytest.mark.parametrize("value", [0, 0.0, 0.5, 1, 1.0])
def test_confidence_and_score_are_in_the_closed_unit_interval(value):
    assert classification(confidence=value).confidence == value
    assert CookbookCandidate(id="a.b", score=value).score == value


@pytest.mark.parametrize("value", [-0.01, 1.01, 2, float("nan"), float("inf"), float("-inf")])
def test_confidence_and_score_outside_it_are_refused(value):
    with pytest.raises(ValidationError):
        classification(confidence=value)
    with pytest.raises(ValidationError):
        CookbookCandidate(id="a.b", score=value)


def test_candidate_ids_are_unique_and_their_order_is_kept():
    ordered = [{"id": "z.last", "score": 0.1}, {"id": "a.first", "score": 0.9}]
    assert [c.id for c in classification(cookbook_candidates=ordered).cookbook_candidates] == ["z.last", "a.first"]
    with pytest.raises(ValidationError, match="unique"):
        classification(cookbook_candidates=[{"id": "a.b", "score": 0.1}, {"id": "a.b", "score": 0.2}])


@pytest.mark.parametrize("field", ["risk_flags", "route_hints"])
def test_risk_flags_and_route_hints_are_names(field):
    assert getattr(classification(**{field: ["ok_name", "x1"]}), field) == ("ok_name", "x1")
    for bad in ("Bad Name", "UPPER", "1x", "", "a.b", "a-b"):
        with pytest.raises(ValidationError):
            classification(**{field: [bad]})


def test_params_and_signals_hold_json_only():
    for bad in (float("nan"), float("inf"), 2**53, -(2**53), object()):
        with pytest.raises(ValidationError):
            classification(params={"a.b": {"x": bad}})
        with pytest.raises(ValidationError):
            classification(signals={"x": bad})
    assert classification(signals={"x": 2**53 - 1}).signals == {"x": 2**53 - 1}
    with pytest.raises(ValidationError):
        classification(params={"a.b": "not a mapping"})


def test_a_classification_round_trips_through_json():
    c = classification(
        cookbook_candidates=[{"id": "a.b", "score": 0.5}], params={"a.b": {"k": [1, {"z": None}]}}, signals={"s": "é"}
    )
    assert Classification.model_validate_json(c.model_dump_json()) == c
    assert Classification.model_validate(json.loads(c.model_dump_json())) == c


# --- PlannerSelection --------------------------------------------------------------------------------------------------------


def free_step(**fields) -> StepSpec:
    return StepSpec(**{"id": "extra", "kind": "free", "title": "One extra step", **fields})


def test_a_planner_selection_has_the_contracts_fields_and_defaults():
    selection = PlannerSelection(tier="T2", cookbooks=[{"id": "a.b"}])
    assert list(PlannerSelection.model_fields) == ["schema_v", "tier", "cookbooks", "free_steps", "rationale"]
    assert (selection.schema_v, selection.tier, selection.free_steps, selection.rationale) == (1, "T2", (), "")
    assert selection.cookbooks == (CookbookSelection(id="a.b", params={}),)
    assert list(CookbookSelection.model_fields) == ["id", "params"]


def test_the_cookbooks_keep_their_link_order_and_their_params():
    selection = PlannerSelection(
        tier="T3", cookbooks=[{"id": "z.last", "params": {"k": [1, 2]}}, {"id": "a.first"}], rationale="why"
    )
    assert [c.id for c in selection.cookbooks] == ["z.last", "a.first"] and selection.cookbooks[0].params == {"k": (1, 2)}
    assert PlannerSelection.model_validate_json(selection.model_dump_json()) == selection


@pytest.mark.parametrize("tier", ["T0", "T4", "", None])
def test_a_selection_tier_is_t1_t2_or_t3(tier):
    with pytest.raises(ValidationError):
        PlannerSelection(tier=tier, cookbooks=[{"id": "a.b"}])


def test_a_selection_needs_one_cookbook_and_unique_ids():
    with pytest.raises(ValidationError):
        PlannerSelection(tier="T2", cookbooks=[])
    with pytest.raises(ValidationError, match="unique"):
        PlannerSelection(tier="T2", cookbooks=[{"id": "a.b"}, {"id": "a.b", "params": {"x": 1}}])


def test_free_steps_are_steps_of_kind_free_only():
    selection = PlannerSelection(tier="T2", cookbooks=[{"id": "a.b"}], free_steps=[free_step()])
    assert selection.free_steps[0].kind == "free" and selection.free_steps[0].id == "extra"
    with pytest.raises(ValidationError, match="free"):
        PlannerSelection(tier="T2", cookbooks=[{"id": "a.b"}], free_steps=[free_step(kind="agent_task", agent="analyst")])
    with pytest.raises(ValidationError, match="free"):
        PlannerSelection(tier="T2", cookbooks=[{"id": "a.b"}], free_steps=[free_step(), free_step(id="two", kind="knowledge")])


def test_a_planner_selection_is_frozen_and_closed():
    selection = PlannerSelection(tier="T1", cookbooks=[{"id": "a.b"}])
    with pytest.raises(ValidationError):
        selection.tier = "T2"
    with pytest.raises(ValidationError):
        PlannerSelection(tier="T1", cookbooks=[{"id": "a.b"}], surprise=1)
    with pytest.raises(ValidationError):
        PlannerSelection(tier="T1", cookbooks=[{"id": "a.b", "surprise": 1}])


# --- t1_selection ------------------------------------------------------------------------------------------------------------


def a_catalogue(tmp_path: Path, **entries: dict) -> Catalogue:
    """The basic catalogue with the one cookbook copied under each given id with the given spec fields (status, tier_min)."""
    root = tmp_path / "root"
    shutil.copytree(BASIC, root)
    base = load_catalogue(root)
    cookbook = base.cookbooks["demo.pick_method"]
    cookbooks: dict[str, LoadedCookbook] = {}
    for cookbook_id, fields in entries.items():
        spec = cookbook.spec.model_copy(update={"id": cookbook_id, **fields})
        cookbooks[cookbook_id] = cookbook.model_copy(update={"spec": spec})
    return dataclasses.replace(base, cookbooks=cookbooks)


def test_t1_selection_takes_the_first_stable_t1_candidate_in_the_classifications_order(tmp_path):
    catalogue = a_catalogue(
        tmp_path,
        **{
            "x.draft": {"status": "draft", "tier_min": "T1"},
            "x.old": {"status": "deprecated", "tier_min": "T1"},
            "x.t2": {"status": "stable", "tier_min": "T2"},
            "x.t3": {"status": "stable", "tier_min": "T3"},
            "x.first": {"status": "stable", "tier_min": "T1"},
            "x.second": {"status": "stable", "tier_min": "T1"},
        },
    )
    c = classification(
        cookbook_candidates=[
            {"id": "x.unknown", "score": 0.99},
            {"id": "x.draft", "score": 0.9},
            {"id": "x.old", "score": 0.8},
            {"id": "x.t2", "score": 0.7},
            {"id": "x.t3", "score": 0.6},
            {"id": "x.second", "score": 0.1},
            {"id": "x.first", "score": 0.5},
        ]
    )
    selection = t1_selection(c, catalogue)
    assert selection == PlannerSelection(
        tier="T1", cookbooks=[CookbookSelection(id="x.second", params={})], rationale="t1:x.second"
    )
    assert (selection.free_steps, selection.schema_v) == ((), 1)


def test_t1_selection_passes_the_classifications_params_for_that_cookbook_only(tmp_path):
    catalogue = a_catalogue(
        tmp_path, **{"x.one": {"status": "stable", "tier_min": "T1"}, "x.two": {"status": "stable", "tier_min": "T1"}}
    )
    params = {"x.one": {"alpha": 0.05, "metrics": ["a"]}, "x.two": {"other": 1}, "x.unrelated": {"z": 1}}
    selection = t1_selection(
        classification(cookbook_candidates=[{"id": "x.one", "score": 0.5}, {"id": "x.two", "score": 0.4}], params=params),
        catalogue,
    )
    assert selection.cookbooks == (CookbookSelection(id="x.one", params={"alpha": 0.05, "metrics": ["a"]}),)
    assert t1_selection(classification(cookbook_candidates=[{"id": "x.two", "score": 0.4}]), catalogue).cookbooks[0].params == {}


@pytest.mark.parametrize(
    "candidates", [[], [{"id": "x.gone", "score": 0.9}], [{"id": "x.draft", "score": 0.9}, {"id": "x.t2", "score": 0.8}]]
)
def test_t1_selection_is_none_when_no_candidate_qualifies_and_never_escalates(tmp_path, candidates):
    catalogue = a_catalogue(
        tmp_path, **{"x.draft": {"status": "draft", "tier_min": "T1"}, "x.t2": {"status": "stable", "tier_min": "T2"}}
    )
    assert t1_selection(classification(cookbook_candidates=candidates), catalogue) is None


def test_t1_selection_looks_only_at_the_candidates_and_the_catalogue(tmp_path):
    catalogue = a_catalogue(tmp_path, **{"x.one": {"status": "stable", "tier_min": "T1"}})
    expected = PlannerSelection(tier="T1", cookbooks=[CookbookSelection(id="x.one")], rationale="t1:x.one")
    for fields in (
        {},
        {"tier": "T3"},
        {"tier": "T0"},
        {"confidence": 0.0},
        {"forced": True},
        {"degraded": True},
        {"risk_flags": ["pii"]},
    ):
        assert t1_selection(classification(cookbook_candidates=[{"id": "x.one", "score": 0.0}], **fields), catalogue) == expected


def test_t1_selection_does_not_change_its_inputs(tmp_path):
    catalogue = a_catalogue(tmp_path, **{"x.one": {"status": "stable", "tier_min": "T1"}})
    c = classification(cookbook_candidates=[{"id": "x.one", "score": 0.5}], params={"x.one": {"k": 1}})
    before = c.model_dump_json()
    selection = t1_selection(c, catalogue)
    selection.cookbooks[0].params["k"] = 2  # a dict in a frozen model is still a dict
    assert c.model_dump_json() == before


def test_t1_selection_works_on_the_loaded_fixture_cookbook(tmp_path):
    root = tmp_path / "root"
    shutil.copytree(BASIC, root)
    catalogue = load_catalogue(root)
    spec = catalogue.cookbooks["demo.pick_method"].spec
    assert (spec.status, spec.tier_min) == ("stable", "T1")
    assert (
        t1_selection(classification(cookbook_candidates=[{"id": "demo.pick_method", "score": 0.7}]), catalogue).rationale
        == "t1:demo.pick_method"
    )


# --- the four schemas of this work package -----------------------------------------------------------------------------------

GENERATORS = {
    "cookbook": lambda: CookbookSpec.model_json_schema(),
    "skill_pack": lambda: PackSpec.model_json_schema(),
    "classification": lambda: Classification.model_json_schema(),
    "planner_selection": lambda: PlannerSelection.model_json_schema(),
}


def serialise(schema: dict) -> bytes:
    return (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


@pytest.mark.parametrize("name", GENERATORS)
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"{name}.v1.json"
    expected = serialise(GENERATORS[name]())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


@pytest.mark.parametrize("name", GENERATORS)
def test_a_schema_file_is_ascii_with_one_final_newline_and_sorted_keys(name):
    data = (SCHEMAS / f"{name}.v1.json").read_bytes().replace(b"\r\n", b"\n")
    text = data.decode("ascii")
    assert text.endswith("}\n") and not text.endswith("\n\n")
    parsed = json.loads(text)
    assert json.dumps(parsed, indent=2, sort_keys=True, ensure_ascii=True) + "\n" == text


def test_the_schemas_close_their_objects_and_name_the_nested_models():
    cookbook = GENERATORS["cookbook"]()
    assert cookbook["additionalProperties"] is False and {"id", "version", "steps", "budgets", "changelog"} <= set(
        cookbook["required"]
    )
    assert {"StepSpec", "ParamSpec", "BudgetSpec", "AskSpec", "AcceptanceSpec", "EtaSpec"} <= set(cookbook["$defs"])
    pack = GENERATORS["skill_pack"]()
    assert pack["additionalProperties"] is False and set(pack["required"]) == {"name", "version", "description", "provides"}
    assert pack["properties"]["name"]["pattern"] == r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$" and "Provides" in pack["$defs"]
    selection = GENERATORS["planner_selection"]()
    assert selection["additionalProperties"] is False and selection["properties"]["schema_v"]["const"] == 1
    assert selection["properties"]["tier"]["enum"] == ["T1", "T2", "T3"] and selection["properties"]["cookbooks"]["minItems"] == 1
    cls = GENERATORS["classification"]()
    assert cls["additionalProperties"] is False and set(cls["required"]) == {"tier", "confidence"}
    assert cls["properties"]["tier"]["enum"] == ["T0", "T1", "T2", "T3"]
    assert cls["properties"]["confidence"]["minimum"] == 0 and cls["properties"]["confidence"]["maximum"] == 1



# --- the reference patterns, read from the committed cookbook.v1.json only (no model, no jsonschema) --------------------------


def step_def() -> dict:
    return json.loads((SCHEMAS / "cookbook.v1.json").read_bytes().decode("ascii"))["$defs"]["StepSpec"]


def schema_refuses(step: dict) -> bool:
    """Evaluates the if/then/else of StepSpec's def: the branch by `kind == "free"`, then each pattern on each string
    depends_on item and each string inputs[].from. A pattern missing from the file is an error, never a pass."""
    definition = step_def()
    free = step.get("kind") == definition["if"]["properties"]["kind"]["const"]
    branch = definition["then" if free else "else"]["properties"]
    dependency = branch["depends_on"]["items"]["pattern"]
    source = branch["inputs"]["items"]["properties"]["from"]["pattern"]
    bad = [d for d in step.get("depends_on", []) if isinstance(d, str) and not re.search(dependency, d)]
    bad += [i["from"] for i in step.get("inputs", []) if isinstance(i.get("from"), str) and not re.search(source, i["from"])]
    return bool(bad)


def test_the_step_def_carries_the_reference_patterns_of_the_module():
    definition = step_def()
    assert definition["if"] == {"properties": {"kind": {"const": "free"}}, "required": ["kind"]}
    for branch, dependency, source in (("then", FREE_DEPENDENCY, FREE_SOURCE), ("else", NAME, SOURCE)):
        properties = definition[branch]["properties"]
        assert properties["depends_on"]["items"]["pattern"] == dependency
        assert properties["inputs"]["items"]["properties"]["from"]["pattern"] == source


def test_a_cookbook_step_with_a_dotted_depends_on_is_refused_by_the_schema():
    assert schema_refuses({"kind": "agent_task", "depends_on": ["a.b"]})
    assert not schema_refuses({"kind": "agent_task", "depends_on": ["a_b"]})


def test_a_cookbook_step_input_from_without_a_dot_is_refused_by_the_schema():
    assert schema_refuses({"kind": "agent_task", "inputs": [{"name": "x", "from": "step"}]})
    assert not schema_refuses({"kind": "agent_task", "inputs": [{"name": "x", "from": "step.out"}]})


@pytest.mark.parametrize("bad", ["A-b", ".x"])
def test_a_free_step_with_a_bad_id_in_depends_on_is_refused_by_the_schema(bad):
    assert schema_refuses({"kind": "free", "depends_on": [bad]})


def test_a_free_step_with_dotted_plan_ids_is_accepted_by_the_schema():
    step = {"kind": "free", "depends_on": ["stats.ab_test.analyze"],
            "inputs": [{"name": "x", "from": "stats.ab_test.analyze.result"}]}
    assert not schema_refuses(step)


@pytest.mark.parametrize("kind", ["free", "agent_task"])
def test_an_input_with_a_null_from_is_accepted_by_the_schema(kind):
    assert not schema_refuses({"kind": kind, "inputs": [{"name": "x", "from": None}]})
