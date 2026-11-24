"""M5-6, the gates half (docs/contracts/M5a.md §10.2 to §10.4, Revisions 6 and 8, M5-3 ruling 20).

Pure: `_reviewed`, `_replan_within`, the plan payload's critic fields, a replan that changes a confirmatory family reaching
M5-10's deviation gate. `pg` (M1's throwaway databases): auto-approval with and without a review, a replan opened as the
reconciler opens it (T2, no review), the report gate's deadline, card and expiry, `plan.deviation` on a deviation approval, and
the refusal of an edit whose recompile ties. M3b's and M4b's gate tests are in test_gates.py and stay as they are."""
from __future__ import annotations

from decimal import Decimal

import pytest

from ds_agents.checks.models import CriticFinding, CriticVerdict
from ds_agents.engine import gates
from ds_agents.engine.actions import OpenGate
from ds_agents.engine.gates import DeviationBody, GatePayload, ReportBody
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import LOCK_REASON, Fact, gate_id, lock_revision
from ds_agents.events.models import EVENT_MODELS
from ds_agents.plan.compiler import NeedsChoice
from ds_agents.plan.ir import Budget, GatePolicy, Hypothesis, MethodChoice, Preregistration, ToolGrant
from tests.engine.test_gates import (
    PLAN_PARAMS,
    Env,
    free,
    gated_plan,
    plan_gate_of,
    reviser,
    revisions,
)
from tests.engine.test_schedule import FACT, RUN, lock_plan, mk_plan, mk_state, mk_step

AUC = Preregistration(primary_metric="auc", hypotheses=(Hypothesis(id="H1", claim="c", family="f1"),))
CONFIRMATORY = Preregistration(primary_metric="auc")


def other_family() -> Preregistration:
    return Preregistration(primary_metric="auc", hypotheses=(Hypothesis(id="H1", claim="c", family="f2"),))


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


def verdict(status="pass", *texts: str) -> CriticVerdict:
    findings = tuple(CriticFinding(id=f"f{i}", dimension=None, severity="major", text=t) for i, t in enumerate(texts))
    return CriticVerdict(stage="plan", rubric="agents/charters/critic.plan.md", status=status,
                         score=None if status == "unreviewed" else 0.9, findings=findings, judge=None, same_family=False)


def plan_at(usd: float, *, reason="replan:t.a:acceptance_failed", revision=2, prereg=None, grant=None, policy=None):
    step = mk_step("t.a", usd=usd, confirmatory=prereg is not None)
    if grant:
        step = step.model_copy(update={"tools": (ToolGrant(name=grant, level="L3"),), "side_effect_max": "L3"})
    plan = mk_plan(step, revision=revision, parent=revision - 1 if revision > 1 else None, reason=reason, prereg=prereg)
    return plan.model_copy(update={"budgets": Budget(usd=usd, tokens=0, wall_s=0),
                                   "policy": policy or GatePolicy(auto_approve_max_usd=100)})


# --- §10.2: _replan_within and _reviewed (pure) ---------------------------------------------------------------------------------


def test_the_growth_constant_is_one_and_a_half():
    assert gates.REPLAN_AUTO_GROWTH == Decimal("1.5")


@pytest.mark.parametrize(("usd", "within"), [(1.5, True), (1.51, False), (1.0, True), (0.2, True)])
def test_replan_within_budget_growth(usd, within):
    assert gates._replan_within(plan_at(usd), plan_at(1.0, reason="approved", revision=1)) is within


def test_a_new_l3_tool_in_a_replan_is_not_within_and_an_old_one_is():
    parent = plan_at(1.0, reason="approved", revision=1, grant="warehouse.write")
    assert gates._replan_within(plan_at(1.0, grant="warehouse.write"), parent) is True
    assert gates._replan_within(plan_at(1.0, grant="warehouse.other"), parent) is False
    assert gates._replan_within(plan_at(1.0, grant="warehouse.write"), plan_at(1.0, reason="approved", revision=1)) is False


