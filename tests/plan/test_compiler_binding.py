"""Compile stage 5's binding of a `requires` entry to a run input of another name (docs/contracts/M4b.md, Revision 29 ruling 2).

Hermetic, on the compile fixture tree: `stats.ab_test` there requires `events` (dataset.tabular), read by its `srm` step. The
order is the run input of that name, then the unique earlier producer (tests/plan/test_compiler.py's earlier-producer test),
then the unique compatible run input; two compatible inputs are C005 naming both, sorted.
"""
from __future__ import annotations

from ds_agents.plan.canonical import plan_digest
from tests.plan.test_compiler import AB, ab_request, codes, compile_, compiled, plan_step, run_input


def test_a_sole_compatible_run_input_binds_whatever_its_name():
    plan = compiled(ab_request(inputs=(run_input("f_2024_sales"),))).plan
    assert plan_step(plan, f"{AB}.srm").inputs[0].source == "run.f_2024_sales"


def test_two_compatible_run_inputs_are_c005_naming_both_sorted():
    result = compile_(ab_request(inputs=(run_input("zeta"), run_input("alpha", sha="c" * 64))))
    assert codes(result) == ["C005"]
    assert result.violations[0].message == (f"{AB}: requires events (dataset.tabular) is unbound: more than one run input is "
                                            "compatible: alpha, zeta")


def test_an_incompatible_run_input_keeps_the_old_c005():
    result = compile_(ab_request(inputs=(run_input("notes", kind="file.blob"),)))
    assert codes(result) == ["C005"]
    assert result.violations[0].message.endswith("is unbound: no input and no earlier cookbook produces")


def test_the_name_binds_before_the_position():
    plan = compiled(ab_request(inputs=(run_input("events"), run_input("f_other", sha="c" * 64)))).plan
    assert plan_step(plan, f"{AB}.srm").inputs[0].source == "run.events"


def test_the_positional_binding_is_deterministic():
    first, second = (compiled(ab_request(inputs=(run_input("f_2024_sales"),))) for _ in range(2))
    assert first.digest == second.digest == plan_digest(first.plan)
