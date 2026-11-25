"""The pre-registration fact `rows_seen_before_lock` (docs/contracts/M7.md section 32.9; M4b Revision 30 item 4; UX-9).

`CompileRequest.rows_seen_before_lock` (default `()`) is copied into the confirmatory `Preregistration` the compiler builds and
nowhere else; at its default it is left out of the digest's payload and of a dump, so every stored digest and IR is unchanged.
A recorded fact is inside the digest: the same request gives the same digest twice, and it differs from the plan without it."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from ds_agents.plan.canonical import plan_digest, plan_payload
from ds_agents.plan.compiler import CompileRequest
from ds_agents.plan.ir import Preregistration
from tests.plan.test_compiler import ab_request, compiled, db_request


def test_the_fields_default_to_empty_and_stay_out_of_the_digest_and_the_dump():
    assert CompileRequest.model_fields["rows_seen_before_lock"].default == ()
    plan = compiled(ab_request()).plan
    assert plan.preregistration is not None and plan.preregistration.rows_seen_before_lock == ()
    assert "rows_seen_before_lock" not in plan_payload(plan)["preregistration"]
    assert "rows_seen_before_lock" not in plan.model_dump(mode="json")["preregistration"]


def test_the_fact_is_copied_into_the_confirmatory_preregistration_sorted_and_inside_the_digest():
    without = compiled(ab_request())
    first = compiled(ab_request(rows_seen_before_lock=("data",)))
    second = compiled(ab_request(rows_seen_before_lock=("data",)))
    assert first.plan.preregistration.rows_seen_before_lock == ("data",)
    assert first.digest == second.digest == plan_digest(first.plan)                     # the same digest twice
    assert first.digest != without.digest                                                # a recorded fact (D7)
    assert plan_payload(first.plan)["preregistration"]["rows_seen_before_lock"] == ["data"]
    unseen = first.plan.preregistration.model_copy(update={"rows_seen_before_lock": ()})
    assert first.plan.model_copy(update={"preregistration": unseen}) == without.plan    # nothing else differs
    unsorted = compiled(ab_request(rows_seen_before_lock=("zeta", "data", "data")))
    assert unsorted.plan.preregistration.rows_seen_before_lock == ("data", "zeta")


def test_a_plan_with_no_preregistration_carries_no_fact():
    plain = compiled(db_request())
    fact = compiled(db_request(rows_seen_before_lock=("data",)))
    assert fact.plan.preregistration is None and fact.digest == plain.digest


def test_a_name_must_be_a_name():
    with pytest.raises(ValidationError):
        ab_request(rows_seen_before_lock=("Not A Name",))
    with pytest.raises(ValidationError):
        Preregistration(primary_metric="m", rows_seen_before_lock=("x/y",))
