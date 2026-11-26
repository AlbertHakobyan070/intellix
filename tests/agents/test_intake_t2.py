"""M5-11: intake's T2 branch (docs/contracts/M5b.md §4 and Revision 10 item 6; M5a §10.2, Revision 19 rulings 3 and 6).

Hermetic over test_intake's `StubCtx` with `planner.plan_t2` and `runtime.attempt_calls` replaced by recording fakes, so what
intake passes and how it maps each outcome is what is asserted; the finish transaction runs over a recording connection
(test_intake_t1's way) or, for the gate and the outbox, on the throwaway PostgreSQL (`pg`). The re-drive case runs the real
`plan_t2` on the M3b rig (tests/engine/test_runtime.py), as tests/agents/test_planner.py does.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from ds_agents import llm
from ds_agents.agents import intake, planner
from ds_agents.agents.intake import STEP_ID, IntakeProgram, T2Support
from ds_agents.agents.planner import PlannerDeps, PlannerError, PlannerOutcome
from ds_agents.budget import PgLedger
from ds_agents.budget.reservation import CapExceeded, Limit, quantity, refuse_over_cap
from ds_agents.checks.models import CriticVerdict
from ds_agents.engine import gates
from ds_agents.engine import runtime as rt
from ds_agents.engine.actions import CompleteRun, FailRun
from ds_agents.engine.plan_program import PlanSnapshot
from ds_agents.engine.runtime import AttemptEnded, RuntimeDeps
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.events.models import AttemptError
from ds_agents.plan.canonical import call_key, plan_digest
from ds_agents.plan.ir import GatePolicy, RunInput
from ds_agents.plan.selection import PlannerSelection
from ds_agents.policy.data_policy import DataPolicyFilter
from tests.agents.test_critic import REAL_CHARTERS
from tests.agents.test_intake import StubCtx, snap
from tests.agents.test_intake_t1 import Fake, attempt, classify_reply, support
from tests.agents.test_planner import BAD, CATALOGUE, DRAFT, ENGINES, POLICY, Roles, passing
from tests.engine import test_runtime as m3b
from tests.engine.support import MemoryBlobs, run_id
from tests.plan.test_compiler import CONTEXT, DB, IMAGE, SNAPSHOT, compile_, make_request, select

make = m3b.make                       # the M3b rig-builder fixture, for the re-drive case

RUN = run_id(1)
SHA = "c" * 64
FILE = {"ref": f"art://demo/sha256/{SHA}", "file_name": "events.csv", "media_type": "text/csv", "size_bytes": 120}
REQUEST = {"text": "compare the engines", "actor": "telegram:42", "files": [FILE]}
REVIEW = CriticVerdict(stage="plan", rubric="agents/charters/critic.plan.md", status="pass", score=0.9, findings=(), judge=None,
                       same_family=False)
EVENTS = (("critic.verdict", {"stage": "plan", "status": "pass"}, "info", "agent:critic"),
          ("service.degraded", {"service": "critic", "reason": "unreviewed_plan"}, "warn", "agent:critic"))


class Blobs(MemoryBlobs):
    async def has(self, sha256: str) -> bool:
        return sha256 in self.blobs


@pytest.fixture(autouse=True)
def _snapshot(monkeypatch):
    async def resolve(cfg, profile):
        return SNAPSHOT
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)


def t2_support(**planner_kw) -> T2Support:
    async def select_(record, *, ctx, calls):
        raise AssertionError("no tie here")
    deps = PlannerDeps(charters_dir=REAL_CHARTERS, gate_policy=POLICY, select=select_, images=lambda: {"ds-py": IMAGE},
                       **planner_kw)
    return T2Support(planner=deps, runtime=RuntimeDeps(catalogue=CATALOGUE), policy=CONTEXT)


def t2_plan(run: str = RUN, project: str = "demo"):
    inp = RunInput(name="events", kind="dataset.tabular", sha256=SHA, alias=f"art://{project}/{run}/_run/events")
    result = compile_(make_request(select((DB, {"rows": 5})), run_id=run, project=project, revision=2, parent_revision=1,
                                   reason="t2", inputs=(inp,)))
    return result.plan


SELECTION = PlannerSelection(tier="T2", cookbooks=select((DB, {"rows": 5})).cookbooks, rationale="r")


class Planned:
    """`planner.plan_t2`'s stand-in: records its keywords, returns `outcome` or raises it."""

    def __init__(self, outcome) -> None:
        self.outcome, self.seen = outcome, []

    async def __call__(self, ctx, **kw):
        self.seen.append(kw)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class Calls:
    def __init__(self, events=EVENTS) -> None:
        self._events = events

    def events(self):
        return self._events


