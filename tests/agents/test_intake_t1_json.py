"""F1: a T1 `json` param is never asked; the request escalates to T2 (docs/contracts/M4b.md Revision 31, F1 items 1-5).

Hermetic. The content tree is `tests/fixtures/cookbooks/compile` plus two variants of its `db.select_engine`, written by text
substitution: `math.derive_verify` (a required `json` param `claims`, as cookbooks/math/derive_verify.md has it) and
`math.json_defaulted` (the same `claims` with a default, item 4). The plumbing cases run over test_intake_t2's recording
`plan_t2` and `attempt_calls`; the planner-written claims and the re-drive run the real `plan_t2` on the M3b rig.
"""
from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from ds_agents.agents import intake, planner
from ds_agents.agents.intake import IntakeProgram, T1Support, T2Support
from ds_agents.agents.planner import PlannerDeps, PlannerOutcome
from ds_agents.engine import gates
from ds_agents.engine.runtime import RuntimeDeps
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.selection import Classification
from ds_agents.policy.data_policy import DataPolicyFilter
from tests.agents import test_intake_t2
from tests.agents.test_critic import REAL_CHARTERS
from tests.agents.test_intake import Fake, snap
from tests.agents.test_intake_t1 import T1Ctx, answers, classify_reply, stored
from tests.agents.test_intake_t2 import REVIEW, Blobs
from tests.agents.test_planner import ENGINES, POLICY, Roles, passing, sel
from tests.engine import test_runtime as m3b
from tests.engine.fake_step import FakeStepContext
from tests.engine.support import MemoryBlobs
from tests.plan.test_compiler import CONTEXT, DB, FIXTURES, IMAGE, SNAPSHOT, compile_, make_request, select

make = m3b.make                       # the M3b rig-builder fixture, for the planner and re-drive cases
wired, recorder = test_intake_t2.wired, test_intake_t2.recorder         # the fixtures, by their names

DV = "math.derive_verify"
DEFAULTED = "math.json_defaulted"
CLAIMS = [{"id": "c1", "kind": "derivative", "expr": "x**2", "var": "x", "claimed": "2*x"},     # skills/math.verify/SKILL.md 2
          {"id": "c2", "kind": "limit", "expr": "sin(x)/x", "var": "x", "point": "0", "direction": "both", "claimed": "1"}]
DEFAULT_CLAIMS = [{"id": "c1", "kind": "identity", "lhs": "1", "rhs": "1"}]
UNASKABLE = f"t1_param_unaskable: {DV}.claims needs the planner (/plan)"
TEXT = "derive the derivative of x^2 and verify it"
NOTE = "Planned (T2): this request needs claims written by the planner"


@pytest.fixture(autouse=True)
def _snapshot(monkeypatch):
    async def resolve(cfg, profile):
        return SNAPSHOT
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)


def build_tree(root: Path) -> Path:
    shutil.copytree(FIXTURES, root)
    cooks = root / "cookbooks"
    base = (cooks / "db" / "select_engine.md").read_text(encoding="utf-8")
    (cooks / "math").mkdir()
    for cookbook_id, name, default in ((DV, "derive_verify", ""), (DEFAULTED, "json_defaulted", f", default: {DEFAULT_CLAIMS}")):
        claims = (f'  claims: {{type: json, required: {"false" if default else "true"}{default}, label: "Claims", '
                  'explain: {plain: "Claims.", technical: "Claim objects."}}\n  latency:')
        text = (base.replace("id: db.select_engine", f"id: {cookbook_id}").replace("area: db", "area: math")
                .replace("  latency:", claims))
        (cooks / "math" / f"{name}.md").write_text(text, encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def catalogue(tmp_path_factory):
    cat = load_catalogue(build_tree(tmp_path_factory.mktemp("f1") / "content"))
    assert cat.issues == ()
    assert cat.cookbooks[DV].spec.params["claims"].type == "json"
    return cat


def t1(catalogue) -> T1Support:
    return T1Support(catalogue=catalogue, policy=CONTEXT, images=lambda: {"ds-py": IMAGE})


def t2(catalogue) -> T2Support:
    deps = PlannerDeps(charters_dir=REAL_CHARTERS, gate_policy=POLICY, select=None,   # type: ignore[arg-type]
                       images=lambda: {"ds-py": IMAGE})
    return T2Support(planner=deps, runtime=RuntimeDeps(catalogue=catalogue), policy=CONTEXT)


async def stub(fake, catalogue, *, request=None, with_t2=True, answer=None):
    program = IntakeProgram(acomplete=fake, t1=t1(catalogue), t2=t2(catalogue) if with_t2 else None)
    blobs = Blobs()
    first = snap(request=request or {"text": TEXT, "actor": "telegram:42"}, tier="T0")
    boot = await program.bootstrap(first, blobs)
    return program, T1Ctx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs, answer)


