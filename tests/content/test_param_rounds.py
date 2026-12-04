"""The `required_if` chains of the shipped cookbooks and the questions they ask (docs/contracts/M4b.md, Revision 29 rulings 1, 3).

Hermetic, on the real `cookbooks/`: every stable cookbook's chain fits in `intake.T1_MAX_PARAM_ROUNDS` rounds (a param with no
`required_if` is level 0, else 1 plus the highest level of the `params.*` its condition reads), and the rounds that
`stats.hypothesis_test` 1.9.0 and `stats.ab_test` 2.1.0 ask.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pytest

from ds_agents.agents import intake
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.compiler import Invalid, NeedsAnswers, compile_plan
from ds_agents.plan.conditions import parse, paths
from tests.plan.test_compiler import CONTEXT, make_request, run_input, select

ROOT = Path(__file__).parents[2]
HYP = "stats.hypothesis_test"
AB = "stats.ab_test"


@lru_cache(maxsize=1)
def real() -> Catalogue:
    return load_catalogue(ROOT)


def levels(spec) -> dict[str, int]:
    found: dict[str, int] = {}

    def level(name: str, seen: tuple[str, ...] = ()) -> int:
        assert name not in seen, f"{spec.id}: required_if cycle {seen + (name,)}"
        if name not in found:
            cond = spec.params[name].required_if
            reads = [] if cond is None else [p.removeprefix("params.") for p in paths(parse(cond)) if p.startswith("params.")]
            found[name] = 0 if cond is None else 1 + max((level(r, seen + (name,)) for r in reads if r in spec.params), default=0)
        return found[name]

    for name in spec.params:
        level(name)
    return found


def test_every_stable_cookbooks_required_if_chain_fits_the_t1_rounds():
    stable = [loaded.spec for _, loaded in sorted(real().cookbooks.items()) if loaded.spec.status == "stable"]
    assert stable
    deepest = {spec.id: max(levels(spec).values(), default=0) for spec in stable}
    assert all(level <= intake.T1_MAX_PARAM_ROUNDS - 1 for level in deepest.values()), deepest
    assert deepest[AB] == 2                                                   # mode, then metric_type, then sd or baseline_rate


def asks(cookbook: str, params: dict, inputs: tuple | None = None) -> set[str]:
    inputs = (run_input("data"),) if inputs is None else inputs
    result = compile_plan(make_request(select((cookbook, params), tier="T1"), inputs=inputs), real(), CONTEXT)
    assert isinstance(result, NeedsAnswers), result
    return {q.param for q in result.questions}


@pytest.mark.parametrize(("first", "second"), [
    ({"paired": False, "layout": "long"}, {"arm_column", "outcome_column"}),
    ({"paired": True, "layout": "long"}, {"arm_column", "outcome_column", "unit_column"}),
    ({"paired": True, "layout": "wide"}, {"value_columns"}),
    ({"paired": False, "layout": "wide"}, {"value_columns"})])
def test_the_hypothesis_tests_layout_columns_are_asked_in_the_second_round(first, second):
    assert asks(HYP, {**first, "outcome_type": "continuous"}) == second


def test_the_ab_design_asks_metric_type_then_its_scale():
    design = {"mode": "design", "mde": 0.02}
    assert asks(AB, design, ()) == {"metric_type", "daily_units"}
    design["daily_units"] = 1000
    assert asks(AB, {**design, "metric_type": "continuous"}, ()) == {"sd"}
    assert asks(AB, {**design, "metric_type": "binary"}, ()) == {"baseline_rate"}


def test_a_baseline_rate_above_one_is_c003():
    request = make_request(select((AB, {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 1.5,
                                        "daily_units": 1000}),
                                  tier="T1"), inputs=())
    result = compile_plan(request, real(), CONTEXT)
    assert isinstance(result, Invalid) and [v.code for v in result.violations] == ["C003"], result
    assert "'baseline_rate'" in result.violations[0].message