@pytest.fixture
def wired(monkeypatch):
    """`attempt_calls` records its arguments and the first two call_seqs its counter gives; `plan_t2` is set per test."""
    state = SimpleNamespace(calls=Calls(), seen=[], planned=None)

    def attempt_calls(ctx, deps, *, next_seq):
        state.seen.append((ctx, deps, next_seq(), next_seq()))
        return state.calls

    def plan(outcome):
        state.planned = Planned(outcome)
        monkeypatch.setattr(planner, "plan_t2", state.planned)
        return state.planned

    monkeypatch.setattr(rt, "attempt_calls", attempt_calls)
    state.plan = plan
    return state


async def stub2(fake, *, request=None, t2: T2Support | None | str = "default", blobs_have=(SHA,), tier="T0", policy="cloud_ok"):
    t2 = t2_support() if t2 == "default" else t2
    program = IntakeProgram(acomplete=fake, t1=support(CATALOGUE), t2=t2)
    blobs = Blobs()
    for sha in blobs_have:
        blobs.blobs[sha] = b"x"
    first = snap(request=request or REQUEST, tier=tier, data_policy=policy)
    boot = await program.bootstrap(first, blobs)
    return program, StubCtx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs)


class Conn:
    def __init__(self) -> None:
        self.sql = []

    async def execute(self, sql, params=()):
        self.sql.append((sql, params))


@pytest.fixture
def recorder(monkeypatch):
    calls: list[tuple] = []

    async def register(conn, **kw):
        calls.append(("register", kw["alias"], kw["kind"]))

    async def append_event(conn, run, kind, **kw):
        calls.append(("event", kind, kw.get("data"), kw.get("step_id"), kw.get("attempt"), kw.get("level"), kw.get("actor")))

    async def open_plan_gate(conn, run, plan, *, tier, parent, review=None, notes=(), manual=False):
        calls.append(("gate", plan, tier, parent, review, notes, manual))
        return "opened"

    async def enqueue_tg(conn, card, **kw):
        calls.append(("card", card, kw))

    monkeypatch.setattr(intake.artifacts, "register", register)
    monkeypatch.setattr(intake, "append_event", append_event)
    monkeypatch.setattr(intake.gates, "open_plan_gate", open_plan_gate)
    monkeypatch.setattr(intake, "enqueue_tg", enqueue_tg)
    return calls


def kinds(calls) -> list[str]:
    return [c[1] for c in calls if c[0] == "event"]


# --- the call -----------------------------------------------------------------------------------------------------------------


async def test_a_t2_classification_calls_plan_t2_with_the_supports_parts_and_calls_from_attempt_calls(wired):
    planned = wired.plan(PlannerOutcome("proposed", t2_plan(), SELECTION, REVIEW, ()))
    t2 = t2_support()
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]), t2=t2)
    result = await program.run_step(ctx)
    assert result.status == "succeeded"
    (kw,) = planned.seen
    assert kw["context"] is t2.policy and kw["deps"] is t2.planner and kw["catalogue"] is t2.runtime.catalogue
    assert kw["calls"] is wired.calls and kw["classification"].tier == "T2"
    assert kw["request"].files[0].file_name == "events.csv" and kw["request"].text == "compare the engines"
    ((seen_ctx, deps, first, second),) = wired.seen
    assert seen_ctx.run is ctx.run and deps is t2.runtime and (first, second) == (2, 3)     # classify is call_seq 1


async def test_the_calls_run_under_the_t2_planning_budget_that_a_step_scope_cap_admits_a_frontier_draft_under(wired):
    """Live, INTAKE_STEP's $0.03 refused the first frontier `plan.draft` ($0.0914) at step scope: enforce the cap."""
    wired.plan(PlannerOutcome("proposed", t2_plan(), SELECTION, REVIEW, ()))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    await program.run_step(ctx)
    ((seen_ctx, *_),) = wired.seen
    budget = seen_ctx.step.budget
    assert budget == intake.T2_PLAN_BUDGET and seen_ctx.step.id == STEP_ID and ctx.step.budget != budget
    draft, classify = Decimal("0.0914"), Decimal("0.01")
    with pytest.raises(CapExceeded):                                              # the T0 cap does refuse it
        refuse_over_cap("llm_usd", draft, [Limit("step", quantity(intake.BUDGET.usd), classify)])
    refuse_over_cap("llm_usd", draft * 5, [Limit("step", quantity(budget.usd), classify)])   # draft, review, 3 repairs
    assert budget.wall_s >= 300