def test_replan_within_is_true_for_a_plan_that_is_no_replan():
    parent = plan_at(1.0, reason="approved", revision=1)
    assert gates._replan_within(plan_at(50.0, reason="t2"), parent) is True
    assert gates._replan_within(plan_at(50.0, reason="t2"), None) is True


def test_a_replan_with_no_parent_is_not_within():
    assert gates._replan_within(plan_at(1.0), None) is False


def test_reviewed_is_true_at_t1_whatever_the_review():
    assert gates._reviewed(plan_at(1.0, reason="t1"), "T1", None, None) is True


@pytest.mark.parametrize(("status", "ok"), [("pass", True), ("revise", False), ("fail", False), ("unreviewed", False)])
def test_reviewed_at_t2_needs_a_passing_review(status, ok):
    plan = plan_at(1.0, reason="t2")
    assert gates._reviewed(plan, "T2", verdict(status), None) is ok
    assert gates._reviewed(plan, "T3", verdict(status), None) is ok
    assert gates._reviewed(plan, "T2", None, None) is False


def test_a_confirmatory_plan_with_a_passing_review_needs_the_policy():
    plan = plan_at(1.0, reason="t2", prereg=CONFIRMATORY)
    assert gates._reviewed(plan, "T2", verdict("pass"), None) is False
    allowed = plan.model_copy(update={"policy": GatePolicy(auto_approve_max_usd=100, auto_approve_confirmatory=True)})
    assert gates._reviewed(allowed, "T2", verdict("pass"), None) is True
    no_confirmatory_step = plan.model_copy(update={"steps": (mk_step("t.a"),)})
    assert gates._reviewed(no_confirmatory_step, "T2", verdict("pass"), None) is True


def test_a_t2_replan_is_reviewed_exactly_when_its_preregistration_equals_the_parents():
    parent = plan_at(1.0, reason="approved", revision=1, prereg=AUC)
    same = plan_at(1.0, prereg=AUC)
    changed = plan_at(1.0, prereg=other_family())
    assert gates._reviewed(same, "T2", None, parent) is True
    assert gates._reviewed(changed, "T2", None, parent) is False
    assert gates._reviewed(plan_at(1.0), "T2", None, plan_at(1.0, reason="approved", revision=1)) is True      # both None
    assert gates._reviewed(same, "T2", None, None) is False


def locked_rev1():
    policy = GatePolicy(auto_approve_max_usd=100, auto_approve_confirmatory=True)
    return lock_plan().model_copy(update={"policy": policy, "budgets": Budget(usd=0, tokens=0, wall_s=0)})


def test_a_replan_of_the_lock_revision_is_reviewed_against_the_pre_lock_preregistration():
    rev1 = lock_plan().model_copy(update={"policy": GatePolicy(auto_approve_max_usd=100, auto_approve_confirmatory=True)})
    locked = lock_revision(rev1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=2)
    rev3 = rev1.model_copy(update={"revision": 3, "parent_revision": 2, "reason": "replan:t.l:acceptance_failed"})
    assert gates._reviewed(rev3, "T2", None, rev1) is True
    assert gates._reviewed(rev3, "T2", None, locked) is False


def test_the_plan_payload_carries_the_status_and_the_findings_texts():
    plan = gated_plan()
    body = gates.plan_gate_payload(plan, None, review=verdict("fail", "the power is low", "no holdout")).body
    assert body.critic_status == "fail" and body.critic_notes == ("the power is low", "no holdout")
    bare = gates.plan_gate_payload(plan, None).body
    assert bare.critic_status is None and bare.critic_notes == ()