def t2_plan(catalogue, claims=CLAIMS):
    result = compile_(make_request(select((DV, {"claims": claims, "rows": 5})), revision=2, parent_revision=1, reason="t2",
                                   inputs=()),
                      catalogue=catalogue)
    return result.plan


def escalated(cls: Classification) -> dict:
    return {**cls.signals, "escalated": f"t1_param_unaskable:{DV}.claims"}


# --- item 1 and 2: nothing is asked, the same attempt plans at T2 --------------------------------------------------------------


async def test_a_json_param_opens_no_question_batch_and_the_same_attempt_plans_t2(catalogue, wired):
    planned = wired.plan(PlannerOutcome("proposed", t2_plan(catalogue), select((DV, {"claims": CLAIMS, "rows": 5})), REVIEW, ()))
    fake = Fake(classify=[classify_reply(DV, DB)])
    program, ctx = await stub(fake, catalogue)
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    assert ctx.batches == []                                           # neither DV's batch nor the worse candidate's
    assert fake.roles == ["intake.classify"]                           # the T1 path makes no model call after classify
    (kw,) = planned.seen
    cls = kw["classification"]
    assert cls.tier == "T2" and [c.id for c in cls.cookbook_candidates] == [DV, DB]
    assert cls.signals["escalated"] == f"t1_param_unaskable:{DV}.claims"
    ((seen_ctx, deps, first, second),) = wired.seen
    assert (first, second) == (2, 3) and deps is program._t2.runtime    # classify is call_seq 1
    assert seen_ctx.step.budget == intake.T2_PLAN_BUDGET                 # the T2 run caps, the tier write first


async def test_run_classified_carries_the_escalated_signal_and_the_gate_is_t2(catalogue, wired, recorder):
    plan = t2_plan(catalogue)
    wired.plan(PlannerOutcome("proposed", plan, select((DV, {"claims": CLAIMS, "rows": 5})), REVIEW, ()))
    program, ctx = await stub(Fake(classify=[classify_reply(DV)]), catalogue)
    result = await program.run_step(ctx)

    class Conn:
        sql: list = []

        async def execute(self, sql, params=()):
            self.sql.append((sql, params))

    conn = Conn()
    await result.finish(conn, 7)
    (data,) = [c[2] for c in recorder if c[:2] == ("event", "run.classified")]
    assert data["tier"] == "T2" and data["signals"]["escalated"] == f"t1_param_unaskable:{DV}.claims"
    (gate,) = [c for c in recorder if c[0] == "gate"]
    assert gate[1] is plan and gate[2] == "T2"
    assert gate[5:] == ((NOTE,), True)                     # R1 to R3: the card names it; the owner approves the claims
    assert [p for s, p in conn.sql if "SET tier" in s] == [("T2", ctx.run.run_id)]


@pytest.mark.parametrize("request_", [{"text": TEXT, "actor": "telegram:42", "tier_forced": "T2"},
                                      {"text": TEXT, "actor": "telegram:42"}], ids=["plan_command", "classified_t2"])
async def test_a_direct_t2_plan_with_planner_written_claims_is_gated_manually_without_the_note(catalogue, wired, recorder,
                                                                                              request_):
    plan = t2_plan(catalogue)                             # review finding (intake.py:843): manual by the plan, not the route
    wired.plan(PlannerOutcome("proposed", plan, select((DV, {"claims": CLAIMS, "rows": 5})), REVIEW, ()))
    program, ctx = await stub(Fake(classify=[classify_reply(DV, tier="T2")]), catalogue, request=request_)
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error

    class Conn:
        async def execute(self, sql, params=()):
            pass

    await result.finish(Conn(), 7)
    (data,) = [c[2] for c in recorder if c[:2] == ("event", "run.classified")]
    assert "escalated" not in data["signals"]
    (gate,) = [c for c in recorder if c[0] == "gate"]
    assert gate[1] is plan and gate[5:] == ((), True)     # the owner approves the claims; the note names an escalation only


# --- the planner writes the claims; the gate shows exactly them; a re-drive issues nothing ------------------------------------