async def test_proposed_registers_outputs_inputs_and_proposes_revision_2_with_the_review_and_the_call_events(wired, recorder):
    plan = t2_plan()
    wired.plan(PlannerOutcome("proposed", plan, SELECTION, REVIEW, ()))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert [o.name for o in result.outputs] == ["classification", "selection"]
    selection = next(o for o in result.outputs if o.name == "selection")
    assert selection.alias == f"art://demo/{RUN}/{STEP_ID}/selection"
    assert PlannerSelection.model_validate_json(ctx.blobs.blobs[selection.sha256]) == SELECTION
    await result.finish(Conn(), 7)
    registered = [c[1] for c in recorder if c[0] == "register"]
    assert registered == [f"art://demo/{RUN}/{STEP_ID}/classification", f"art://demo/{RUN}/{STEP_ID}/selection",
                          f"art://demo/{RUN}/_run/events"]
    assert kinds(recorder) == ["run.classified", "plan.revision_proposed", "critic.verdict", "service.degraded"]
    proposed = next(c for c in recorder if c[0] == "event" and c[1] == "plan.revision_proposed")[2]
    assert proposed == {"revision": 2, "digest": plan_digest(plan), "parent_revision": 1, "reason": "t2"}
    (gate,) = [c for c in recorder if c[0] == "gate"]
    assert gate[1] is plan and gate[2] == "T2" and gate[3].revision == 1 and gate[4] is REVIEW
    assert gate[5:] == ((), False)                                  # not escalated: no note, the D8 policy
    for c in recorder:
        if c[0] == "event" and c[1] in ("critic.verdict", "service.degraded"):
            assert (c[3], c[4]) == (STEP_ID, 1)
    assert [c[5:] for c in recorder if c[0] == "event" and c[1] == "service.degraded"] == [("warn", "agent:critic")]
    assert not [c for c in recorder if c[0] == "card"]                              # no accepted card at T2


async def seed_run(conn, ctx, *, tier="T2"):
    run = ctx.run
    await conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    await conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                       "engines_profile) VALUES (%s, 'demo', %s, 'planning', 'a run', %s, 'telegram', 'cloud_ok', 'test')",
                       (run.run_id, tier, Jsonb(dict(run.request))))
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 1, %s, %s, 'intake', 'approved')",
                       (run.run_id, plan_digest(ctx.plan), Jsonb(ctx.plan.model_dump(mode="json"))))
    await conn.commit()


async def test_proposed_opens_exactly_one_plan_gate(wired, pg_conn, monkeypatch):
    plan = t2_plan()
    wired.plan(PlannerOutcome("proposed", plan, SELECTION, REVIEW, ()))
    seen = []
    real = gates.open_plan_gate

    async def spy(conn, run, plan_, *, tier, parent, review=None, **kw):
        seen.append((tier, parent.revision, review))
        return await real(conn, run, plan_, tier=tier, parent=parent, review=review, **kw)
    monkeypatch.setattr(intake.gates, "open_plan_gate", spy)
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    await seed_run(pg_conn, ctx)
    result = await program.run_step(ctx)
    for seq in (7, 7):                                               # re-finishing (a retried transaction) keeps one gate
        await result.finish(pg_conn, seq)
        await pg_conn.commit()
    assert seen == [("T2", 1, REVIEW)] * 2
    rows = await (await pg_conn.execute("SELECT kind, revision FROM core.gates WHERE run_id = %s", (RUN,))).fetchall()
    assert rows == [("plan", 2)]
    ev = await (await pg_conn.execute("SELECT data FROM core.events WHERE run_id = %s AND kind = 'plan.revision_proposed'",
                                      (RUN,))).fetchall()
    assert ev[0][0] == {"revision": 2, "digest": plan_digest(plan), "parent_revision": 1, "reason": "t2"}
    sel = await (await pg_conn.execute("SELECT 1 FROM core.artifacts WHERE alias = %s",
                                       (f"art://demo/{RUN}/{STEP_ID}/selection",))).fetchall()
    assert len(sel) == 1
    inputs = await (await pg_conn.execute("SELECT alias FROM core.artifacts WHERE alias LIKE %s",
                                          (f"art://demo/{RUN}/_run/%",))).fetchall()
    assert inputs == [(f"art://demo/{RUN}/_run/events",)]
    steps = await (await pg_conn.execute("SELECT DISTINCT step_id FROM core.events WHERE run_id = %s AND kind = "
                                         "'critic.verdict'", (RUN,))).fetchall()
    assert steps == [(STEP_ID,)]


