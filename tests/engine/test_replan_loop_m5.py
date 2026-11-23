"""M5-6b: the replan loop, end to end over real pieces (M5-6 finding 9; M5a Revision 19 ruling 2). `pg`; no network, no LLM.

A db.select_engine plan with a pre-registration whose family follows the method choice is compiled (revision 1), auto-approved,
locked past its lock step (revision 2), replanned by the real `PlanReplanner` (revision 3: the next alternative row) and opened as
the reconciler opens a replan (`open_plan_gate(..., parent=locked)`, no review). A replan of the lock revision is compared with
the pre-lock revision (ruling 2): a family that moves only with the choice is "auto" and reaches M5-10's deviation gate in the
scheduler, whose owner approval alone lets `LockPreregistration` through; a family changed as written is a manual plan gate, and
reaches the same deviation gate after the owner approves it. The reconciler itself is not exercised or patched."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from ds_agents.agents.planner import PlanReplanner, ReplanParent
from ds_agents.engine import gates
from ds_agents.engine.actions import LockPreregistration, OpenGate, ReplanFailure, RequestReplan
from ds_agents.engine.gates import apply_lock_revision
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import Fact
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import GateDecision, GatePolicy, GateState
from tests.engine.test_gates import PASSED, Env, plan_gate_of, revisions
from tests.engine.test_schedule import RUN, done, mk_state
from tests.plan.test_compiler import DB, SNAPSHOT, compiled, db_request, make_context, step_of, variant
from tests.plan.test_compiler_m5 import fallback_catalogue

FAMILY = "$steps.select.db_choice.selected.test"
SELECT, ADR = f"{DB}.select", f"{DB}.adr"
POLICY = GatePolicy(auto_approve_max_usd=100, auto_approve_confirmatory=True)


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    e.add_run()
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


@pytest.fixture(autouse=True)
def _no_reviser():
    gates.register_plan_reviser(None)
    yield
    gates.register_plan_reviser(None)


def catalogue(family: str, cv_scheme: str | None = None):
    def edit(d):
        step_of(d, "adr")["requires_lock"] = True
        d["preregistration"] = {"confirmatory_when": "true", "primary_metric": "rows",
                                "hypotheses": [{"id": "H1", "claim": "c", "family": family}]}
        if cv_scheme is not None:
            d["preregistration"]["cv_scheme"] = cv_scheme
    return variant(DB, edit, fallback_catalogue())


def rev1_of(cat):
    request = db_request("T2", rows=10, run_id=RUN)
    plan = compiled(request, catalogue=cat, context=make_context(gate_policy=POLICY)).plan
    assert plan.preregistration is not None
    return plan, request.selection


async def replanned(env, rev1, selection, parent_cat):
    """Rev1 approved and locked (rev2); the real replanner's rev3, opened as the reconciler opens it."""
    env.sql("UPDATE core.runs SET status = 'planning'")
    async with env.tx() as conn:
        assert await gates.open_plan_gate(conn, RUN, rev1, tier="T2", parent=None, review=PASSED) == "auto"
        fact = Fact(step_id=SELECT, output="db_choice", value=rev1.choices[0].model_dump(mode="json"))
        locked = await apply_lock_revision(conn, RUN, rev1, [fact], revision=2)
    assert locked.preregistration is not None and not locked.preregistration.hypotheses[0].family.startswith("$")

    async def load_parent(run, request):
        return ReplanParent(locked, selection, SNAPSHOT, parent_cat)
    request = RequestReplan(revision=2, failures=(ReplanFailure(step_id=ADR, attempt=1, failure="acceptance_failed"),))
    proposal = await PlanReplanner(context=make_context(), load_parent=load_parent)(
        SimpleNamespace(run_id=RUN, revision=locked), request)
    assert (proposal.revision, proposal.parent_revision) == (3, 2) and proposal.reason.startswith("replan")
    async with env.tx() as conn:
        return locked, proposal, await gates.open_plan_gate(conn, RUN, proposal, tier="T2", parent=locked)   # no review


def scheduled(proposal, locked, *, extra=()):
    fact = Fact(step_id=SELECT, output="db_choice", value=proposal.choices[0].model_dump(mode="json"))
    state = mk_state(revision=3, locked=locked.preregistration, steps=[done(proposal, SELECT, "db_choice", rev=3)], facts=[fact],
                     gates=extra)
    return schedule(proposal, state), state


def only_deviation_gate(actions) -> OpenGate:
    (gate,) = [a for a in actions if isinstance(a, OpenGate)]
    assert (gate.gate_kind, gate.default_action, gate.timeout_s, gate.step_id) == ("deviation", "reject", None, ADR)
    assert not [a for a in actions if isinstance(a, LockPreregistration)]
    return gate


def approved(gate: OpenGate) -> GateState:
    sha = digest({"gate_id": gate.gate_id})
    decision = GateDecision(gate_id=gate.gate_id, action="approve", decided_by="owner:1", payload_sha256=sha)
    return GateState(gate_id=gate.gate_id, kind="deviation", step_id=ADR, status="approved", deadline_at=None, decision=decision)


async def test_a_replan_whose_family_moves_with_the_choice_follows_ruling_2_then_reaches_the_deviation_gate(env):
    cat = catalogue(FAMILY)
    rev1, selection = rev1_of(cat)
    locked, proposal, opened = await replanned(env, rev1, selection, cat)
    assert opened == "auto"
    assert (revisions(env)[-1][:2], revisions(env)[-1][3]) == ((3, "approved"), False)
    actions, state = scheduled(proposal, locked)
    gate = only_deviation_gate(actions)
    assert "family" in gate.prompt
    after, _ = scheduled(proposal, locked, extra=[approved(gate)])
    assert [a for a in after if isinstance(a, LockPreregistration)] == [LockPreregistration(revision=3, step_id=ADR)]


async def test_a_replan_that_changes_the_family_as_written_is_manual_and_is_approved_by_the_owner(env):
    parent_cat = catalogue("f1", cv_scheme="$steps.select.db_choice.rule_id")
    rev1, selection = rev1_of(parent_cat)
    # the real catalogue_loader would refuse the changed pinned content (PinnedContentChanged):
    # the fake exercises only the gate rule
    locked, proposal, opened = await replanned(env, rev1, selection, catalogue("f2", cv_scheme="$steps.select.db_choice.rule_id"))
    assert opened == "opened"
    gid, sha = plan_gate_of(env, 3)
    assert (await env.decide(gid, "approve", sha))["code"] == "applied"
    assert revisions(env)[-1][:2] == (3, "approved")
    actions, _ = scheduled(proposal, locked)
    only_deviation_gate(actions)