def test_a_replan_that_changes_a_confirmatory_family_reaches_the_deviation_gate():
    locked = AUC
    changed = Preregistration(primary_metric="auc", hypotheses=(Hypothesis(id="H1", claim="c", family="f2"),))
    plan = mk_plan(mk_step("t.a"), mk_step("t.l", requires_lock=True, confirmatory=True), revision=2, parent=1,
                   reason="replan:t.a:acceptance_failed", prereg=changed)
    (action,) = schedule(plan, mk_state(revision=2, locked=locked))
    assert isinstance(action, OpenGate) and action.gate_kind == "deviation" and "family" in action.prompt


# --- §10.2: the gate decides auto-approval with the review (pg) -----------------------------------------------------------------


async def approved_first(env, *, revision_1):
    """Revision 1, auto-approved (a passing review: T2 needs one, §10.2)."""
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, revision_1, review=verdict("pass")) == "auto"
    return revision_1


async def open_with(env, plan, *, review=None, tier="T2", parent=None):
    async with env.tx() as conn:
        return await gates.open_plan_gate(conn, RUN, plan, tier=tier, parent=parent, review=review)


@pytest.mark.parametrize(("review", "expected"), [
    (None, "opened"), (verdict("revise"), "opened"), (verdict("unreviewed"), "opened"), (verdict("pass"), "auto")])
async def test_a_t2_plan_auto_approves_only_with_a_passing_review(env, review, expected):
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, free(gated_plan()), review=review) == expected


async def test_a_failed_review_is_on_the_manual_gate_with_its_notes(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, free(gated_plan()), review=verdict("fail", "no holdout")) == "opened"
    gid, _ = plan_gate_of(env, 1)
    body = GatePayload.model_validate(env.one("SELECT payload FROM core.gates WHERE id = %s", (gid,))).body
    assert body.critic_status == "fail" and body.critic_notes == ("no holdout",)


@pytest.mark.parametrize(("flag", "expected"), [(False, "opened"), (True, "auto")])
async def test_a_confirmatory_plan_with_a_passing_review_is_manual_by_default_and_auto_with_the_flag(env, flag, expected):
    env.sql("UPDATE core.runs SET status = 'planning'")
    policy = GatePolicy(auto_approve_max_usd=0, auto_approve_confirmatory=flag)
    plan = plan_at(0.0, reason="t2", revision=1, prereg=CONFIRMATORY, policy=policy)
    assert await open_with(env, plan, review=verdict("pass")) == expected


@pytest.mark.parametrize(("usd", "tier_auto"), [(1.5, "auto"), (1.51, "opened")])
async def test_a_t2_replan_opened_as_the_reconciler_does_is_auto_within_the_growth(env, usd, tier_auto):
    parent = free(mk_plan(mk_step("t.a", usd=1.0), params=PLAN_PARAMS))
    parent = parent.model_copy(update={"budgets": Budget(usd=1.0, tokens=0, wall_s=0),
                                       "policy": GatePolicy(auto_approve_max_usd=100)})
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, parent, review=verdict("pass")) == "auto"
    replan = plan_at(usd)
    assert await open_with(env, replan, parent=parent) == tier_auto                 # review None, as the reconciler passes


async def test_a_new_l3_in_a_t2_replan_is_gated(env):
    parent = plan_at(1.0, reason="t2", revision=1)
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, parent, review=verdict("pass")) == "auto"
    assert await open_with(env, plan_at(1.0, grant="warehouse.write"), parent=parent) == "opened"


async def test_a_t2_replan_whose_preregistration_changed_stays_manual(env):
    parent = plan_at(1.0, reason="t2", revision=1, prereg=AUC, policy=GatePolicy(auto_approve_max_usd=100,
                                                                              auto_approve_confirmatory=True))
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, parent, review=verdict("pass")) == "auto"
    changed = Preregistration(primary_metric="auc", hypotheses=(Hypothesis(id="H1", claim="c", family="f2"),))
    same = plan_at(1.0, prereg=AUC, policy=parent.policy)
    assert await open_with(env, same, parent=parent) == "auto"
    other = plan_at(1.0, revision=3, prereg=changed, policy=parent.policy)
    assert await open_with(env, other, parent=same) == "opened"