# --- none, cancelled and the errors --------------------------------------------------------------------------------------------

REJECTIONS = ("db.select_engine:C005", "stats.ab_test:C001", "ml.x:V001", "ts.y:C002")


async def test_none_registers_the_classification_only_and_schedule_cancels_t2_none(wired, recorder):
    wired.plan(PlannerOutcome("none", None, SELECTION, None, REJECTIONS))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["classification"]
    await result.finish(Conn(), 7)
    assert kinds(recorder) == ["run.classified", "critic.verdict", "service.degraded"]
    assert not [c for c in recorder if c[0] in ("gate", "card")]                     # no reply_to: no card
    run = PlanSnapshot(**{**snap(revision=ctx.plan, tier="T2", attempts=(attempt(outputs=("classification",)),)).__dict__,
                          "proposal": "none"})
    assert program.schedule(run) == (CompleteRun(revision=1, status="cancelled", reason="t2_none"),)


async def test_none_enqueues_one_t2_none_card_and_refinishing_keeps_one(wired, pg_conn):
    wired.plan(PlannerOutcome("none", None, SELECTION, None, REJECTIONS))
    request = {**REQUEST, "reply_to": {"chat_id": 42, "message_id": 9}}
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]), request=request)
    await seed_run(pg_conn, ctx)
    result = await program.run_step(ctx)
    for _ in range(2):
        await result.finish(pg_conn, 7)
        await pg_conn.commit()
    rows = await (await pg_conn.execute("SELECT dedupe_key, payload FROM core.outbox WHERE kind = 'tg.send'")).fetchall()
    assert len(rows) == 1 and rows[0][0] == f"{RUN}:result:7"
    text = rows[0][1]["text"]
    assert "No workflow fits this request yet" in text and rows[0][1]["reply_to_message_id"] == 9
    assert "db.select_engine: C005" in text and "ml.x: V001" in text and "ts.y" not in text


async def test_cancelled_fails_as_t1s_not_sure_and_schedule_fails_the_run(wired, recorder):
    wired.plan(PlannerOutcome("cancelled", None, SELECTION, None, (f"{DB}.rows:not_sure",)))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert (result.status, result.error) == ("failed", AttemptError(failure="error",
                                                                     message=f"t2_params_unanswered: {DB}.rows:not_sure"))
    await result.finish(Conn(), 7)
    assert kinds(recorder) == ["run.classified", "critic.verdict", "service.degraded"]
    run = PlanSnapshot(**{**snap(revision=ctx.plan, tier="T2", attempts=(attempt(status="failed", outputs=(),
                                                                                   error=result.error),)).__dict__})
    assert program.schedule(run) == (FailRun(revision=1, reason=f"abort:{STEP_ID}:error", step_id=STEP_ID),)


