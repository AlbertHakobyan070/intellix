"""M5-6's changes to the plan reviser (docs/contracts/M5a.md §13 M5-6 row, Revisions 3, 4 and 5).

`revise` over a T2 plan compiled from the compile fixture catalogue (tests/plan/test_compiler.py's world): it keeps `Pins.prompts`
(M5-D3), compiles under the parent's own `gate_policy` (a run's policy never changes mid-run), and passes every recorded choice
whose `decided_by` is not `table`, so an owner's rule override or a replan record survives an edit and a resolved tie does not
come back as `NeedsChoice`. A `NeedsChoice` the recompile still gives is returned to the caller (the gate refuses it)."""
from __future__ import annotations

import json

import pytest

from ds_agents.engine.plan_reviser import revise
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.compiler import Compiled, NeedsChoice
from ds_agents.plan.ir import GatePolicy
from ds_agents.plan.tables import resolved
from tests.plan.test_compiler import CONTEXT, DB, RUN, SNAPSHOT, compiled, db_request, make_context, recorded
from tests.plan.test_compiler_m5 import (
    LATENCY_FIRST,
    OWNER,
    built_olap,
    fallback_catalogue,
    olap,
    open_tie,
    tie_request,
)

PROMPTS = {"protocol": "1" * 64, "charter:analyst": "2" * 64, "charter:planner": "4" * 64}
REPLAN = f"replan:{DB}.adr:2"


class Cur:
    def __init__(self, row) -> None:
        self.row = row

    async def fetchone(self):
        return self.row


class Conn:
    """Answers the reviser's lookup of the run's recorded `selection` artifact."""

    def __init__(self, sha: str) -> None:
        self.sha = sha

    async def execute(self, sql, params=()):
        return Cur((self.sha,))


class Blobs:
    def __init__(self, items: dict[str, bytes]) -> None:
        self.items = items

    async def get_bytes(self, sha: str) -> bytes:
        return self.items[sha]


def world(request, plan):
    """The connection and blob store `revise` reads for a plan compiled from `request`: its selection and engines snapshot."""
    selection = request.selection.model_dump_json().encode()
    snapshot = json.dumps(SNAPSHOT.model_dump(mode="json", exclude={"resolved_at"})).encode()
    return Conn("5" * 64), Blobs({"5" * 64: selection, plan.pins.engines_snapshot: snapshot})


async def edit(request, plan, changes, *, catalogue=None, policy=None):
    conn, blobs = world(request, plan)
    from tests.plan.test_compiler import fixture_catalogue
    return await revise(conn, RUN, plan, changes, catalogue=catalogue or fixture_catalogue(), policy=policy or CONTEXT,
                        blobs=blobs)


SAME = {"params": {DB: {"rows": 500_000}}}


async def test_an_edit_keeps_the_parents_prompt_pins():
    pick = resolved(open_tie(), chosen="duckdb", decided_by="owner", rationale=OWNER)
    request = tie_request(choices=(pick,), prompts=PROMPTS)
    plan = compiled(request).plan
    assert plan.pins.prompts
    result = await edit(request, plan, SAME)
    assert isinstance(result, Compiled) and result.plan.pins.prompts == plan.pins.prompts


async def test_an_edit_that_leaves_a_resolved_ties_inputs_unchanged_is_no_needs_choice():
    pick = resolved(open_tie(), chosen="duckdb", decided_by="owner", rationale=OWNER)
    request = tie_request(choices=(pick,))
    plan = compiled(request).plan
    result = await edit(request, plan, SAME)
    assert isinstance(result, Compiled) and result.plan.choices == (pick,)
    assert (result.plan.revision, result.plan.parent_revision, result.plan.reason) == (2, 1, "edit")


async def test_an_edit_that_changes_the_ties_inputs_is_not_silently_re_resolved():
    pick = resolved(open_tie(), chosen="duckdb", decided_by="owner", rationale=OWNER)
    request = tie_request(choices=(pick,))
    plan = compiled(request).plan
    result = await edit(request, plan, {"params": {DB: {"latency": "low"}}})
    assert not isinstance(result, Compiled) or result.plan.choices[0].decided_by == "owner"


async def test_a_tie_the_parent_never_resolved_comes_back_as_needs_choice_for_the_gate_to_refuse():
    request = tie_request()
    parent = compiled(db_request("T2", rows=500_000, params={"latency": "high"}, choices=(
        resolved(open_tie(), chosen="duckdb", decided_by="llm", rationale="llm:method.select@" + "a" * 64),)))
    assert parent.plan.choices
    result = await edit(request, parent.plan.model_copy(update={"choices": ()}), SAME)
    assert isinstance(result, NeedsChoice) and result.choices[0].choice_id


async def test_an_edit_keeps_an_owners_rule_override():
    override = recorded(built_olap(), decided_by="owner", rule_or_rationale=OWNER, **LATENCY_FIRST)
    request = olap(choices=(override,))
    plan = compiled(request).plan
    result = await edit(request, plan, {"params": {DB: {"rows": 2_000_000}}})
    assert isinstance(result, Compiled) and result.plan.choices == (override,)


async def test_an_edit_keeps_a_replan_record():
    catalogue = fallback_catalogue()
    (built,) = compiled(db_request("T2", rows=10), catalogue=catalogue).plan.choices
    replan = recorded(built, decided_by="replan", rule_or_rationale=REPLAN, selected={**built.selected, "test": "approx_test"})
    request = db_request("T2", rows=10, choices=(replan,))
    plan = compiled(request, catalogue=catalogue).plan
    result = await edit(request, plan, {"params": {DB: {"rows": 10}}}, catalogue=catalogue)
    assert isinstance(result, Compiled) and result.plan.choices == (replan,)


async def test_an_edit_compiles_with_the_parents_gate_policy_not_the_contexts_current_one():
    parent_policy = GatePolicy(auto_approve_max_usd=0.5, auto_approve_confirmatory=True)
    request = db_request("T1", rows=10, params={"latency": "low"})
    plan = compiled(request, context=make_context(gate_policy=parent_policy)).plan
    assert plan.policy == parent_policy
    now = make_context(gate_policy=GatePolicy(auto_approve_max_usd=9.0))
    result = await edit(request, plan, {"params": {DB: {"rows": 11}}}, policy=now)
    assert isinstance(result, Compiled) and result.plan.policy == parent_policy
    again = await edit(request, plan, {"params": {DB: {"rows": 11}}}, policy=now)
    assert plan_digest(again.plan) == plan_digest(result.plan)


@pytest.mark.parametrize("prompts", [{}, PROMPTS])
async def test_an_edit_of_a_plan_with_or_without_prompt_pins_keeps_them_equal(prompts):
    request = db_request("T1", rows=10, params={"latency": "low"}, prompts=prompts)
    plan = compiled(request).plan
    result = await edit(request, plan, {"params": {DB: {"rows": 11}}})
    assert result.plan.pins.prompts == plan.pins.prompts