# --- §10.4: the report gate (pg) ------------------------------------------------------------------------------------------------


async def open_report(env, timeout_s, tag="r"):
    payload = GatePayload(kind="report", title="Report", prompt="Report: 0 numbers cut", run_id=RUN, revision=1, step_id=None,
                          body=ReportBody(preview="Report: 0 numbers cut"))
    async with env.tx() as conn:
        return await gates.open_gate(conn, run_id=RUN, gate_id=gate_id(RUN, f"1:_run:report:{tag}"), gate_kind="report",
                                     step_id=None, revision=1, owner_attempt=None, payload=payload, default_action="approve",
                                     timeout_s=timeout_s)


async def test_a_report_gate_with_timeout_zero_has_a_deadline_no_card_and_expires_to_approve(env):
    row = await open_report(env, 0)
    assert row.deadline_at is not None and env.outbox() == []
    assert len(env.events("gate.opened")) == 1 and env.events("service.degraded") == []
    async with env.tx() as conn:
        decision = await gates.expire(conn, row.gate_id)
    assert (decision.action, decision.decided_by) == ("approve", "timeout")
    assert env.gate(row.gate_id)[0] == "expired"
    assert [k for k, _, _ in env.events()] == ["gate.opened", "gate.expired", "gate.decided"]
    decided = env.events("gate.decided")[0][2]
    assert decided["action"] == "approve" and decided["decided_by"] == "timeout"
    assert env.outbox() == []                                       # no card was sent, so none is edited


async def test_cancelling_a_timeout_zero_report_gate_edits_no_card(env):
    row = await open_report(env, 0)
    async with env.tx() as conn:
        assert await gates.cancel_all(conn, RUN, "run ended") == 1
    assert env.gate(row.gate_id)[0] == "cancelled" and env.outbox() == []


async def test_expiring_a_report_gate_with_a_window_still_edits_its_card(env):
    row = await open_report(env, 600)
    env.make_due(row.gate_id)
    async with env.tx() as conn:
        await gates.expire(conn, row.gate_id)
    assert len(env.outbox("tg.send")) == 1 and len(env.outbox("tg.edit")) == 1


async def test_a_report_gate_with_a_window_has_its_card_and_a_deadline(env):
    row = await open_report(env, 600)
    assert row.deadline_at is not None and len(env.outbox("tg.send")) == 1


async def test_a_report_gate_with_no_timeout_never_expires_and_has_its_card(env):
    row = await open_report(env, None)
    assert row.deadline_at is None and len(env.outbox("tg.send")) == 1
    async with env.tx() as conn:
        assert await gates.expire(conn, row.gate_id) is None
    assert env.gate(row.gate_id)[0] == "open"


async def test_a_phase_gate_still_never_expires_and_never_has_a_deadline(env):
    from tests.engine.test_gates import open_sample
    row = await open_sample(env, "phase", timeout_s=60)
    assert row.deadline_at is None


# --- §10.3: plan.deviation on an approved deviation gate (pg) -------------------------------------------------------------------


def valid(event) -> None:
    kind, actor, data = event
    assert kind == "plan.deviation"
    EVENT_MODELS[kind].model_validate(data)


async def scheduler_deviation(env, prompt='cv_scheme: "a" -> "b"'):
    plan1 = free(mk_plan(mk_step("t.a"), prereg=CONFIRMATORY, params=PLAN_PARAMS))
    await approved_first(env, revision_1=plan1)
    action = OpenGate(gate_id=gate_id(RUN, "_run:deviation:abc"), gate_kind="deviation", step_id=None, revision=1, attempt=None,
                      when="run", default_action="reject", timeout_s=None, prompt=prompt)
    payload = gates.scheduler_payload(action, plan1)
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind="deviation", step_id=None, revision=1,
                                    owner_attempt=None, payload=payload, default_action="reject", timeout_s=None)
    return plan1, row


