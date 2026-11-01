"""Result schema: golden fixture round-trip, rejection of bad input, decide() outcomes, exported JSON Schema."""
import json
from pathlib import Path

import pytest
from harness.results import SCHEMA_PATH, BakeoffResult, CriterionResult, decide, export_schema
from pydantic import ValidationError

FIX = Path(__file__).parent / "fixtures"
EXAMPLE = json.loads((FIX / "result_example.json").read_text(encoding="utf-8"))


def _result(proto, fail=(), loc=1000, scale=1.0):
    d = json.loads(json.dumps(EXAMPLE))
    d.update(proto=proto, time_scale=scale)
    d["loc"]["loc"] = loc
    for c in d["criteria"]:
        if c["id"] in fail:
            c["status"] = "fail"
    return BakeoffResult.model_validate(d)


def test_golden_fixture_round_trips():
    r = BakeoffResult.model_validate(EXAMPLE)
    assert json.loads(r.model_dump_json()) == EXAMPLE
    assert [c.id for c in r.criteria] == list(range(1, 12))


@pytest.mark.parametrize("mutate", [
    lambda d: d["criteria"].pop(),                                            # only 10 criteria
    lambda d: d["criteria"].reverse(),                                        # not ascending
    lambda d: d["criteria"].__setitem__(10, {**d["criteria"][9]}),            # duplicate id 10, no 11
    lambda d: d["criteria"][0].update(status="passed"),
    lambda d: d["criteria"][0].update(id=12),
    lambda d: d.update(schema_version=2),
    lambda d: d.update(proto="temporal"),
    lambda d: d.update(started_at="2026-11-02T08:00:00"),                     # naive timestamp
    lambda d: d["loc"].pop("loc"),
    lambda d: d["criteria"][0].update(measurements={"k": [1]}),
])
def test_bad_input_is_rejected(mutate):
    d = json.loads(json.dumps(EXAMPLE))
    mutate(d)
    with pytest.raises(ValidationError):
        BakeoffResult.model_validate(d)


def test_criterion_result_defaults():
    c = CriterionResult(id=1, name="n", status="n/a", evidence="e")
    assert c.measurements == {} and c.log is None


CASES = json.loads((FIX / "decide_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_decide_from_golden_cases(case):
    d, lg = case["dbos"], case["langgraph"]
    assert decide(_result("dbos", d["fail"], d["loc"]), _result("langgraph", lg["fail"], lg["loc"])) == case["expected"]


def test_the_golden_cases_cover_all_four_outcomes():
    assert {c["expected"] for c in CASES} == {"dbos", "langgraph", "reconciler", "undecided"}


def test_decide_loc_boundary_and_na_is_not_a_pass():
    assert decide(_result("dbos", [5]), _result("langgraph", [], 1250)) == "langgraph"
    assert decide(_result("dbos", [5]), _result("langgraph", [], 1251)) == "undecided"
    dbos = _result("dbos")
    dbos.criteria[7].status = "n/a"                                           # criterion 8 not run -> not a pass
    assert decide(dbos, _result("langgraph", [], 1000)) == "langgraph"


def test_decide_rejects_results_that_do_not_count():
    with pytest.raises(ValueError, match="time_scale"):
        decide(_result("dbos", scale=0.01), _result("langgraph"))
    with pytest.raises(ValueError, match="protos"):
        decide(_result("langgraph"), _result("dbos"))


def test_schema_json_equals_the_exported_schema():
    assert SCHEMA_PATH.read_text(encoding="utf-8") == export_schema()
    assert json.loads(export_schema())["title"] == "BakeoffResult"
