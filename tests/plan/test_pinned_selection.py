"""A pinned cookbook is a recorded choice inside the digest, and the late choices a compile leaves (docs/contracts/M7.md §32.6,
§32.7; ADR-0018 3.2, 3.4; UX-7).

- `PlanRevision.selection` is `classified` by default and left out of the digest's payload at its default, so every stored
  digest is unchanged; a T1 `PlannerSelection` whose rationale is `owner_pinned` compiles to `selection: owner_pinned`, which
  is in the payload: the same pinned request gives the same digest twice, and it differs from the classified plan's.
- `late_choices(plan, catalogue)` lists, for each `tables.evaluate` step stage 4 left to run time (its inputs hold a reference),
  the rows whose conditions on the literal inputs do not fail; a condition on a reference can match. No row is picked."""
from __future__ import annotations

from pathlib import Path

from ds_agents.cli_cookbook import IMAGE as PREVIEW_IMAGE
from ds_agents.cli_cookbook import RUN_ID, _context, _snapshot
from ds_agents.plan.canonical import plan_digest, plan_payload
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import CompileRequest, compile_plan, late_choices
from ds_agents.plan.ir import PlanRevision, RunInput
from ds_agents.plan.selection import CookbookSelection, PlannerSelection
from ds_agents.plan.tables import parse_cell
from tests.plan.test_compiler import DB, ab_request, compiled, db_request, fixture_catalogue, make_request, select

ROOT = Path(__file__).resolve().parents[2]
HYP = "stats.hypothesis_test"


def pinned(selection: PlannerSelection) -> PlannerSelection:
    return selection.model_copy(update={"rationale": "owner_pinned"})


def test_selection_defaults_to_classified_and_stays_out_of_the_digest_payload():
    plan = compiled(db_request()).plan
    assert plan.selection == "classified"
    assert "selection" not in plan_payload(plan)
    assert PlanRevision.model_fields["selection"].default == "classified"


def test_a_pinned_t1_selection_is_recorded_inside_the_digest():
    classified = compiled(db_request())
    request = db_request()
    first = compiled(request.model_copy(update={"selection": pinned(request.selection)}))
    second = compiled(request.model_copy(update={"selection": pinned(request.selection)}))
    assert first.plan.selection == "owner_pinned" and plan_payload(first.plan)["selection"] == "owner_pinned"
    assert first.digest == second.digest == plan_digest(first.plan)                     # same inputs, same digest
    assert first.digest != classified.digest                                            # a recorded choice (D7)
    assert first.plan.model_copy(update={"selection": "classified"}) == classified.plan  # nothing else differs


def test_owner_pinned_is_read_only_from_a_t1_selection():
    request = ab_request(tier="T2")                                       # a planner's T2 rationale is model text
    plan = compiled(request.model_copy(update={"selection": pinned(request.selection)})).plan
    assert plan.selection == "classified"


# --- late choices (§32.7) ---------------------------------------------------------------------------------------------------


def test_a_compile_time_choice_leaves_no_late_choice():
    plan = compiled(db_request()).plan
    assert plan.choices and late_choices(plan, fixture_catalogue()) == ()


def test_a_step_whose_inputs_hold_references_lists_every_row_that_can_match_in_table_order():
    catalogue = fixture_catalogue()
    plan = compiled(ab_request()).plan
    (slot,) = late_choices(plan, catalogue)
    step_id, table, candidates = slot
    assert (step_id, table) == ("stats.ab_test.select", "select.csv")
    assert all(not c.choice_id.endswith(":select.csv") for c in plan.choices)          # no row was picked
    assert candidates == (                                                              # n_min and groups are references
        {"rule_id": "small", "out.test": "fisher_exact", "why_not": "too few per arm for a z test"},
        {"rule_id": "multi", "out.test": "chi_square", "why_not": "more than two arms"},
        {"rule_id": "default", "out.test": "z_test", "why_not": "two readings fit: the owner picks"})


def test_a_literal_condition_that_fails_drops_its_row_and_without_out_test_the_first_out_column_is_listed():
    catalogue = fixture_catalogue()
    plan = compiled(db_request(params={"latency": "high"})).plan
    steps = tuple(s.model_copy(update={"args": {**s.args, "inputs": {"task": {"rows": "$steps.x.y.rows", "latency": "high"}}}})
                  if s.tool == "tables.evaluate" else s for s in plan.steps)
    late = plan.model_copy(update={"steps": steps})
    (slot,) = late_choices(late, catalogue)
    assert slot[1] == "engine.csv"
    assert [c["rule_id"] for c in slot[2]] == ["olap", "default"]                      # oltp and latency_first need low
    assert set(slot[2][0]) == {"rule_id", "out.engine", "why_not"} and slot[2][0]["out.engine"] == "duckdb"


def test_a_reference_above_the_condition_path_can_match():
    catalogue = fixture_catalogue()
    plan = compiled(db_request()).plan
    steps = tuple(s.model_copy(update={"args": {**s.args, "inputs": {"task": "$steps.x.y.task"}}})
                  if s.tool == "tables.evaluate" else s for s in plan.steps)
    (slot,) = late_choices(plan.model_copy(update={"steps": steps}), catalogue)
    assert [c["rule_id"] for c in slot[2]] == ["oltp", "olap", "latency_first", "default"]


def test_hypothesis_test_lists_the_selector_rows_its_declared_outcome_type_and_design_allow():
    catalogue = load_catalogue(ROOT)
    context = _context()
    params = {"paired": False, "layout": "long", "outcome_type": "binary", "arm_column": "arm", "outcome_column": "converted"}
    request = CompileRequest(
        run_id=RUN_ID, project="demo", goal="g", data_policy="local_only",
        selection=PlannerSelection(tier="T1", cookbooks=(CookbookSelection(id=HYP, params=params),)),
        inputs=(RunInput(name="sales", kind="dataset.tabular", sha256="5" * 64, alias=f"art://demo/{RUN_ID}/_run/sales"),),
        images={"ds-py": PREVIEW_IMAGE}, engines=_snapshot(context))
    plan = compiled(request, catalogue=catalogue, context=context).plan
    (slot,) = late_choices(plan, catalogue)
    assert slot[:2] == (f"{HYP}.select", "test_selector.csv")
    table = catalogue.tables["test_selector.csv"]
    want = [row["rule_id"] for row in table.rows
            if parse_cell(row["profile.outcome.type"]).matches(True, "binary")
            and parse_cell(row["design.paired"]).matches(True, False)]
    assert [c["rule_id"] for c in slot[2]] == want and want[-1] == "default" and "bin2" in want
    assert all(c["out.test"] == next(r["out.test"] for r in table.rows if r["rule_id"] == c["rule_id"]) for c in slot[2])
    assert compile_plan(request, catalogue, context).plan.choices == ()                 # select is late: nothing picked


def test_an_unknown_table_or_a_non_table_step_is_not_listed():
    catalogue = fixture_catalogue()
    plan = compiled(make_request(select((DB, {"rows": 5}), tier="T1"), inputs=())).plan
    steps = tuple(s.model_copy(update={"args": {**s.args, "table": "nope.csv", "inputs": {"task": "$steps.x.y.task"}}})
                  if s.tool == "tables.evaluate" else s for s in plan.steps)
    assert late_choices(plan.model_copy(update={"steps": steps}), catalogue) == ()