async def rig_world(make, catalogue, monkeypatch, *, draft=None, repair=None):
    async def never(self, batch):                  # the rig would wait out the batch's timeout: fail at once instead
        raise AssertionError(f"a question batch was opened: {[i.text for i in batch.items]}")
    monkeypatch.setattr(FakeStepContext, "questions", never)
    roles = Roles(intake_classify=[{"tier": "T1", "confidence": 0.9, "cookbook_candidates": [{"id": DV, "score": 0.9}]}],
                  plan_draft=[draft or sel((DV, {"claims": CLAIMS, "rows": 5}))], plan_repair=[repair or sel((DV, {"rows": 5}))],
                  plan_review=passing())
    program0 = IntakeProgram(t1=t1(catalogue))
    first = snap(request={"text": TEXT, "actor": "telegram:42"}, tier="T0")
    boot = await program0.bootstrap(first, MemoryBlobs())
    rig = make(boot.revision.steps[0], plan=boot.revision, engines=ENGINES)
    rig = replace(rig, run=replace(rig.run, request=first.request, tier="T0"))
    support2 = T2Support(planner=PlannerDeps(charters_dir=REAL_CHARTERS, gate_policy=POLICY, select=None,  # type: ignore[arg-type]
                                             images=lambda: {"ds-py": IMAGE}),
                         runtime=rig.deps(roles, egress_filter=DataPolicyFilter(), catalogue=catalogue), policy=CONTEXT)
    return roles, rig, IntakeProgram(acomplete=roles, t1=t1(catalogue), t2=support2)


async def test_the_planner_written_claims_are_exactly_the_plan_gate_payloads_params(make, catalogue, monkeypatch):
    roles, rig, program = await rig_world(make, catalogue, monkeypatch)
    outcomes = []
    real = planner.plan_t2

    async def spy(ctx, **kw):
        outcomes.append(await real(ctx, **kw))
        return outcomes[-1]
    monkeypatch.setattr(planner, "plan_t2", spy)
    result = await program.run_step(rig.ctx())
    assert result.status == "succeeded", result.error
    assert [c.role for c in roles.calls] == ["intake.classify", "plan.draft", "plan.review"]
    (outcome,) = outcomes
    assert outcome.kind == "proposed" and outcome.plan.tier == "T2"
    assert outcome.plan.model_dump(mode="json")["params"][DV]["claims"] == CLAIMS
    body = gates.plan_gate_payload(outcome.plan, rig.ctx().plan, outcome.review).body
    (line,) = [d for d in body.diff if d.startswith(f"param {DV}")]
    assert '"claims": [' in line and all(c["claimed"] in line for c in CLAIMS)
    assert body.cookbooks == (DV,)


async def test_a_redrive_over_the_journal_issues_no_call_and_gives_the_same_plan_digest(make, catalogue, monkeypatch):
    roles, rig, program = await rig_world(make, catalogue, monkeypatch)
    outcomes = []
    real = planner.plan_t2

    async def spy(ctx, **kw):
        outcomes.append(await real(ctx, **kw))
        return outcomes[-1]
    monkeypatch.setattr(planner, "plan_t2", spy)
    ctx = rig.ctx()
    first = await program.run_step(ctx)                               # the crash: the finish never runs
    assert first.status == "succeeded" and outcomes[0].kind == "proposed"
    made = len(roles.calls)
    again = await program.run_step(ctx.redrive())
    assert again.status == "succeeded" and len(roles.calls) == made
    assert plan_digest(outcomes[1].plan) == plan_digest(outcomes[0].plan)
    assert [o.sha256 for o in again.outputs] == [o.sha256 for o in first.outputs]


# --- item 3: without T2Support, or for a pin -----------------------------------------------------------------------------------


async def test_without_t2_support_the_step_fails_error_with_the_named_message(catalogue, wired):
    planned = wired.plan(AssertionError("never planned"))
    fake = Fake(classify=[classify_reply(DV, DB)])
    program, ctx = await stub(fake, catalogue, with_t2=False)
    result = await program.run_step(ctx)
    assert (result.status, result.error.failure, result.error.message) == ("failed", "error", UNASKABLE)
    assert ctx.batches == [] and planned.seen == [] and fake.roles == ["intake.classify"]


async def test_a_pin_without_claims_fails_with_the_same_message_and_never_falls_back(catalogue, wired, recorder):
    planned = wired.plan(AssertionError("a pin is never planned"))
    fake = Fake()
    program, ctx = await stub(fake, catalogue, request={"text": TEXT, "actor": "telegram:42", "cookbook": DV})
    result = await program.run_step(ctx)
    assert (result.status, result.error.failure, result.error.message) == ("failed", "error", UNASKABLE)
    assert ctx.batches == [] and planned.seen == [] and fake.roles == []          # no classify, no compile fallback

    class Conn:
        async def execute(self, sql, params=()):
            pass

    await result.finish(Conn(), 3)
    (data,) = [c[2] for c in recorder if c[:2] == ("event", "run.classified")]
    assert data["tier"] == "T1" and "escalated" not in data["signals"]


# --- an askable param is still asked; a defaulted json param is not asked (item 4) ---------------------------------------------


