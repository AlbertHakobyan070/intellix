"""A param's `forbidden_if` (docs/contracts/M3a.md section 2.4, the lead's note of 2026-11-26).

`forbidden_if` is a condition over params, in the language and evaluation of `required_if`. When it holds and the request
(the selection or the answers) gives the param a non-null value, the compiler refuses with C003 and names the param, never the
value; a null or absent value passes. It is not part of the "exactly one of required, required_if, default" rule. A param whose
`required_if` and `forbidden_if` can both hold is a load-time L004 where the loader can enumerate the params they read (enum
and bool params only). The digest is over the parsed front matter, so it moves only for a cookbook that declares the key."""
from __future__ import annotations

import pytest

from ds_agents.plan.compiler import Compiled

from .test_compiler import AB, ab_request, codes, compile_, compiled, variant
from .test_loader import GOOD, edit, expect, load

REVIEWER = "reviewer: {type: string, required_if: \"params.mode == 'careful'\","


def _forbid(param: str, condition: str):
    def change(data: dict) -> None:
        data["params"][param]["forbidden_if"] = condition
    return variant(AB, change)


# --- the compiler ------------------------------------------------------------------------------------------------------------


def test_a_value_the_condition_forbids_is_c003_naming_the_param_and_not_the_value():
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    result = compile_(ab_request(params={"sided": "one_greater", "planned_ratios": [0.25, 0.75]}), catalogue)
    assert codes(result) == ["C003"]
    message = result.violations[0].message
    assert message == "stats.ab_test: param 'planned_ratios' is set, which params.sided != 'two' forbids", message
    assert "0.25" not in message and "0.75" not in message


def test_an_answer_is_refused_like_a_selection_value():
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    result = compile_(ab_request(params={"sided": "one_less"}, answers={AB: {"planned_ratios": [0.5, 0.5]}}), catalogue)
    assert codes(result) == ["C003"] and "'planned_ratios' is set" in result.violations[0].message


def test_a_value_passes_when_the_condition_does_not_hold():
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    plan = compiled(ab_request(params={"planned_ratios": [0.5, 0.5]}), catalogue=catalogue).plan
    assert list(plan.params[AB]["planned_ratios"]) == [0.5, 0.5]


@pytest.mark.parametrize("extra", [
    {"params": {"sided": "one_greater"}},                                        # absent
    {"params": {"sided": "one_greater", "planned_ratios": None}},                 # a selection null supplies nothing
    {"params": {"sided": "one_greater"}, "answers": {AB: {"planned_ratios": None}}},     # an answer null is a null value
])
def test_a_null_or_absent_value_passes(extra):
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    plan = compiled(ab_request(**extra), catalogue=catalogue).plan
    assert plan.params[AB]["planned_ratios"] is None


def test_a_default_is_not_a_value_the_request_gives():
    catalogue = _forbid("horizon", "params.stop_rule == 'fixed_horizon'")
    assert compiled(ab_request(), catalogue=catalogue).plan.params[AB]["horizon"] == 7
    assert codes(compile_(ab_request(params={"horizon": 7}), catalogue)) == ["C003"]


def test_an_invalid_controlling_value_is_reported_not_the_param_it_guards():
    """`planned_ratios` sorts before `sided`: the check runs after every value is valid, so the bad `sided` is the error."""
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    result = compile_(ab_request(params={"sided": "Two", "planned_ratios": [0.5, 0.5]}), catalogue)
    assert codes(result) == ["C003"]
    message = result.violations[0].message
    assert "param 'sided'" in message and "'planned_ratios' is set" not in message, message


def test_forbidden_if_compiles_deterministically():
    catalogue = _forbid("planned_ratios", "params.sided != 'two'")
    results = [compiled(ab_request(params={"planned_ratios": [0.5, 0.5]}), catalogue=catalogue) for _ in range(3)]
    assert len({r.digest for r in results}) == 1 and isinstance(results[0], Compiled)


# --- the loader ----------------------------------------------------------------------------------------------------------------


def test_forbidden_if_combines_with_a_default_and_is_not_part_of_the_exactly_one_rule(tmp_path):
    size = "size: {type: int, min: 1, default: 10,"
    text = edit(size, size + " forbidden_if: \"params.mode == 'fast'\",")
    assert load(tmp_path, text).spec.params["size"].forbidden_if == "params.mode == 'fast'"
    alone = edit("size: {type: int, min: 1, default: 10,", "size: {type: int, min: 1, forbidden_if: \"params.mode == 'fast'\",")
    expect(tmp_path / "alone", alone, [("L004", "size:", 1, "exactly one of")])


def test_the_digest_moves_only_for_a_cookbook_that_declares_forbidden_if(tmp_path):
    base = load(tmp_path / "a")
    declared = load(tmp_path / "b", edit(REVIEWER, REVIEWER + " forbidden_if: \"params.mode == 'fast'\","))
    assert load(tmp_path / "c").digest == base.digest and declared.digest != base.digest
    assert "forbidden_if" not in base.front_matter["params"]["reviewer"]


@pytest.mark.parametrize("condition,fragment", [
    ("run.tier == 'T1'", "`forbidden_if` condition cannot read"),
    ("params.nope == 1", "does not name a declared param"),
    ("params.mode = 'fast'", "expected"),
])
def test_forbidden_if_is_a_condition_over_declared_params_l006(tmp_path, condition, fragment):
    text = edit(REVIEWER, REVIEWER + f" forbidden_if: \"{condition}\",")
    expect(tmp_path, text, [("L006", "forbidden_if", 1, fragment)])


def test_a_required_if_and_a_forbidden_if_that_can_both_hold_are_l004(tmp_path):
    text = edit(REVIEWER, REVIEWER + " forbidden_if: \"params.mode != 'fast'\",")
    expect(tmp_path, text, [("L004", "forbidden_if", 1, "can both hold")])


def test_disjoint_required_if_and_forbidden_if_load(tmp_path):
    text = edit(REVIEWER, REVIEWER + " forbidden_if: \"params.mode == 'fast'\",")
    assert load(tmp_path, text).spec.params["reviewer"].forbidden_if == "params.mode == 'fast'"


def test_the_overlap_is_not_checked_when_a_condition_reads_a_param_that_is_not_enum_or_bool(tmp_path):
    """The documented limit: only enum and bool params are enumerated; `size > 5` cannot be, so the load passes."""
    text = edit(REVIEWER, REVIEWER + " forbidden_if: \"params.mode == 'careful' and params.size > 5\",")
    assert load(tmp_path, text).spec.params["reviewer"].forbidden_if is not None


def test_the_good_fixture_still_loads_without_issues(tmp_path):
    assert GOOD.count("forbidden_if") == 0 and load(tmp_path).spec.params["reviewer"].forbidden_if is None