async def test_a_planner_error_ends_error_with_exactly_its_code_and_keeps_the_classified_finish(wired, recorder):
    wired.plan(PlannerError("t2_engine_error:plan.draft"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert (result.status, result.error) == ("failed", AttemptError(failure="error", message="t2_engine_error:plan.draft"))
    await result.finish(Conn(), 7)
    assert kinds(recorder) == ["run.classified", "critic.verdict", "service.degraded"]


async def test_an_attempt_ended_keeps_its_status_and_failure(wired, recorder):
    wired.plan(AttemptEnded("cancelled", "drained", "drained while waiting for quota"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    drained = AttemptError(failure="drained", message="drained while waiting for quota")
    assert (result.status, result.error) == ("cancelled", drained)
    await result.finish(Conn(), 7)
    assert kinds(recorder)[0] == "run.classified"


async def test_an_engine_degraded_ends_error_and_keeps_run_classified(wired, recorder):
    wired.plan(llm.EngineDegraded("down", role="plan.review", attempts=[], degradation="unreviewed_plan"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert (result.status, result.error.failure, result.error.message) == ("failed", "error", "down")
    await result.finish(Conn(), 7)
    assert kinds(recorder)[0] == "run.classified"


async def test_a_budget_exceeded_ends_budget(wired):
    from ds_agents.engines.ledger import BudgetExceeded
    wired.plan(BudgetExceeded("plan_repairs", 3, 3, 1))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]))
    result = await program.run_step(ctx)
    assert (result.status, result.error.failure) == ("failed", "budget") and "plan_repairs" in result.error.message


# --- the tier rules -----------------------------------------------------------------------------------------------------------


async def test_forced_t2_keeps_tier_t2(wired, recorder):
    planned = wired.plan(PlannerOutcome("proposed", t2_plan(), SELECTION, REVIEW, ()))
    fake = Fake(classify=[classify_reply(DB, tier="T1")])
    program, ctx = await stub2(fake, request={**REQUEST, "tier_forced": "T2"}, tier="T2")
    result = await program.run_step(ctx)
    assert fake.roles == ["intake.classify"] and result.status == "succeeded"
    (kw,) = planned.seen
    assert (kw["classification"].tier, kw["classification"].forced, kw["classification"].confidence) == ("T2", True, 1.0)
    await result.finish(Conn(), 7)
    (classified,) = [c for c in recorder if c[0] == "event" and c[1] == "run.classified"]
    assert classified[2]["tier"] == "T2"
    # the runs row's tier is written as the classification's
    conn = Conn()
    await result.finish(conn, 8)
    assert ("UPDATE core.runs SET tier = %s, updated_at = now() WHERE id = %s", ("T2", RUN)) in conn.sql


async def test_t3_stays_tier_unavailable(wired):
    wired.plan(AssertionError("not called"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T3")]))
    result = await program.run_step(ctx)
    assert result.error.message.startswith("tier_unavailable:T3") and wired.planned.seen == []


async def test_without_t2_support_a_t2_classification_is_tier_unavailable(wired):
    wired.plan(AssertionError("not called"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]), t2=None)
    result = await program.run_step(ctx)
    assert result.error.message.startswith("tier_unavailable:T2") and wired.planned.seen == []


async def test_a_run_file_whose_blob_is_absent_ends_error_naming_blob_not_found_and_never_plans(wired, recorder):
    wired.plan(AssertionError("not called"))
    program, ctx = await stub2(Fake(classify=[classify_reply(DB, tier="T2")]), blobs_have=())
    result = await program.run_step(ctx)
    missing = AttemptError(failure="error", message=f"input_missing:files.0: no blob {SHA}")
    assert (result.status, result.error) == ("failed", missing)
    assert wired.planned.seen == [] and wired.seen == []
    await result.finish(Conn(), 7)
    assert kinds(recorder) == ["run.classified"]


async def test_schedule_for_a_t2_run_with_a_rejected_proposal_is_plan_rejected():
    program = IntakeProgram()
    rev = (await program.bootstrap(snap(), MemoryBlobs())).revision
    run = PlanSnapshot(**{**snap(revision=rev, tier="T2", attempts=(attempt(),)).__dict__, "proposal": "rejected"})
    assert program.schedule(run) == (CompleteRun(revision=1, status="cancelled", reason="plan_rejected"),)
    gated = PlanSnapshot(**{**snap(revision=rev, tier="T2", attempts=(attempt(),)).__dict__, "proposal": "gated"})
    assert program.schedule(gated) == ()
    t0 = snap(revision=rev, tier="T0", attempts=(attempt(outputs=("classification", "answer")),))
    assert program.schedule(t0) == (CompleteRun(revision=1, status="completed", reason="answered"),)


def test_t2_support_needs_a_gate_policy_and_is_exported():
    assert "T2Support" in intake.__all__
    with pytest.raises(TypeError):
        PlannerDeps(charters_dir=REAL_CHARTERS, select=None, images=dict)      # type: ignore[call-arg]
    assert t2_support().planner.gate_policy == POLICY and isinstance(POLICY, GatePolicy)


# --- G1: a re-drive replays every call ---------------------------------------------------------------------------------------


async def test_a_redrive_after_a_crash_before_the_finish_issues_no_second_provider_call_and_proposes_the_same_digest(
        make, monkeypatch):
    roles = Roles(intake_classify=[{"tier": "T2", "confidence": 0.9, "cookbook_candidates": [{"id": DB, "score": 0.9}]}],
                  plan_draft=[DRAFT], plan_review=passing())
    program0 = IntakeProgram(t1=support(CATALOGUE))
    first = snap(request={"text": "which database engine?", "actor": "telegram:42"}, tier="T0")
    boot = await program0.bootstrap(first, MemoryBlobs())
    rig = make(boot.revision.steps[0], plan=boot.revision, engines=ENGINES)
    rig = replace(rig, run=replace(rig.run, request=first.request, tier="T0"))
    t2 = T2Support(planner=PlannerDeps(charters_dir=REAL_CHARTERS, gate_policy=POLICY, select=None,   # type: ignore[arg-type]
                                       images=lambda: {"ds-py": IMAGE}),
                   runtime=rig.deps(roles, egress_filter=DataPolicyFilter(), catalogue=CATALOGUE), policy=CONTEXT)
    program = IntakeProgram(acomplete=roles, t1=support(CATALOGUE), t2=t2)
    outcomes = []
    real = planner.plan_t2

    async def spy(ctx, **kw):
        outcomes.append(await real(ctx, **kw))
        return outcomes[-1]
    monkeypatch.setattr(planner, "plan_t2", spy)
    ctx = rig.ctx()
    first_result = await program.run_step(ctx)                         # the crash: the finish never runs
    assert first_result.status == "succeeded" and outcomes[0].kind == "proposed"
    made = len(roles.calls)
    assert [c.role for c in roles.calls] == ["intake.classify", "plan.draft", "plan.review"]
    again = await program.run_step(ctx.redrive())
    assert again.status == "succeeded" and len(roles.calls) == made
    assert plan_digest(outcomes[1].plan) == plan_digest(outcomes[0].plan)
    assert [o.sha256 for o in again.outputs] == [o.sha256 for o in first_result.outputs]


# --- the run's tier before the first plan call (lead ruling on the M5-11 re-review) -------------------------------------------


class PgPhases:
    """A call's hooks on the throwaway PostgreSQL, committed (or rolled back) per phase, as the reconciler runs each phase in its
    own fenced transaction; the fake substrate hands hooks no connection."""

    def __init__(self, hooks, conn) -> None:
        self.hooks, self.conn = hooks, conn

    def __getattr__(self, name):
        async def phase(_conn, *args):
            try:
                await getattr(self.hooks, name)(self.conn, *args)
            except BaseException:
                await self.conn.rollback()
                raise
            await self.conn.commit()
        return phase


class PgSubstrate(FakeSubstrate):
    def __init__(self, conn) -> None:
        super().__init__()
        self.conn = conn

    async def durable_call(self, spec, thunk, *, hooks=None):
        return await super().durable_call(spec, thunk, hooks=None if hooks is None else PgPhases(hooks, self.conn))


class CrashOnDraft:
    """`acomplete` over `roles` whose first `plan.draft` kills the worker in flight (`FakeSubstrate.crash`)."""

    def __init__(self, roles) -> None:
        self.roles, self.rig, self.armed = roles, None, True

    async def __call__(self, role, messages, **kw):
        if role == "plan.draft" and self.armed:
            self.armed = False
            self.rig.sub.crash()
            await asyncio.sleep(0)
        return await self.roles(role, messages, **kw)


async def t0_world(make, pg_conn, monkeypatch, acomplete):
    """A chat request as production creates it (commands._start_run and ingest: tier T0, no own budget) on the real `PgLedger`,
    each plan call reserving what a frontier `plan.draft` reserves ($0.0914 at claude-opus-5-5, the first review's measure)."""
    monkeypatch.setattr(rt, "estimate_usd", lambda role, *a, **kw: 0.0914)
    program0 = IntakeProgram(t1=support(CATALOGUE))
    first = snap(request={"text": "which database engine?", "actor": "telegram:42"}, tier="T0")
    boot = await program0.bootstrap(first, MemoryBlobs())
    rig = make(boot.revision.steps[0], plan=boot.revision, engines=ENGINES)
    rig = replace(rig, run=replace(rig.run, request=first.request, tier="T0"), sub=PgSubstrate(pg_conn), ledger=PgLedger())
    run, project = rig.run.run_id, rig.run.project_id
    await pg_conn.execute("INSERT INTO core.projects (id, title) VALUES (%s, 'Demo') ON CONFLICT (id) DO NOTHING", (project,))
    await pg_conn.execute("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, "
                          "engines_profile, budget) VALUES (%s, %s, 'T0', 'running', 'a run', %s, 'telegram', 'cloud_ok', "
                          "'test', '{}')", (run, project, Jsonb(dict(first.request))))
    await pg_conn.commit()
    t2 = T2Support(planner=PlannerDeps(charters_dir=REAL_CHARTERS, gate_policy=POLICY, select=None,   # type: ignore[arg-type]
                                       images=lambda: {"ds-py": IMAGE}),
                   runtime=rig.deps(acomplete, egress_filter=DataPolicyFilter(), catalogue=CATALOGUE), policy=CONTEXT)
    return rig, IntakeProgram(acomplete=acomplete, t1=support(CATALOGUE), t2=t2)


async def tier_of(conn, run: str) -> str:
    return (await (await conn.execute("SELECT tier FROM core.runs WHERE id = %s", (run,))).fetchone())[0]


CLASSIFIED_T2 = [{"tier": "T2", "confidence": 0.9, "cookbook_candidates": [{"id": DB, "score": 0.9}]}]


async def test_a_run_created_t0_and_classified_t2_admits_a_frontier_draft_and_a_repair_under_its_t2_run_caps(
        make, pg_conn, monkeypatch):
    """T0's run caps ($0.03, 3 llm calls, 0 plan repairs) refuse the draft: the run moves to T2 before the first plan call."""
    roles = Roles(intake_classify=CLASSIFIED_T2, plan_draft=[BAD], plan_repair=[DRAFT], plan_review=passing())
    rig, program = await t0_world(make, pg_conn, monkeypatch, roles)
    result = await program.run_step(rig.ctx())
    assert (result.status, result.error) == ("succeeded", None)
    assert [c.role for c in roles.calls] == ["intake.classify", "plan.draft", "plan.repair", "plan.review"]
    assert await tier_of(pg_conn, rig.run.run_id) == "T2"                     # before the finish, which has not run
    reserved = dict(await (await pg_conn.execute("SELECT kind, sum(qty) FROM core.ledger WHERE run_id = %s AND phase = "
                                                 "'reserve' GROUP BY kind", (rig.run.run_id,))).fetchall())
    assert reserved["plan_repairs"] == 1 and reserved["llm_calls"] == 4
    assert reserved["llm_usd"] == Decimal("0.01") + 3 * Decimal("0.0914")


async def test_a_crash_after_the_tier_write_before_the_first_plan_call_returns_redrives_without_reissuing_classify(
        make, pg_conn, monkeypatch):
    roles = Roles(intake_classify=CLASSIFIED_T2, plan_draft=[DRAFT], plan_review=passing())
    crashing = CrashOnDraft(roles)
    rig, program = await t0_world(make, pg_conn, monkeypatch, crashing)
    crashing.rig = rig
    ctx = rig.ctx()
    task = asyncio.create_task(program.run_step(ctx))
    await asyncio.wait([task])
    assert task.cancelled() and [c.role for c in roles.calls] == ["intake.classify"]
    assert await tier_of(pg_conn, rig.run.run_id) == "T2"                     # committed with the draft's issue
    again = await program.run_step(ctx.redrive())
    assert again.status == "succeeded"
    assert [c.role for c in roles.calls] == ["intake.classify", "plan.draft", "plan.review"]     # classify replayed
    assert await tier_of(pg_conn, rig.run.run_id) == "T2"
    key = {seq: call_key(run_id=rig.run.run_id, step_key=ctx.step_key, attempt=1, call_seq=seq) for seq in (1, 2)}
    assert (rig.sub.journal[key[1]].issue_count, rig.sub.journal[key[2]].issue_count) == (1, 2)
    left = await (await pg_conn.execute("SELECT count(*) FROM core.ledger_open WHERE run_id = %s", (rig.run.run_id,))).fetchone()
    assert left[0] == 0                                                        # the lost issue's reservation released