async def test_a_candidate_whose_only_missing_param_is_an_int_is_still_asked(catalogue, wired):
    planned = wired.plan(AssertionError("never planned"))
    program, ctx = await stub(Fake(classify=[classify_reply(DB)]), catalogue, answer=answers(rows=5))
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    (batch,) = ctx.batches
    assert [item.text.split(":", 1)[0] for item in batch.items] == [f"{DB}.rows"]
    assert planned.seen == [] and stored(ctx, result, "selection")["cookbooks"][0]["params"] == {"rows": 5}


async def test_a_json_param_with_a_default_is_not_asked_and_its_default_is_used(catalogue, wired):
    planned = wired.plan(AssertionError("never planned"))
    program, ctx = await stub(Fake(classify=[classify_reply(DEFAULTED, params={DEFAULTED: {"rows": 5}})]), catalogue)
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    assert ctx.batches == [] and planned.seen == []
    assert stored(ctx, result, "classification")["tier"] == "T1"


# --- review fixes: the record in selection.rationale (item 1) and the planner told which param it must write -------------------


async def test_the_escalated_selection_rationale_records_the_unaskable_param(catalogue, wired):
    chosen = select((DV, {"claims": CLAIMS, "rows": 5})).model_copy(update={"rationale": "model text"})
    wired.plan(PlannerOutcome("proposed", t2_plan(catalogue), chosen, REVIEW, ()))
    program, ctx = await stub(Fake(classify=[classify_reply(DV)]), catalogue)
    result = await program.run_step(ctx)
    assert result.status == "succeeded", result.error
    assert stored(ctx, result, "selection")["rationale"] == f"{DV}:t1_param_unaskable:claims; model text"


async def test_the_escalated_classification_names_the_json_param_as_missing_once(catalogue, wired):
    planned = wired.plan(PlannerOutcome("proposed", t2_plan(catalogue), select((DV, {"claims": CLAIMS, "rows": 5})), REVIEW, ()))
    reply = classify_reply(DV)
    reply.parsed["missing_params"] = [f"{DV}.claims"]                  # the classifier named it already: kept once
    program, ctx = await stub(Fake(classify=[reply]), catalogue)
    assert (await program.run_step(ctx)).status == "succeeded"
    (kw,) = planned.seen
    assert kw["classification"].missing_params == (f"{DV}.claims",)


async def test_the_planner_draft_is_told_the_json_param_it_must_write(make, catalogue, monkeypatch):
    roles, rig, program = await rig_world(make, catalogue, monkeypatch)
    assert (await program.run_step(rig.ctx())).status == "succeeded"
    (draft,) = roles.of("plan.draft")
    text = "\n".join(str(m["content"]) for m in draft.messages)
    assert f'"missing_params": ["{DV}.claims"]' in text


# --- F1b (the lead's rulings R4 and R6, 2026-11-26): a planner that leaves the claims out; a /quick request ---------------------


async def test_a_planner_that_never_writes_the_claims_ends_none_and_opens_no_batch(make, catalogue, monkeypatch):
    roles, rig, program = await rig_world(make, catalogue, monkeypatch, draft=sel((DV, {"rows": 5})))
    outcomes = []
    real = planner.plan_t2

    async def spy(ctx, **kw):
        outcomes.append(await real(ctx, **kw))
        return outcomes[-1]
    monkeypatch.setattr(planner, "plan_t2", spy)
    result = await program.run_step(rig.ctx())                         # the rig's `questions` fails the test on any batch
    assert result.status == "succeeded", result.error
    ((kind, rejections),) = [(o.kind, o.rejections) for o in outcomes]
    assert (kind, rejections) == ("none", (f"{DV}:t2_param_unwritten:claims",))
    assert len(roles.of("plan.repair")) == planner.MAX_PLAN_REPAIRS and not roles.of("plan.review")


async def test_a_quick_request_that_hits_a_json_param_fails_named_and_is_not_escalated(catalogue, wired, recorder):
    planned = wired.plan(AssertionError("a /quick request is never planned"))
    fake = Fake(classify=[classify_reply(DV, DB)])
    program, ctx = await stub(fake, catalogue, request={"text": TEXT, "actor": "telegram:42", "tier_forced": "T1"})
    result = await program.run_step(ctx)
    assert (result.status, result.error.failure, result.error.message) == ("failed", "error", UNASKABLE)
    assert ctx.batches == [] and planned.seen == [] and fake.roles == ["intake.classify"]

    class Conn:
        async def execute(self, sql, params=()):
            pass

    await result.finish(Conn(), 3)
    (data,) = [c[2] for c in recorder if c[:2] == ("event", "run.classified")]
    assert data["tier"] == "T1" and "escalated" not in data["signals"]