async def test_a_scheduler_deviation_approval_appends_one_plan_deviation_and_moves_no_lock(env):
    plan1, row = await scheduler_deviation(env)
    locked_before = env.sql("SELECT revision, locked_at FROM core.plan_revisions WHERE run_id = %s", (RUN,))
    assert locked_before[0][1] is not None
    assert (await env.decide(row.gate_id, "approve", row.payload_sha256))["code"] == "applied"
    (event,) = env.events("plan.deviation")
    valid(event)
    _, actor, data = event
    assert actor == "owner:42"
    assert (data["field"], data["proposed"], data["reason"]) == ("*", None, 'cv_scheme: "a" -> "b"')
    assert data["locked"] == CONFIRMATORY.model_dump(mode="json") and data["gate_id"] == row.gate_id
    assert data["acknowledged_by"] == "owner:42" and data["revision"] == 1
    assert env.sql("SELECT revision, locked_at FROM core.plan_revisions WHERE run_id = %s", (RUN,)) == locked_before


async def test_the_scheduler_deviation_reason_is_cut_to_500(env):
    _, row = await scheduler_deviation(env, prompt="x" * 600)
    await env.decide(row.gate_id, "approve", row.payload_sha256)
    assert len(env.events("plan.deviation")[0][2]["reason"]) == 500


async def test_a_rejection_and_a_timeout_append_no_deviation(env):
    _, row = await scheduler_deviation(env)
    assert (await env.decide(row.gate_id, "reject", row.payload_sha256))["code"] == "applied"
    assert env.events("plan.deviation") == []


async def test_a_deviation_gate_that_expires_appends_none(env):
    plan1 = free(mk_plan(mk_step("t.a"), prereg=CONFIRMATORY, params=PLAN_PARAMS))
    await approved_first(env, revision_1=plan1)
    payload = GatePayload(kind="deviation", title="Deviation", prompt="p", run_id=RUN, revision=1, step_id=None,
                          body=DeviationBody(locked=None, proposed=None, reason="p"))
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=gate_id(RUN, "1:_run:dev"), gate_kind="deviation", step_id=None,
                                    revision=1, owner_attempt=None, payload=payload, default_action="reject", timeout_s=60)
    env.make_due(row.gate_id)
    async with env.tx() as conn:
        assert (await gates.expire(conn, row.gate_id)).action == "reject"
    assert env.events("plan.deviation") == []


async def in_step_deviation(env, body: DeviationBody):
    plan1 = free(mk_plan(mk_step("t.a"), params=PLAN_PARAMS))
    await approved_first(env, revision_1=plan1)
    payload = GatePayload(kind="deviation", title="Deviation: alpha", prompt="Step t.a asks to change alpha.", run_id=RUN,
                          revision=1, step_id="t.a", body=body)
    async with env.tx() as conn:
        return await gates.open_gate(conn, run_id=RUN, gate_id=gate_id(RUN, "t.a:1:dev"), gate_kind="deviation", step_id="t.a",
                                     revision=1, owner_attempt=1, payload=payload, default_action="reject", timeout_s=None)


async def test_an_in_step_deviation_approval_appends_one_with_its_field(env):
    row = await in_step_deviation(env, DeviationBody(field="alpha", locked=0.05, proposed=0.1, reason="more power"))
    await env.decide(row.gate_id, "approve", row.payload_sha256)
    (event,) = env.events("plan.deviation")
    valid(event)
    data = event[2]
    assert (data["field"], data["locked"], data["proposed"], data["reason"]) == ("alpha", 0.05, 0.1, "more power")


async def test_an_approved_withheld_deviation_appends_the_real_proposed_value(env):
    body = DeviationBody(field="hypotheses.H1.claim", locked="old claim", proposed="the new claim 0.0731986", reason="r",
                         proposed_withheld=True)
    row = await in_step_deviation(env, body)
    await env.decide(row.gate_id, "approve", row.payload_sha256)
    assert env.events("plan.deviation")[0][2]["proposed"] == "the new claim 0.0731986"


# --- M5-3 ruling 20: an edit whose recompile ties ------------------------------------------------------------------------------


def tie() -> MethodChoice:
    return MethodChoice(table="t", digest="a" * 64, rule_id="r", selected={"test": "tie"}, alternatives=(), rule_or_rationale="r",
                        why_not="", source="", tie=True, options=("a", "b"), missing_inputs=(), choice_id="t.a:tab", inputs={},
                        decided_by="table")


async def test_an_edit_whose_recompile_ties_is_refused_invalid_payload_naming_the_choice(env):
    gates.register_plan_reviser(reviser(result=NeedsChoice(choices=(tie(),))))
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_with(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    snapshot = (env.counts()[:2], revisions(env))
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert result["code"] == "invalid_payload" and "edit_needs_choice" in result["message"] and "t.a:tab" in result["message"]
    assert env.gate(gid)[0] == "open" and (env.counts()[:2], revisions(env)) == snapshot



async def test_a_scheduler_deviation_names_the_first_locked_preregistration_not_a_later_one(env):
    _, row = await scheduler_deviation(env)
    env.sql("INSERT INTO core.plan_revisions (run_id, revision, parent_revision, digest, ir, reason, status, approved_by,"
            " locked_at)"
            " SELECT run_id, 2, 1, repeat('b', 64), jsonb_set(ir, '{preregistration}', %s::jsonb), reason, 'superseded',"
            " approved_by, now() "
            " FROM core.plan_revisions WHERE run_id = %s AND revision = 1",
            (other_family().model_dump_json(), RUN))
    assert (await env.decide(row.gate_id, "approve", row.payload_sha256))["code"] == "applied"
    assert env.events("plan.deviation")[0][2]["locked"] == CONFIRMATORY.model_dump(mode="json")


# --- Revision 19 ruling 2: a replan of the lock revision (pg) ----------------------------------------


async def locked_run(env):
    rev1 = locked_rev1()
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, rev1, review=verdict("pass")) == "auto"
    async with env.tx() as conn:
        locked = await gates.apply_lock_revision(conn, RUN, rev1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=2)
    return rev1, locked


async def test_a_replan_of_the_lock_revision_with_the_same_template_is_auto(env):
    rev1, locked = await locked_run(env)
    rev3 = rev1.model_copy(update={"revision": 3, "parent_revision": 2, "reason": "replan:t.l:acceptance_failed"})
    assert await open_with(env, rev3, parent=locked) == "auto"


async def test_a_replan_of_the_lock_revision_with_changed_preregistration_is_opened(env):
    rev1, locked = await locked_run(env)
    changed = rev1.model_copy(update={"revision": 3, "parent_revision": 2, "reason": "replan:t.l:acceptance_failed",
                                      "preregistration": locked.preregistration})
    assert await open_with(env, changed, parent=locked) == "opened"


async def test_a_lock_revision_whose_parent_is_not_stored_raises_lookup_error(env):
    rev1 = locked_rev1()
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, rev1, review=verdict("pass")) == "auto"
    ghost = lock_revision(rev1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=8).model_copy(
        update={"parent_revision": 7})
    assert ghost.reason == LOCK_REASON
    replan = rev1.model_copy(update={"revision": 2, "parent_revision": 1, "reason": "replan:t.l:acceptance_failed"})
    with pytest.raises(LookupError):
        await open_with(env, replan, parent=ghost)


async def test_a_lock_revision_without_a_parent_revision_raises_value_error(env):
    rev1 = locked_rev1()
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_with(env, rev1, review=verdict("pass")) == "auto"
    ghost = lock_revision(rev1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=8).model_copy(
        update={"parent_revision": None})
    replan = rev1.model_copy(update={"revision": 2, "parent_revision": 1, "reason": "replan:t.l:acceptance_failed"})
    with pytest.raises(ValueError, match="parent_revision is None"):
        await open_with(env, replan, parent=ghost)
