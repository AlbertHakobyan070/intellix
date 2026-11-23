"""Gates (docs/contracts/M3b.md §8; M3-6 acceptance: Binding, L4, Timeout, Re-drive, Matrix, Plan, Branch-local, Gate-kind, Hide).

The pure half (payloads, `auto_ok`, `derived_ids`, `scheduler_payload`, the schema) needs no database. The rest runs on M1's
throwaway
databases (the `pg` marker): the SQL entry points through a connection, `handle_gate_decision` through the real `CommandPump`, and
gate-kind steps over `FakeStepContext` (W0's, read-only) with a real connection for their `finish`."""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.checks.models import CriticVerdict
from ds_agents.db.pool import connect
from ds_agents.engine import commands, gates, questions
from ds_agents.engine.actions import AskOwner, OpenGate, StartStep
from ds_agents.engine.commands import CommandPump, CommandRow, PumpContext
from ds_agents.engine.gates import GateDiverged, GatePayload, PlanBody
from ds_agents.engine.plan_reviser import CataloguePinChanged, NoRecordedSelection
from ds_agents.engine.program import QuestionBatch, QuestionItem, RunSnapshot
from ds_agents.engine.schedule import schedule
from ds_agents.engine.state import Fact, gate_id, question_id
from ds_agents.engine.substrate import StepCancelled
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.plan.canonical import plan_digest
from ds_agents.plan.compiler import Compiled, Invalid, NeedsAnswers, ParamQuestion
from ds_agents.plan.ir import (
    ArtifactContract,
    Budget,
    GateDecision,
    GatePolicy,
    GateState,
    OwnerAsk,
    PlanRevision,
    Preregistration,
    Step,
    ToolGrant,
)
from ds_agents.plan.validator import PlanViolation
from tests.engine.fake_step import FakeStepContext
from tests.engine.support import MemoryBlobs
from tests.engine.test_schedule import FACT, NOW, RUN, att, before, key_of, lock_plan, mk_plan, mk_state, mk_step, ss
from tests.gateway.test_gate_cards import samples

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "contracts" / "schemas" / "gate_payload.v1.json"
REPLY = {"chat_id": 42, "message_id": 9}
KINDS = ("plan", "approve_l2", "approve_l3", "confirm_l4", "review", "deviation", "method_choice", "report", "phase")


# --- the pure half --------


def test_the_payload_schema_file_is_the_generated_one():
    expected = (json.dumps(GatePayload.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        SCHEMA.write_bytes(expected)
    assert SCHEMA.is_file(), f"{SCHEMA} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert SCHEMA.read_bytes().replace(b"\r\n", b"\n") == expected


def test_a_payload_has_the_body_of_its_kind_and_is_discriminated_by_it():
    for kind in KINDS:
        payload, _ = samples()[kind]
        assert GatePayload.model_validate(payload.model_dump(mode="json")) == payload and payload.body.kind == kind
    other = samples()["review"][0].model_dump(mode="json")
    with pytest.raises(ValueError, match="body"):
        GatePayload.model_validate({**other, "kind": "approve_l2"})
    with pytest.raises(ValueError):
        GatePayload.model_validate({**other, "kind": "argus_plan"})
    with pytest.raises(ValueError):
        samples()["confirm_l4"][0].body.__class__(objects=())


def test_the_sha_is_stable_and_changes_with_any_field():
    payload, _ = samples()["approve_l2"]
    assert gates.payload_sha256(payload) == gates.payload_sha256(GatePayload.model_validate(payload.model_dump(mode="json")))
    assert gates.payload_sha256(payload) != gates.payload_sha256(payload.model_copy(update={"prompt": "other"}))


def risky(level="L1", *, grant=None, usd=0.0, kind="tool", gate=None, tier="T2", policy=None):
    step = mk_step("t.a", usd=usd, kind=kind, gate=gate).model_copy(update={"side_effect_max": level})
    if grant:
        step = step.model_copy(update={"tools": (ToolGrant(name="warehouse.write", level=grant),)})
    plan = mk_plan(step)
    return plan.model_copy(update={"policy": policy or plan.policy, "tier": tier, "budgets": Budget(usd=usd, tokens=0, wall_s=0)})


@pytest.mark.parametrize(("plan", "tier", "auto"), [
    (risky(), "T2", True), (risky(), "T1", True),
    (risky(usd=1.0), "T2", False),                                                          # over the policy's USD
    (risky(usd=1.0, policy=GatePolicy(auto_approve_max_usd=1.0)), "T2", True),
    (risky(usd=99.0), "T1", True),                                                          # T1 up to L1 needs no gate at all
    (risky("L2"), "T2", False), (risky("L2"), "T1", False),
    (risky("L2", policy=GatePolicy(auto_approve_max_usd=1.0, auto_approve_max_level="L2")), "T2", True),
    (risky("L3"), "T2", False), (risky("L3"), "T1", False),                                  # L3 and L4 never
    (risky("L4", policy=GatePolicy(auto_approve_max_usd=9.0, auto_approve_max_level="L2")), "T1", False),
    (risky("L1", grant="L3"), "T1", False), (risky("L1", grant="L4"), "T2", False),         # a grant counts, not only the cap
    (risky(gate=before("approve_l3")), "T1", False), (risky(gate=before("confirm_l4")), "T2", False),
    (risky(kind="free"), "T2", False),                                                      # a free step is never auto-approved
    (risky(kind="free"), "T1", True),
])
def test_auto_ok_table(plan, tier, auto):
    assert gates.auto_ok(plan, tier) is auto


def test_auto_ok_counts_the_plans_budget():
    plan = mk_plan(mk_step("t.a"))                                  # budgets.usd 10, steps 0, ceiling 0
    assert gates.auto_ok(plan, "T2") is False
    assert gates.auto_ok(plan.model_copy(update={"policy": GatePolicy(auto_approve_max_usd=10)}), "T2") is True


def test_plan_diff_names_changed_steps_and_params():
    a = mk_plan(mk_step("t.a"), mk_step("t.b"), params={"c.one": {"alpha": 0.05, "n": 3}})
    b = mk_plan(mk_step("t.a", usd=2.0), mk_step("t.c"), revision=2, parent=1, params={"c.one": {"alpha": 0.01, "n": 3}})
    assert gates.plan_diff(None, b) == ()
    assert gates.plan_diff(a, b) == ("step t.a changed", "step t.b removed", "step t.c added",
                                     "param c.one.alpha: 0.05 -> 0.01")
    assert gates.plan_diff(a, a) == ()


def test_the_plan_payload_lists_steps_side_effects_budget_and_cookbooks():
    plan = mk_plan(mk_step("t.a", p50=60), mk_step("t.b", usd=1.5, p50=30), params={"c.one": {"x": 1}})
    plan = plan.model_copy(update={"steps": (plan.steps[0], plan.steps[1].model_copy(update={
        "side_effect_max": "L2", "tools": (ToolGrant(name="warehouse.write", level="L2"),)}))})
    payload = gates.plan_gate_payload(plan, None)
    body = payload.body
    assert isinstance(body, PlanBody) and payload.kind == "plan" and payload.step_id is None and payload.revision == 1
    assert [(s.id, s.level, s.usd, s.eta_s) for s in body.steps] == [("t.a", "L1", 0.0, 60.0), ("t.b", "L2", 1.5, 30.0)]
    assert body.side_effects == ("L2 t.b: warehouse.write",) and body.budget_usd == 10.0 and body.eta_s == 90.0
    assert body.cookbooks == ("c.one",) and body.diff == ()


def test_scheduler_payloads_are_deterministic_per_kind():
    plan = mk_plan(mk_step("t.a").model_copy(update={"tools": (ToolGrant(name="warehouse.write", level="L3", args={"rows": 5}),
                                                               ToolGrant(name="warehouse.drop", level="L4"))}))
    for kind in ("approve_l2", "approve_l3", "confirm_l4", "review", "phase", "deviation"):
        action = OpenGate(gate_id=gate_id(RUN, kind), gate_kind=kind, step_id="t.a", revision=1, attempt=None, when="before",
                          default_action="reject", timeout_s=60, prompt=f"{kind}?")
        first, second = gates.scheduler_payload(action, plan), gates.scheduler_payload(action, plan)
        assert first == second and first.kind == kind and first.step_id == "t.a" and first.prompt == f"{kind}?"
    l3 = gates.scheduler_payload(OpenGate(gate_id=gate_id(RUN, "x"), gate_kind="approve_l3", step_id="t.a", revision=1,
                                          attempt=None, when="before", default_action="reject", timeout_s=1, prompt="p"), plan)
    assert [(w.target, w.rows) for w in l3.body.writes] == [("warehouse.write", 5)]
    report = gates.scheduler_payload(OpenGate(gate_id=gate_id(RUN, "r"), gate_kind="report", step_id=None, revision=1,
                                              attempt=None, when="run", default_action="approve", timeout_s=None,
                                              prompt="Done"), plan)
    assert report.kind == "report" and report.step_id is None and report.body.preview == "Done"
    with pytest.raises(ValueError, match="no method_choice"):
        gates.scheduler_payload(OpenGate(gate_id=gate_id(RUN, "m"), gate_kind="method_choice", step_id="t.a", revision=1,
                                         attempt=None, when="before", default_action="reject", timeout_s=1, prompt="p"), plan)


def a_gated_branch():
    a = mk_step("t.a", gate=before("approve_l3"), tool="svc.a")
    return mk_plan(a, mk_step("t.b")), mk_state()


def test_derived_ids_follow_the_schedule_with_open_rows_removed():
    plan, state = a_gated_branch()
    (open_gate,) = [x for x in schedule(plan, state) if isinstance(x, OpenGate)]
    open_state = mk_state(gates=[GateState(gate_id=open_gate.gate_id, kind="approve_l3", step_id="t.a", status="open",
                                           deadline_at=None)])
    assert gates.derived_ids(plan, open_state) == frozenset({open_gate.gate_id}) == gates.derived_ids(plan, state)


def test_a_changed_key_and_a_removed_step_are_no_longer_derived():
    plan, state = a_gated_branch()
    old = gates.derived_ids(plan, state)
    changed = mk_plan(mk_step("t.a", gate=before("approve_l3"), tool="svc.other"), mk_step("t.b"))
    gone = mk_plan(mk_step("t.b"))
    assert len(old) == 1 and gates.derived_ids(changed, state) and not (gates.derived_ids(changed, state) & old)
    assert gates.derived_ids(gone, state) == frozenset()


# --- the harness for the database half --------


class Substrate:
    def __init__(self):
        self.reconciled = []

    async def reconcile(self, run):
        self.reconciled.append(run)

    async def cancel_step(self, ref, reason):
        pass


class Env:
    def __init__(self, dsn):
        self.dsn, self.substrate, self.pumps = dsn, Substrate(), []

    def sql(self, query, params=()):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cur = conn.execute(query, params)
            return cur.fetchall() if cur.description else []

    def one(self, query, params=()):
        return self.sql(query, params)[0][0]

    def add_run(self, status="running", tier="T2", *, chat=True, run=RUN):
        request = {"text": "x", **({"reply_to": REPLY} if chat else {})}
        self.sql("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                 "VALUES (%s, 'chat', %s, %s, 'T', %s, 'telegram', 'redacted', 'p')", (run, tier, status, Jsonb(request)))
        return run

    @asynccontextmanager
    async def tx(self):
        conn = await connect(self.dsn)
        try:
            async with conn.transaction():
                yield conn
        finally:
            await conn.close()

    def pump(self) -> CommandPump:
        if not self.pumps:
            self.pumps.append(CommandPump(PumpContext(self.dsn, self.substrate, lambda: "p"), poll_s=0.05, probe_s=0.05))
        return self.pumps[0]

    def command(self, kind, payload, *, actor="telegram:42"):
        payload = {"reply_to": REPLY, **payload}
        return self.one("INSERT INTO core.commands (kind, payload, actor) VALUES (%s, %s, %s) RETURNING id",
                        (kind, Jsonb(payload), actor))

    def result(self, cid):
        status, result = self.sql("SELECT status, result FROM core.commands WHERE id = %s", (cid,))[0]
        return status, result

    async def decide(self, gid, action, sha, *, actor="telegram:42", **extra):
        cid = self.command("gate_decision", {"gate_id": gid, "action": action, "payload_sha256": sha, **extra}, actor=actor)
        await self.pump().run_once()
        return self.result(cid)[1]

    def gate(self, gid):
        return self.sql("SELECT status, decided_by, decision, deadline_at IS NULL FROM core.gates WHERE id = %s", (gid,))[0]

    def events(self, kind=None, run=RUN):
        rows = self.sql("SELECT kind, actor, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (run,))
        return [r for r in rows if kind is None or r[0] == kind]

    def outbox(self, kind=None):
        """The cards and edits of gates (the pump notices, keyed cmd:<id>, are in `notices`)."""
        rows = self.sql("SELECT dedupe_key, kind, payload FROM core.outbox WHERE NOT starts_with(dedupe_key, 'cmd:') ORDER BY id")
        return [r for r in rows if kind is None or r[1] == kind]

    def notices(self):
        return self.sql("SELECT payload ->> 'text' FROM core.outbox WHERE starts_with(dedupe_key, 'cmd:') ORDER BY id")

    def counts(self):
        return (self.one("SELECT count(*) FROM core.gates"), self.one("SELECT count(*) FROM core.events"),
                self.one("SELECT count(*) FROM core.outbox"))

    def make_due(self, gid):
        self.sql("UPDATE core.gates SET deadline_at = now() - interval '1 second' WHERE id = %s", (gid,))


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    e.add_run()
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


async def open_sample(env, kind, tag="", *, default=None, timeout_s=86_400, attempt=None):
    payload, dflt = samples()[kind]
    gid = gate_id(RUN, f"t:{kind}:{tag}")
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=gid, gate_kind=kind, step_id=payload.step_id, revision=2,
                                    owner_attempt=attempt, payload=payload, default_action=default or dflt, timeout_s=timeout_s)
    return row


def test_the_handlers_are_registered_by_importing_the_modules():
    assert commands._HANDLERS["gate_decision"][0] is gates.handle_gate_decision
    assert commands._HANDLERS["answer"][0] is questions.handle_answer


# --- Binding, Re-drive --------


async def test_a_gate_is_opened_once_with_its_event_and_card(env):
    row = await open_sample(env, "approve_l2")
    assert row.inserted and row.status == "open" and row.owner_attempt is None and row.deadline_at is not None
    ((kind, actor, data),) = env.events("gate.opened")
    assert (kind, actor) == ("gate.opened", "service:orchestrator")
    assert data["gate_id"] == row.gate_id and data["payload_sha256"] == row.payload_sha256 and data["default_action"] == "reject"
    ((key, okind, payload),) = env.outbox()
    assert key == f"{RUN}:gate:{env.sql('SELECT seq FROM core.events WHERE kind = %s', ('gate.opened',))[0][0]}"
    assert okind == "tg.send" and payload["chat_id"] == 42 and payload["reply_to_message_id"] == 9
    assert payload["track"] == {"kind": "gate", "run_id": RUN, "gate_id": row.gate_id, "step_id": "stats.ab_test.fit",
                                "revision": 2}
    assert env.one("SELECT gate_id FROM core.outbox") == row.gate_id


async def test_a_redrive_adds_no_row_no_event_and_no_card(env):
    first = await open_sample(env, "approve_l2")
    before_counts = env.counts()
    again = await open_sample(env, "approve_l2")
    assert not again.inserted and again.gate_id == first.gate_id and env.counts() == before_counts
    sha = first.payload_sha256
    assert (await env.decide(first.gate_id, "approve", sha))["code"] == "applied"
    settled = env.counts()
    async with env.tx() as conn:
        decision = await gates.decision_of(conn, first.gate_id)
        replay = await gates.open_gate(conn, run_id=RUN, gate_id=first.gate_id, gate_kind="approve_l2",
                                       step_id=first.payload.step_id, revision=2, owner_attempt=None, payload=first.payload,
                                       default_action="reject", timeout_s=86_400)
        assert replay.status == "approved" and not replay.inserted and (await gates.decision_of(conn, first.gate_id)) == decision
    assert decision.action == "approve" and decision.decided_by == "owner:42" and env.counts() == settled


async def test_decision_of_is_none_while_open_and_after_a_cancel(env):
    row = await open_sample(env, "review", attempt=1)
    async with env.tx() as conn:
        assert await gates.decision_of(conn, row.gate_id) is None
        assert await gates.decision_of(conn, gate_id(RUN, "nothing")) is None
        assert await gates.cancel_owned(conn, RUN, row.payload.step_id, 1, "attempt ended") == 1
        assert await gates.decision_of(conn, row.gate_id) is None


async def test_reopening_with_a_different_payload_raises_gate_diverged(env):
    row = await open_sample(env, "approve_l2")
    other = row.payload.model_copy(update={"prompt": "something else"})
    async with env.tx() as conn:
        with pytest.raises(GateDiverged) as caught:
            await gates.open_gate(conn, run_id=RUN, gate_id=row.gate_id, gate_kind="approve_l2", step_id=row.payload.step_id,
                                  revision=2, owner_attempt=None, payload=other, default_action="reject", timeout_s=60)
    assert (caught.value.recorded, caught.value.requested) == (row.payload_sha256, gates.payload_sha256(other))


async def test_a_stale_sha_is_a_conflict_with_no_write(env):
    row = await open_sample(env, "approve_l2")
    snapshot = env.counts()
    result = await env.decide(row.gate_id, "approve", "0" * 64)
    assert (result["ok"], result["code"]) == (False, "conflict") and "out of date" in result["message"]
    assert env.gate(row.gate_id)[:2] == ("open", None) and env.counts()[:2] == snapshot[:2]
    assert env.events("gate.decided") == []


async def test_the_decision_outcomes_not_found_invalid_payload_already_and_invalid_state(env):
    row = await open_sample(env, "approve_l2")
    sha = row.payload_sha256
    assert (await env.decide(gate_id(RUN, "none"), "approve", sha))["code"] == "not_found"
    for actor in ("cli", "system"):
        result = await env.decide(row.gate_id, "approve", sha, actor=actor)
        assert result["code"] == "invalid_payload" and "owner" in result["message"]
    assert env.gate(row.gate_id)[0] == "open"
    assert (await env.decide(row.gate_id, "approve", sha, actor="console:7"))["code"] == "applied"
    assert env.gate(row.gate_id)[1] == "owner:7"
    assert (await env.decide(row.gate_id, "approve", sha))["code"] == "already"
    result = await env.decide(row.gate_id, "reject", sha)
    assert (result["code"], "approved" in result["message"]) == ("invalid_state", True)
    assert len(env.events("gate.decided")) == 1


async def test_choose_needs_one_of_the_options_and_an_edit_without_changes_is_refused(env):
    row = await open_sample(env, "method_choice")
    sha = row.payload_sha256
    assert (await env.decide(row.gate_id, "choose", sha, option="nope"))["code"] == "invalid_payload"
    assert (await env.decide(row.gate_id, "choose", sha))["code"] == "invalid_payload"
    assert env.gate(row.gate_id)[0] == "open"
    assert (await env.decide(row.gate_id, "choose", sha, option="mann_whitney"))["code"] == "applied"
    status, _, decision, _ = env.gate(row.gate_id)
    assert (status, decision["action"], decision["option"]) == ("approved", "choose", "mann_whitney")
    (_, _, data), = env.events("gate.decided")
    assert (data["action"], data["option"], data["decided_by"]) == ("choose", "mann_whitney", "owner:42")


async def test_a_decision_edits_the_card_and_nudges_the_run(env):
    row = await open_sample(env, "approve_l2")
    await env.decide(row.gate_id, "approve", row.payload_sha256)
    ((_, kind, payload),) = env.outbox("tg.edit")
    seq = env.one("SELECT seq FROM core.events WHERE kind = 'gate.decided'")
    assert env.outbox("tg.edit")[0][0] == f"{RUN}:notice:{seq}"
    assert payload["target"] == {"kind": "gate", "gate_id": row.gate_id} and "Approved by owner:42" in payload["text"]
    assert env.substrate.reconciled == [RUN]


# --- L4 --------


async def test_the_database_refuses_an_l4_approval_by_timeout_or_auto_and_an_edit(env):
    row = await open_sample(env, "confirm_l4")
    decision = Jsonb({"gate_id": row.gate_id, "action": "approve", "decided_by": "x", "payload_sha256": row.payload_sha256})
    for status, by in (("approved", "timeout"), ("approved", "auto:gates.auto_approve"), ("edited", "owner:42")):
        with pytest.raises(errors.CheckViolation):
            env.sql("UPDATE core.gates SET status = %s, decision = %s, decided_by = %s, decided_at = now() WHERE id = %s",
                    (status, decision, by, row.gate_id))
    assert env.gate(row.gate_id)[0] == "open"
    env.sql("UPDATE core.gates SET status = 'approved', decision = %s, decided_by = 'owner:42', decided_at = now() WHERE id = %s",
            (decision, row.gate_id))                                      # the owner may
    assert env.gate(row.gate_id)[0] == "approved"
    with pytest.raises(errors.CheckViolation):                           # the default is reject, in the table too
        env.sql("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
                "VALUES (%s, %s, 1, 'confirm_l4', '{}', %s, 'approve')", (gate_id(RUN, "x"), RUN, "a" * 64))


async def test_in_code_l4_has_no_default_but_reject_cannot_be_edited_and_only_the_owner_confirms(env):
    payload, _ = samples()["confirm_l4"]
    with pytest.raises(ValueError, match="defaults to reject"):
        async with env.tx() as conn:
            await gates.open_gate(conn, run_id=RUN, gate_id=gate_id(RUN, "l4"), gate_kind="confirm_l4",
                                  step_id=payload.step_id, revision=2, owner_attempt=None, payload=payload,
                                  default_action="approve", timeout_s=60)
    row = await open_sample(env, "confirm_l4")
    sha = row.payload_sha256
    result = await env.decide(row.gate_id, "edit", sha, changes={"params": {}})
    assert result["code"] == "conflict" and env.gate(row.gate_id)[0] == "open"
    assert (await env.decide(row.gate_id, "approve", sha, actor="cli"))["code"] == "invalid_payload"
    assert (await env.decide(row.gate_id, "approve", sha, actor="system"))["code"] == "invalid_payload"
    assert env.gate(row.gate_id)[0] == "open"
    assert (await env.decide(row.gate_id, "approve", sha))["code"] == "applied"
    assert env.gate(row.gate_id)[:2] == ("approved", "owner:42")


async def test_expire_always_rejects_a_confirm_l4_gate(env):
    row = await open_sample(env, "confirm_l4", timeout_s=60)
    env.make_due(row.gate_id)
    async with env.tx() as conn:
        decision = await gates.expire(conn, row.gate_id)
    assert (decision.action, decision.decided_by) == ("reject", "timeout")
    assert env.gate(row.gate_id)[:2] == ("expired", "timeout")


# --- Timeout --------


async def test_expire_applies_the_default_with_both_events_and_edits_the_card(env):
    row = await open_sample(env, "review", timeout_s=60)                  # default approve
    async with env.tx() as conn:
        assert await gates.expire(conn, row.gate_id) is None             # not due yet
    assert env.events("gate.expired") == [] and env.gate(row.gate_id)[0] == "open"
    env.make_due(row.gate_id)
    async with env.tx() as conn:
        decision = await gates.expire(conn, row.gate_id)
        assert await gates.expire(conn, row.gate_id) is None             # and only once
    assert (decision.action, decision.decided_by, decision.payload_sha256) == ("approve", "timeout", row.payload_sha256)
    assert env.gate(row.gate_id)[:2] == ("expired", "timeout")
    kinds = [(k, a) for k, a, _ in env.events() if k.startswith("gate.") and k != "gate.opened"]
    assert kinds == [("gate.expired", "system"), ("gate.decided", "system")]
    assert env.events("gate.expired")[0][2]["action"] == "approve"
    assert env.events("gate.decided")[0][2]["decided_by"] == "timeout"
    assert "Expired" in env.outbox("tg.edit")[0][2]["text"]


async def test_expire_applies_reject_and_choose_default_and_never_expires_a_plan_or_missing_gate(env):
    reject = await open_sample(env, "approve_l2", timeout_s=60)
    choose = await open_sample(env, "method_choice", timeout_s=60)
    report = await open_sample(env, "report", timeout_s=None)
    env.make_due(reject.gate_id)
    env.make_due(choose.gate_id)
    async with env.tx() as conn:
        assert (await gates.expire(conn, reject.gate_id)).action == "reject"
        decision = await gates.expire(conn, choose.gate_id)
        assert (decision.action, decision.option) == ("choose", "welch")
        assert await gates.expire(conn, report.gate_id) is None and await gates.expire(conn, gate_id(RUN, "none")) is None
    assert env.gate(report.gate_id)[0] == "open" and env.gate(report.gate_id)[3] is True


async def test_a_decision_racing_expire_leaves_one_outcome(env):
    row = await open_sample(env, "approve_l2", timeout_s=60)
    env.make_due(row.gate_id)
    ctx = PumpContext(env.dsn, env.substrate, lambda: "p")
    payload = {"gate_id": row.gate_id, "action": "approve", "payload_sha256": row.payload_sha256}
    command = CommandRow(1, "gate_decision", None, payload, "telegram:42", None, 0)
    deciding, expiring = await connect(env.dsn), await connect(env.dsn)
    try:
        applied = await gates.handle_gate_decision(ctx, deciding, command)           # holds the run and gate locks, uncommitted
        assert applied.result.code == "applied"
        racing = asyncio.create_task(_expire_on(expiring, row.gate_id))
        await asyncio.sleep(0.4)
        assert not racing.done()                                                   # it waits for the decision
        await deciding.commit()
        assert await asyncio.wait_for(racing, 10) is None
    finally:
        await deciding.close()
        await expiring.close()
    assert env.gate(row.gate_id)[:2] == ("approved", "owner:42") and env.events("gate.expired") == []
    assert len(env.events("gate.decided")) == 1


async def _expire_on(conn, gid):
    decision = await gates.expire(conn, gid)
    await conn.commit()
    return decision


async def test_expire_racing_a_decision_gives_the_decision_an_invalid_state(env):
    row = await open_sample(env, "approve_l2", timeout_s=60)
    env.make_due(row.gate_id)
    ctx = PumpContext(env.dsn, env.substrate, lambda: "p")
    payload = {"gate_id": row.gate_id, "action": "approve", "payload_sha256": row.payload_sha256}
    command = CommandRow(1, "gate_decision", None, payload, "telegram:42", None, 0)
    expiring, deciding = await connect(env.dsn), await connect(env.dsn)
    try:
        assert (await gates.expire(expiring, row.gate_id)).action == "reject"        # uncommitted
        racing = asyncio.create_task(gates.handle_gate_decision(ctx, deciding, command))
        await asyncio.sleep(0.4)
        assert not racing.done()
        await expiring.commit()
        late = await asyncio.wait_for(racing, 10)
        await deciding.commit()
    finally:
        await expiring.close()
        await deciding.close()
    assert late.result.code == "invalid_state" and "expired" in late.result.message
    assert env.gate(row.gate_id)[:2] == ("expired", "timeout") and len(env.events("gate.decided")) == 1


# --- Matrix --------


ALLOWED = {"plan": {"approve", "reject", "edit"}, "method_choice": {"choose", "reject"},
           **dict.fromkeys(("approve_l2", "approve_l3", "confirm_l4", "review", "deviation", "report", "phase"),
                           {"approve", "reject"})}


async def test_every_kind_and_action_of_the_matrix(env):
    cases = []
    for kind in KINDS:
        if kind == "plan":
            continue                                                       # needs plan rows: covered below
        row = await open_sample(env, kind)
        for action in ("approve", "reject", "edit", "choose"):
            row = await open_sample(env, kind, tag=action)
            extra = {"changes": {"params": {}}} if action == "edit" else {"option": "welch"} if action == "choose" else {}
            cases.append((kind, action, row, env.command("gate_decision", {"gate_id": row.gate_id, "action": action,
                                                                           "payload_sha256": row.payload_sha256, **extra})))
    await env.pump().run_once()
    for kind, action, row, cid in cases:
        result = env.result(cid)[1]
        if action in ALLOWED[kind]:
            expected = {"approve": "approved", "reject": "rejected", "choose": "approved"}[action]
            assert (result["code"], env.gate(row.gate_id)[0]) == ("applied", expected), (kind, action, result)
        else:
            assert (result["ok"], result["code"], env.gate(row.gate_id)[0]) == (False, "conflict", "open"), (kind, action, result)


async def test_a_plan_gate_refuses_choose_and_a_scheduler_gate_is_never_edited(env):
    plan, state = a_gated_branch()
    (action,) = [x for x in schedule(plan, state) if isinstance(x, OpenGate)]
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind="approve_l3", step_id="t.a", revision=1,
                                    owner_attempt=None, payload=gates.scheduler_payload(action, plan), default_action="reject",
                                    timeout_s=action.timeout_s)
    result = await env.decide(row.gate_id, "edit", row.payload_sha256, changes={"params": {"c.one": {"a": 1}}})
    assert result["code"] == "conflict" and env.gate(row.gate_id)[0] == "open"
    seen = GateState(gate_id=row.gate_id, kind="approve_l3", step_id="t.a", status="open", deadline_at=None)
    assert schedule(plan, mk_state(gates=[seen]))                           # still a plain open gate for schedule()
    assert env.events("gate.decided") == []


# --- the plan gate --------

PLAN_PARAMS = {"c.one": {"alpha": 0.05, "n": 3}}


def gated_plan(*, revision=1, parent=None, prereg=None, params=None) -> PlanRevision:
    return mk_plan(mk_step("t.a", usd=1.0), revision=revision, parent=parent, prereg=prereg,
                   params=PLAN_PARAMS if params is None else params)


def reviser(*, result=None, calls=None):
    async def fn(conn, run_id, parent, changes):
        if calls is not None:
            calls.append(changes)
        if result is not None:
            return result
        params = {c: {**v, **changes["params"].get(c, {})} for c, v in parent.params.items()}
        data = parent.model_dump() | {"revision": parent.revision + 1, "parent_revision": parent.revision, "params": params,
                                      "reason": "owner edit"}
        plan = PlanRevision.model_validate(data)
        return Compiled(plan=plan, digest=plan_digest(plan))
    return fn


@pytest.fixture(autouse=True)
def _no_reviser():
    gates.register_plan_reviser(None)
    yield
    gates.register_plan_reviser(None)


PASSED = CriticVerdict(stage="plan", rubric="agents/charters/critic.plan.md", status="pass", score=0.9, judge=None,
                       same_family=False)  # M5a §10.2: a T2 plan auto-approves only after a passing review


async def open_plan(env, plan, *, tier="T2", parent=None, review=PASSED):
    async with env.tx() as conn:
        return await gates.open_plan_gate(conn, RUN, plan, tier=tier, parent=parent, review=review)


def plan_gate_of(env, revision):
    gid = gate_id(RUN, f"{revision}:_run:plan")
    return gid, env.one("SELECT payload_sha256 FROM core.gates WHERE id = %s", (gid,))


def revisions(env):
    return env.sql("SELECT revision, status, approved_by, locked_at IS NOT NULL, parent_revision FROM core.plan_revisions "
                   "WHERE run_id = %s ORDER BY revision", (RUN,))


def run_status(env):
    return env.one("SELECT status FROM core.runs WHERE id = %s", (RUN,))


async def test_open_plan_gate_gates_the_first_revision_and_waits_for_the_owner(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_plan(env, gated_plan()) == "opened"
    gid, _ = plan_gate_of(env, 1)
    assert env.gate(gid)[0] == "open" and env.gate(gid)[3] is True           # no deadline: the plan stays open
    assert revisions(env) == [(1, "gated", None, False, None)] and run_status(env) == "awaiting_gate"
    assert {k for k, _, _ in env.events()} == {"run.planned", "gate.opened"}
    ((_, kind, payload),) = env.outbox()
    assert kind == "tg.send" and payload["track"]["gate_id"] == gid and "Plan" in payload["text"]
    assert env.one("SELECT default_action FROM core.gates WHERE id = %s", (gid,)) == "reject"
    again = await open_plan(env, gated_plan())                               # a re-drive
    assert again == "opened" and len(env.outbox()) == 1 and len(env.events("gate.opened")) == 1


async def test_a_plan_gate_refuses_choose_and_expire_never_settles_it(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "choose", sha, option="x")
    assert result["ok"] is False and env.gate(gid)[0] == "open"
    async with env.tx() as conn:
        assert await gates.expire(conn, gid) is None
    assert env.gate(gid)[0] == "open"


async def test_approving_revision_1_starts_the_run(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    assert (await env.decide(gid, "approve", sha))["code"] == "applied"
    assert revisions(env) == [(1, "approved", "owner:42", False, None)] and run_status(env) == "running"
    assert env.one("SELECT current_revision FROM core.runs") == 1
    kinds = [k for k, _, _ in env.events()]
    assert kinds.index("gate.decided") < kinds.index("plan.revision_applied") < kinds.index("run.started")
    (_, actor, applied), = env.events("plan.revision_applied")
    assert actor == "owner:42" and applied["revision"] == 1 and applied["digest"] == plan_digest(gated_plan())
    assert env.substrate.reconciled == [RUN]


@pytest.mark.parametrize(("prereg", "locked"), [
    (None, False), (Preregistration(primary_metric="auc"), True),
    (Preregistration(primary_metric="$steps.t.a.metric.name"), False)])
async def test_locked_at_is_set_only_for_a_preregistration_with_no_steps_reference(env, prereg, locked):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan(prereg=prereg))
    gid, sha = plan_gate_of(env, 1)
    await env.decide(gid, "approve", sha)
    assert revisions(env)[0][3] is locked


async def test_rejecting_revision_1_cancels_the_run(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    assert (await env.decide(gid, "reject", sha))["code"] == "applied"
    assert revisions(env) == [(1, "rejected", None, False, None)] and run_status(env) == "cancelled"
    (_, _, data), = env.events("run.cancelled")
    assert (data["reason"], data["resumable"]) == ("plan_rejected", False)
    assert env.sql("SELECT count(*) FROM core.step_attempts")[0][0] == 0


async def test_a_run_that_cannot_start_refuses_the_approval_and_stays_gated(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    env.sql("UPDATE core.runs SET status = 'cancelled'")
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "approve", sha)
    assert (result["code"], "cancelled" in result["message"]) == ("invalid_state", True)
    assert env.gate(gid)[0] == "open" and revisions(env)[0][1] == "gated"


def free(plan: PlanRevision) -> PlanRevision:
    """The plan with a zero budget, so that it is auto-approved under a zero ceiling."""
    # M5a §10.2: a confirmatory plan auto-approves only when the policy allows it
    return plan.model_copy(update={"budgets": Budget(usd=0, tokens=0, wall_s=0),
                                   "policy": plan.policy.model_copy(update={"auto_approve_confirmatory": True})})


async def approved_first(env, *, revision_1=None):
    env.sql("UPDATE core.runs SET status = 'planning'")
    plan = revision_1 or free(mk_plan(mk_step("t.a"), params=PLAN_PARAMS))
    assert await open_plan(env, plan) == "auto"
    return plan


async def test_auto_approval_writes_the_row_and_both_events_but_sends_no_card(env):
    plan = await approved_first(env)
    gid, sha = plan_gate_of(env, 1)
    status, by, decision, _ = env.gate(gid)
    assert (status, by, decision["action"], decision["decided_by"]) == ("approved", "auto:gates.auto_approve", "approve",
                                                                         "auto:gates.auto_approve")
    assert revisions(env) == [(1, "approved", "auto:gates.auto_approve", False, None)] and run_status(env) == "running"
    assert [k for k, _, _ in env.events()] == ["gate.opened", "gate.decided", "plan.revision_applied", "run.started"]
    assert env.events("gate.decided")[0][1] == "system" and env.outbox() == []
    assert await open_plan(env, plan) == "auto" and len(env.events()) == 4          # a re-drive writes nothing again


async def test_a_plan_with_l3_is_never_auto_approved(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    step = mk_step("t.a").model_copy(update={"side_effect_max": "L3"})
    assert await open_plan(env, mk_plan(step), tier="T1") == "opened"
    assert run_status(env) == "awaiting_gate"


async def test_a_replan_proposal_is_approved_by_superseding_the_previous_revision(env):
    plan1 = await approved_first(env)
    plan2 = gated_plan(revision=2, parent=1)
    assert await open_plan(env, plan2, parent=plan1) == "opened"
    assert run_status(env) == "running" and "run.planned" not in [k for k, _, _ in env.events()]    # branch-local: no status
    gid, sha = plan_gate_of(env, 2)
    assert (await env.decide(gid, "approve", sha))["code"] == "applied"
    assert [(r[0], r[1]) for r in revisions(env)] == [(1, "superseded"), (2, "approved")] and run_status(env) == "running"
    assert env.one("SELECT count(*) FROM core.plan_revisions WHERE status = 'approved'") == 1
    assert env.one("SELECT current_revision FROM core.runs") == 2
    with pytest.raises(errors.UniqueViolation):                                   # plan_one_approved at the table
        env.sql("UPDATE core.plan_revisions SET status = 'approved' WHERE revision = 1")
    assert len(env.events("run.started")) == 1                                   # started once, at revision 1


async def test_rejecting_a_replan_proposal_only_rejects_the_revision(env):
    plan1 = await approved_first(env)
    await open_plan(env, gated_plan(revision=2, parent=1), parent=plan1)
    gid, sha = plan_gate_of(env, 2)
    assert (await env.decide(gid, "reject", sha))["code"] == "applied"
    assert [(r[0], r[1]) for r in revisions(env)] == [(1, "approved"), (2, "rejected")] and run_status(env) == "running"
    assert env.events("run.cancelled") == []                                      # the driver ends the run (M3a §6.5)


async def test_a_replan_proposal_shows_what_changed(env):
    plan1 = await approved_first(env)
    await open_plan(env, gated_plan(revision=2, parent=1), parent=plan1)
    gid, _ = plan_gate_of(env, 2)
    body = GatePayload.model_validate(env.one("SELECT payload FROM core.gates WHERE id = %s", (gid,))).body
    assert body.diff and any(line.startswith("step t.a") for line in body.diff)


async def test_without_a_reviser_an_edit_is_invalid_state_naming_m4b(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert (result["code"], "M4b" in result["message"]) == ("invalid_state", True)
    assert env.gate(gid)[0] == "open" and len(revisions(env)) == 1


@pytest.mark.parametrize("changes", [
    {"params": {"c.one": {"nope": 1}}}, {"params": {"c.other": {"alpha": 1}}}, {"params": {}}, {"alpha": 1},
    {"params": {"c.one": {"alpha": 0.01}}, "x": 1}, {"params": {"c.one": 5}}, {"params": {"c.one": {}}}])
async def test_an_edit_that_is_not_params_of_the_plan_leaves_the_gate_open(env, changes):
    gates.register_plan_reviser(reviser())
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "edit", sha, changes=changes)
    assert result["code"] == "invalid_payload" and env.gate(gid)[0] == "open" and len(revisions(env)) == 1


@pytest.mark.parametrize("verdict", [
    Invalid(violations=(PlanViolation(code="V001", message="alpha must be in (0, 1)"),)),
    NeedsAnswers(questions=(ParamQuestion(cookbook="c.one", param="metric", type="str"),))])
async def test_an_edit_the_reviser_refuses_writes_nothing_and_says_why(env, verdict):
    gates.register_plan_reviser(reviser(result=verdict))
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    snapshot = (env.counts()[:2], revisions(env))
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 1.5}}})
    assert result["code"] == "invalid_payload" and result["message"].startswith("The edit does not compile")
    assert env.gate(gid)[0] == "open" and (env.counts()[:2], revisions(env)) == snapshot
    assert env.events("gate.decided") == [] and env.events("plan.revision_proposed") == []


@pytest.mark.parametrize("exc", [CataloguePinChanged("stats.x 1 (abc) is not in the catalogue as the plan pinned it"),
                                 NoRecordedSelection("run r has no selection")])
async def test_an_edit_after_the_catalogue_moved_is_invalid_state_with_the_text_not_internal_error(env, exc):
    async def moved(conn, run_id, parent, changes):
        raise exc
    gates.register_plan_reviser(moved)
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert result["code"] == "invalid_state" and result["message"] == str(exc)
    assert env.gate(gid)[0] == "open" and len(revisions(env)) == 1


async def test_a_plan_edit_makes_a_new_revision_gate_and_card(env):
    calls = []
    gates.register_plan_reviser(reviser(calls=calls))
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    changes = {"params": {"c.one": {"alpha": 0.01}}}
    assert (await env.decide(gid, "edit", sha, changes=changes))["code"] == "applied"
    assert calls == [changes] and env.gate(gid)[0] == "edited"
    assert revisions(env) == [(1, "superseded", None, False, None), (2, "gated", None, False, 1)]
    assert run_status(env) == "awaiting_gate"
    gid2, sha2 = plan_gate_of(env, 2)
    assert gid2 != gid and sha2 != sha and env.gate(gid2)[0] == "open"
    (_, _, proposed), = env.events("plan.revision_proposed")
    assert proposed["revision"] == 2 and proposed["parent_revision"] == 1
    assert len(env.outbox("tg.send")) == 2 and len(env.outbox("tg.edit")) == 1            # a new card, the old one settled
    body = GatePayload.model_validate(env.one("SELECT payload FROM core.gates WHERE id = %s", (gid2,))).body
    assert body.diff == ("param c.one.alpha: 0.05 -> 0.01",)
    assert (await env.decide(gid, "approve", sha))["code"] == "invalid_state"             # the old card is dead
    assert (await env.decide(gid2, "approve", sha2))["code"] == "applied"                 # the first approval starts the run
    assert [(r[0], r[1]) for r in revisions(env)] == [(1, "superseded"), (2, "approved")] and run_status(env) == "running"


async def test_editing_a_replan_proposal_proposes_the_next_revision(env):
    gates.register_plan_reviser(reviser())
    plan1 = await approved_first(env)
    await open_plan(env, gated_plan(revision=2, parent=1), parent=plan1)
    gid, sha = plan_gate_of(env, 2)
    assert (await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"n": 9}}}))["code"] == "applied"
    assert [(r[0], r[1]) for r in revisions(env)] == [(1, "approved"), (2, "superseded"), (3, "gated")]
    assert run_status(env) == "running"
    gid3, sha3 = plan_gate_of(env, 3)
    await env.decide(gid3, "approve", sha3)
    assert [(r[0], r[1]) for r in revisions(env)] == [(1, "superseded"), (2, "superseded"), (3, "approved")]


async def test_an_edit_that_changes_nothing_and_a_reviser_that_returns_a_wrong_plan_are_refused(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    plan = gated_plan()
    await open_plan(env, plan)
    gid, sha = plan_gate_of(env, 1)
    same = Compiled(plan=PlanRevision.model_validate(plan.model_dump() | {"revision": 2, "parent_revision": 1}), digest="x")
    # revision 2 with identical content differs only in revision/parent: the digest ignores them
    gates.register_plan_reviser(reviser(result=same))
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.05}}})
    assert (result["code"], "nothing" in result["message"]) == ("invalid_payload", True)
    wrong = Compiled(plan=PlanRevision.model_validate(plan.model_dump() | {"revision": 1}), digest="x")
    gates.register_plan_reviser(reviser(result=wrong))
    assert (await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}}))["code"] == "invalid_payload"
    assert env.gate(gid)[0] == "open"


async def test_the_reviser_fixture_compiles_deterministically(env):
    fn = reviser()
    parent = gated_plan()
    changes = {"params": {"c.one": {"alpha": 0.01}}}
    first, second = await fn(None, RUN, parent, changes), await fn(None, RUN, parent, changes)
    assert first.digest == second.digest != plan_digest(parent)


async def test_apply_lock_revision_applies_the_next_approved_revision_with_the_lock(env):
    plan = free(lock_plan())
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_plan(env, plan, tier="T2") == "auto"
    assert revisions(env)[0][3] is False                                       # a $steps. reference: not locked yet
    facts = [Fact(step_id="t.p", output="metric", value=FACT)]
    async with env.tx() as conn:
        locked = await gates.apply_lock_revision(conn, RUN, plan, facts, revision=2)
    assert locked.revision == 2 and locked.parent_revision == 1 and locked.preregistration.primary_metric == "auc"
    assert [(r[0], r[1], r[3], r[4]) for r in revisions(env)] == [(1, "superseded", False, None), (2, "approved", True, 1)]
    assert [k for k, _, _ in env.events() if k.startswith("plan.")] == ["plan.revision_applied", "plan.revision_proposed",
                                                                        "plan.revision_applied", "plan.locked"]
    assert env.one("SELECT count(*) FROM core.gates") == 1                       # no gate (M3a-D16)


# --- Branch-local, no chat, cancel --------


async def test_a_gate_on_one_branch_blocks_only_that_branch_and_leaves_the_run_status(env):
    plan, state = a_gated_branch()
    first = schedule(plan, state)
    (action,) = [x for x in first if isinstance(x, OpenGate)]
    assert [x.step_id for x in first if isinstance(x, StartStep)] == ["t.b"]
    async with env.tx() as conn:
        await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind=action.gate_kind, step_id="t.a", revision=1,
                              owner_attempt=None, payload=gates.scheduler_payload(action, plan),
                              default_action=action.default_action, timeout_s=action.timeout_s)
    waiting = mk_state(gates=[GateState(gate_id=action.gate_id, kind="approve_l3", step_id="t.a", status="open",
                                        deadline_at=None)])
    assert [x.step_id for x in schedule(plan, waiting) if isinstance(x, StartStep)] == ["t.b"]
    assert run_status(env) == "running"
    assert env.sql("SELECT status FROM core.runs") == [("running",)]


async def test_a_run_with_no_chat_opens_its_gate_with_no_card_and_a_degradation(env):
    other = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BE"
    env.add_run(chat=False, run=other)
    payload, _ = samples()["approve_l2"]
    payload = payload.model_copy(update={"run_id": other})
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=other, gate_id=gate_id(other, "x"), gate_kind="approve_l2",
                                    step_id=payload.step_id, revision=2, owner_attempt=None, payload=payload,
                                    default_action="reject", timeout_s=60)
    assert row.inserted and env.outbox() == []
    ((_, actor, data),) = env.events("service.degraded", run=other)
    assert actor == "service:orchestrator" and data == {"service": "gateway_cards", "reason": "gate_card_no_chat"}
    result = await env.decide(row.gate_id, "approve", row.payload_sha256)
    assert result["code"] == "applied" and env.outbox() == []                      # no card, so no edit either
    assert env.notices() == [("Fit the model: approved.",)]


async def test_cancel_owned_ends_the_attempts_own_gates_and_questions_and_keeps_the_schedulers(env):
    owned = await open_sample(env, "review", "own", attempt=3)
    other_attempt = await open_sample(env, "review", "other", attempt=4)
    scheduler = await open_sample(env, "approve_l2", "sched")
    item = QuestionItem(question_id(RUN, "own:q"), "alpha: level", (), "0.05")
    async with env.tx() as conn:
        await questions.open_batch(conn, run_id=RUN, batch=QuestionBatch(questions.batch_id(RUN, "own:q"), (item,), 60),
                                   step_id=owned.payload.step_id, owner_attempt=3)
    async with env.tx() as conn:
        assert await gates.cancel_owned(conn, RUN, owned.payload.step_id, 3, "attempt cancelled") == 2
        assert await gates.cancel_owned(conn, RUN, owned.payload.step_id, 3, "attempt cancelled") == 0
    assert env.gate(owned.gate_id)[0] == "cancelled" and env.gate(other_attempt.gate_id)[0] == "open"
    assert env.gate(scheduler.gate_id)[0] == "open"
    assert env.one("SELECT status FROM core.questions") == "cancelled"
    assert [k for k, _, _ in env.events() if k.endswith(".cancelled")] == ["gate.cancelled", "question.cancelled"]
    assert env.events("gate.cancelled")[0][2]["reason"] == "attempt cancelled"
    async with env.tx() as conn:
        assert await gates.cancel_all(conn, RUN, "run ended") == 2
    assert {env.gate(g.gate_id)[0] for g in (other_attempt, scheduler)} == {"cancelled"}
    assert len(env.outbox("tg.edit")) == 4
    assert (await env.decide(scheduler.gate_id, "approve", scheduler.payload_sha256))["code"] == "invalid_state"


# --- Hide --------


async def test_hide_edits_the_card_of_a_row_the_plan_no_longer_derives_and_keeps_it_open(env):
    plan, state = a_gated_branch()
    (action,) = [x for x in schedule(plan, state) if isinstance(x, OpenGate)]
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind="approve_l3", step_id="t.a", revision=1,
                                    owner_attempt=None, payload=gates.scheduler_payload(action, plan), default_action="reject",
                                    timeout_s=60)
    open_state = mk_state(gates=[GateState(gate_id=row.gate_id, kind="approve_l3", step_id="t.a", status="open",
                                           deadline_at=None)])
    async with env.tx() as conn:
        assert await gates.hide_underived(conn, plan, open_state) == ()                      # still derived: nothing
    changed = mk_plan(mk_step("t.a", gate=before("approve_l3"), tool="svc.other"), mk_step("t.b"))
    async with env.tx() as conn:
        assert await gates.hide_underived(conn, changed, open_state) == (row.gate_id,)
        assert await gates.hide_underived(conn, changed, open_state) == (row.gate_id,)       # idempotent in effect
    edits = env.outbox("tg.edit")
    assert len(edits) == 1 and "No longer needed: the plan changed" in edits[0][2]["text"]
    assert edits[0][2].get("buttons", []) == []
    assert env.gate(row.gate_id)[0] == "open"
    async with env.tx() as conn:
        assert gates.derived_ids(plan, open_state) == frozenset({row.gate_id})                  # the key came back: same row
    assert (await env.decide(row.gate_id, "approve", row.payload_sha256))["code"] == "applied"
    gone = mk_plan(mk_step("t.b"))
    async with env.tx() as conn:
        assert await gates.hide_underived(conn, gone, mk_state(draining=True)) == ()          # nothing while draining


async def test_hide_covers_scheduler_questions_and_skips_in_step_and_plan_rows(env):
    plan = mk_plan(mk_step("t.a", on_exhausted="ask_owner"))
    state = mk_state(steps=[ss("t.a", att(1, 1, "failed", key_of(plan, "t.a"), failure="error"))])
    (ask,) = [x for x in schedule(plan, state) if isinstance(x, AskOwner)]
    async with env.tx() as conn:
        await questions.open_batch(conn, run_id=RUN, batch=questions.questions_for(ask, 3600), step_id="t.a", owner_attempt=None)
    in_step = await open_sample(env, "review", "instep", attempt=1)
    assert gates.derived_ids(plan, state) == frozenset({ask.question_id})
    gone = mk_plan(mk_step("t.b"))
    async with env.tx() as conn:
        assert await gates.hide_underived(conn, gone, mk_state()) == (ask.question_id,)
    assert question_id(RUN, "1:t.a:1:ask_owner") == ask.question_id
    assert env.one("SELECT status FROM core.questions") == "open" and env.gate(in_step.gate_id)[0] == "open"
    assert "No longer needed" in env.outbox("tg.edit")[0][2]["text"]


# --- Gate-kind steps (§8.7) --------


def snapshot() -> RunSnapshot:
    return RunSnapshot(run_id=RUN, project_id="chat", tier="T2", title="T", status="running", drain_requested=False,
                       draining_mode=None, data_policy="cloud_ok", engines_profile="p", engines_snapshot=None, request={},
                       last_seq=0, driver_epoch=1, now=NOW, revision=None, attempts=(), attached=frozenset())


def ask_step(ask: OwnerAsk, outputs=("answer",)) -> Step:
    return Step(id="stats.ask", title="Ask the owner", kind="gate", ask=ask, resource="interactive",
                outputs=tuple(ArtifactContract(name=o, kind="result.json") for o in outputs),
                budget=Budget(usd=0, tokens=0, wall_s=0))


async def instant(_seconds):
    await asyncio.sleep(0)


def step_ctx(step, *, expire=False, default_options=None):
    kw = {"sleep": instant} if expire else {}
    return FakeStepContext(FakeSubstrate(), snapshot(), mk_plan(step), step, blobs=MemoryBlobs(), holds_slot=False,
                           default_options=default_options, **kw)


async def waiting(ctx, collection):
    for _ in range(1000):
        if collection():
            return
        await asyncio.sleep(0)
    raise AssertionError("the step never asked")


def body_of(ctx, result, name="answer"):
    (out,) = [o for o in result.outputs if o.name == name]
    return json.loads(ctx.blobs.blobs[out.sha256])


async def test_an_approve_ask_is_a_review_gate_and_its_approval_succeeds_the_attempt(env):
    step = ask_step(OwnerAsk(kind="approve", prompt="Go on?", default="reject", timeout_s=3600))
    ctx = step_ctx(step)
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.gates)
    (gid, request), = ctx.gates.items()
    assert gid == gate_id(RUN, "stats.ask:1:ask") and request.gate_kind == "review" and request.default_action == "reject"
    assert (request.timeout_s, request.payload.prompt, request.payload.step_id) == (3600, "Go on?", "stats.ask")
    assert ctx.status == "waiting_gate" or ctx.slot_log == ()                      # a gate-kind attempt holds no slot
    ctx.decide_gate(GateDecision(gate_id=gid, action="approve", decided_by="owner:42", payload_sha256=ctx.gate_sha(gid)))
    result = await task
    assert result.status == "succeeded" and body_of(ctx, result) == {"action": "approve", "option": None, "values": {}}
    assert [o.alias for o in result.outputs] == [f"art://chat/{RUN}/stats.ask/answer"] and result.finish is not None


async def test_a_choose_ask_offers_its_options_and_returns_the_choice(env):
    step = ask_step(OwnerAsk(kind="choose", prompt="Which?", options=("welch", "mann_whitney"), default="welch"))
    ctx = step_ctx(step)
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.gates)
    (gid, request), = ctx.gates.items()
    assert request.gate_kind == "method_choice" and request.default_action == "choose_default"
    assert [o.id for o in request.payload.body.options] == ["welch", "mann_whitney"]
    assert request.payload.body.default_option == "welch"
    ctx.decide_gate(GateDecision(gate_id=gid, action="choose", decided_by="owner:42", payload_sha256=ctx.gate_sha(gid),
                                 option="mann_whitney"))
    result = await task
    assert body_of(ctx, result) == {"action": "choose", "option": "mann_whitney", "values": {}}


async def test_a_choose_ask_with_no_default_defaults_to_reject():
    step = ask_step(OwnerAsk(kind="choose", prompt="Which?", options=("a", "b")))
    ctx = step_ctx(step, expire=True)
    result = await gates.run_gate_step(ctx)
    (request,) = ctx.gates.values()
    assert request.default_action == "reject" and result.status == "cancelled"


async def test_a_question_ask_asks_one_batch_with_the_defaults_per_field():
    step = ask_step(OwnerAsk(kind="question", prompt="Value?", fields=("alpha", "metric"), default={"alpha": 0.05}, timeout_s=60))
    ctx = step_ctx(step)
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.question_rows)
    ids = {f: question_id(RUN, f"stats.ask:1:ask:{f}") for f in ("alpha", "metric")}
    assert set(ctx.question_rows) == set(ids.values())
    batch = ctx._held.questions[ids["alpha"]].batch
    assert batch.batch_id == questions.batch_id(RUN, "stats.ask:1:ask:alpha") and batch.timeout_s == 60
    items = {i.question_id: i for i in batch.items}
    assert items[ids["alpha"]].default_option == "0.05" and items[ids["metric"]].default_option is None
    assert items[ids["alpha"]].text == "alpha: Value?"
    ctx.answer(ids["alpha"], None, 0.01)
    ctx.answer(ids["metric"], None, "auc")
    result = await task
    assert result.status == "succeeded"
    assert body_of(ctx, result) == {"action": "answer", "option": None, "values": {"alpha": 0.01, "metric": "auc"}}


async def test_an_expiry_with_approve_or_choose_default_succeeds_and_with_reject_ends_rejected():
    approve = ask_step(OwnerAsk(kind="approve", prompt="Go?", default="approve", timeout_s=1))
    ctx = step_ctx(approve, expire=True)
    result = await gates.run_gate_step(ctx)
    assert result.status == "succeeded" and body_of(ctx, result)["action"] == "approve"
    choose = ask_step(OwnerAsk(kind="choose", prompt="Which?", options=("a", "b"), default="b", timeout_s=1))
    gid = gate_id(RUN, "stats.ask:1:ask")
    ctx = step_ctx(choose, expire=True, default_options={gid: "b"})
    result = await gates.run_gate_step(ctx)
    assert result.status == "succeeded" and body_of(ctx, result) == {"action": "choose", "option": "b", "values": {}}
    reject = ask_step(OwnerAsk(kind="approve", prompt="Go?", default="reject", timeout_s=1))
    ctx = step_ctx(reject, expire=True)
    result = await gates.run_gate_step(ctx)
    assert result.status == "cancelled" and result.outputs == () and result.finish is None
    assert (result.error.failure, "expired" in result.error.message) == ("rejected", True)


async def test_a_rejection_ends_the_attempt_cancelled_with_failure_rejected():
    ctx = step_ctx(ask_step(OwnerAsk(kind="approve", prompt="Go?", default="approve")))
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.gates)
    (gid, _), = ctx.gates.items()
    ctx.decide_gate(GateDecision(gate_id=gid, action="reject", decided_by="owner:42", payload_sha256=ctx.gate_sha(gid),
                                 feedback="not now"))
    result = await task
    assert (result.status, result.error.failure) == ("cancelled", "rejected") and "owner" in result.error.message


async def test_a_question_ask_defaults_when_its_deadline_passes():
    step = ask_step(OwnerAsk(kind="question", prompt="Value?", fields=("alpha",), default={"alpha": 0.05}, timeout_s=1))
    ctx = step_ctx(step, expire=True)
    result = await gates.run_gate_step(ctx)
    assert result.status == "succeeded"
    assert body_of(ctx, result) == {"action": "default", "option": None, "values": {"alpha": 0.05}}


async def test_the_declared_outputs_are_written_to_the_blob_store_and_registered_in_finish(env):
    step = ask_step(OwnerAsk(kind="approve", prompt="Go?", default="approve", timeout_s=1), outputs=("answer", "note"))
    ctx = step_ctx(step, expire=True)
    result = await gates.run_gate_step(ctx)
    assert [o.name for o in result.outputs] == ["answer", "note"] and len({o.sha256 for o in result.outputs}) == 1
    assert ctx.blobs.blobs[result.outputs[0].sha256] == b'{"action":"approve","option":null,"values":{}}'
    async with env.tx() as conn:
        await result.finish(conn, 5)
        await result.finish(conn, 5)                                                    # idempotent
    rows = env.sql("SELECT alias, kind, sha256, revision, attempt, storage FROM core.artifacts ORDER BY alias")
    assert [(r[0], r[1]) for r in rows] == [(f"art://chat/{RUN}/stats.ask/answer", "result.json"),
                                           (f"art://chat/{RUN}/stats.ask/note", "result.json")]
    assert {r[2] for r in rows} == {result.outputs[0].sha256} and {(r[3], r[4], r[5]) for r in rows} == {(1, 1, "cas")}
    assert len(env.events("artifact.registered")) == 2


async def test_a_gate_kind_step_with_no_declared_output_has_no_body():
    ctx = step_ctx(ask_step(OwnerAsk(kind="approve", prompt="Go?", default="approve", timeout_s=1), outputs=()), expire=True)
    result = await gates.run_gate_step(ctx)
    assert result.status == "succeeded" and result.outputs == ()


async def test_a_cancel_while_waiting_propagates_step_cancelled():
    ctx = step_ctx(ask_step(OwnerAsk(kind="approve", prompt="Go?", default="approve")))
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.gates)
    await ctx.cancel("owner")
    with pytest.raises(StepCancelled):
        await task


# --- review fixes --------


@pytest.mark.parametrize("kind", ["approve_l2", "approve_l3", "deviation", "method_choice"])
async def test_timeout_default_table(env, kind):
    row = await open_sample(env, kind, "approve", default="approve", timeout_s=60) if kind != "method_choice" else None
    if row is None:                                                    # a method choice with no default option rejects
        payload, _ = samples()[kind]
        bare = payload.model_copy(update={"body": payload.body.model_copy(update={"default_option": None})})
        async with env.tx() as conn:
            row = await gates.open_gate(conn, run_id=RUN, gate_id=gate_id(RUN, "bare"), gate_kind=kind, step_id=payload.step_id,
                                        revision=2, owner_attempt=None, payload=bare, default_action="approve", timeout_s=60)
    env.make_due(row.gate_id)
    async with env.tx() as conn:
        decision = await gates.expire(conn, row.gate_id)
    assert (decision.action, decision.decided_by) == ("reject", "timeout")


# M5a §10.4: a report gate keeps its timeout (tests/engine/test_gates_m5.py)
@pytest.mark.parametrize("kind", ["phase"])
async def test_phase_is_never_automatic(env, kind):
    row = await open_sample(env, kind, timeout_s=60)
    assert row.deadline_at is None and env.gate(row.gate_id)[3] is True
    async with env.tx() as conn:
        assert await gates.expire(conn, row.gate_id) is None
    assert env.gate(row.gate_id)[0] == "open"


async def test_db_refuses_l4_expired_with_approve(env):
    row = await open_sample(env, "confirm_l4")
    decision = Jsonb({"gate_id": row.gate_id, "action": "approve", "decided_by": "timeout", "payload_sha256": row.payload_sha256})
    with pytest.raises(errors.CheckViolation):
        env.sql("UPDATE core.gates SET status = 'expired', decision = %s, decided_by = 'timeout', decided_at = now() "
                "WHERE id = %s", (decision, row.gate_id))
    assert env.gate(row.gate_id)[0] == "open"


async def lock_scenario(env):
    """Revision 1 auto-approved (a $steps. pre-registration), revision 2 gated, both with parameters."""
    plan1 = free(lock_plan()).model_copy(update={"params": PLAN_PARAMS})
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_plan(env, plan1) == "auto"
    plan2 = plan1.model_copy(update={"revision": 2, "parent_revision": 1, "reason": "replan",
                                     "budgets": Budget(usd=10, tokens=0, wall_s=0)})
    assert await open_plan(env, plan2, parent=plan1) == "opened"
    return plan1, plan2


async def test_the_approved_plan_is_the_one_the_card_showed(env):
    gates.register_plan_reviser(reviser())
    plan1 = await approved_first(env)
    plan2, plan3 = gated_plan(revision=2, parent=1), gated_plan(revision=3, parent=1, params={"c.one": {"alpha": 0.5, "n": 1}})
    await open_plan(env, plan2, parent=plan1)
    await open_plan(env, plan3, parent=plan1)                           # revision 3 is taken by another proposal
    gid, sha = plan_gate_of(env, 2)
    before_rows = revisions(env)
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"n": 9}}})
    assert result["code"] == "invalid_payload" and env.gate(gid)[0] == "open" and revisions(env) == before_rows
    assert env.events("plan.revision_proposed") == []
    assert env.one("SELECT digest FROM core.plan_revisions WHERE revision = 3") == plan_digest(plan3)


async def test_stale_proposal_cannot_regress_a_lock_revision(env):
    plan1, plan2 = await lock_scenario(env)
    async with env.tx() as conn:
        await gates.apply_lock_revision(conn, RUN, plan1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=3)
    gid, sha = plan_gate_of(env, 2)
    before_rows = revisions(env)
    for action, extra in (("approve", {}), ("edit", {"changes": {"params": {"c.one": {"n": 9}}}})):
        gates.register_plan_reviser(reviser())
        result = await env.decide(gid, action, sha, **extra)
        assert result["code"] == "invalid_state" and env.gate(gid)[0] == "open"
    assert revisions(env) == before_rows and env.one("SELECT current_revision FROM core.runs") == 3


async def test_a_lock_action_applied_twice_is_a_no_op(env):
    plan = free(lock_plan())
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, plan)
    facts = [Fact(step_id="t.p", output="metric", value=FACT)]
    async with env.tx() as conn:
        first = await gates.apply_lock_revision(conn, RUN, plan, facts, revision=2)
    snapshot = (revisions(env), len(env.events()))
    async with env.tx() as conn:
        again = await gates.apply_lock_revision(conn, RUN, plan, facts, revision=2)
    assert again == first and (revisions(env), len(env.events())) == snapshot


async def test_reject_after_cancel_is_a_typed_result(env):
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    env.sql("UPDATE core.runs SET status = 'cancelled'")
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "reject", sha)
    assert (result["code"], env.gate(gid)[0]) == ("invalid_state", "open")


async def test_edit_after_cancel_opens_nothing(env):
    gates.register_plan_reviser(reviser())
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    env.sql("UPDATE core.runs SET status = 'cancelled'")
    gid, sha = plan_gate_of(env, 1)
    before_rows = (revisions(env), env.counts()[:2])
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert result["code"] == "invalid_state" and (revisions(env), env.counts()[:2]) == before_rows


async def test_a_hidden_gate_whose_key_returned_gets_its_buttons_back(env):
    plan, state = a_gated_branch()
    (action,) = [x for x in schedule(plan, state) if isinstance(x, OpenGate)]
    async with env.tx() as conn:
        row = await gates.open_gate(conn, run_id=RUN, gate_id=action.gate_id, gate_kind="approve_l3", step_id="t.a", revision=1,
                                    owner_attempt=None, payload=gates.scheduler_payload(action, plan), default_action="reject",
                                    timeout_s=60)
    open_state = mk_state(gates=[GateState(gate_id=row.gate_id, kind="approve_l3", step_id="t.a", status="open",
                                           deadline_at=None)])
    changed = mk_plan(mk_step("t.a", gate=before("approve_l3"), tool="svc.other"), mk_step("t.b"))
    async with env.tx() as conn:
        await gates.hide_underived(conn, changed, open_state)
    assert len(env.outbox("tg.edit")) == 1
    back = plan.model_copy(update={"revision": 2, "parent_revision": 1})
    back_state = mk_state(revision=2, gates=open_state.gates)
    async with env.tx() as conn:
        await gates.hide_underived(conn, back, back_state)
        await gates.hide_underived(conn, back, back_state)                                  # once
    edits = env.outbox("tg.edit")
    assert len(edits) == 2 and "No longer needed" not in edits[1][2]["text"]
    assert [b["callback_data"].split(":")[1] for r in edits[1][2]["buttons"] for b in r] == ["approve", "reject"]


# --- verifier findings (wave 1, round 2) --------


async def test_a_lock_on_a_revision_taken_by_another_plan_raises(env):
    plan1, plan2 = await lock_scenario(env)                                    # revision 2 is a gated proposal
    before_rows = revisions(env)
    with pytest.raises(gates.RevisionTaken):
        async with env.tx() as conn:
            await gates.apply_lock_revision(conn, RUN, plan1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=2)
    assert revisions(env) == before_rows


async def test_open_plan_gate_on_a_revision_taken_by_another_plan_raises(env):
    plan1 = free(lock_plan())
    env.sql("UPDATE core.runs SET status = 'planning'")
    assert await open_plan(env, plan1) == "auto"
    async with env.tx() as conn:
        await gates.apply_lock_revision(conn, RUN, plan1, [Fact(step_id="t.p", output="metric", value=FACT)], revision=2)
    other = plan1.model_copy(update={"revision": 2, "parent_revision": 1, "reason": "replan",
                                     "budgets": Budget(usd=10, tokens=0, wall_s=0)})
    with pytest.raises(gates.RevisionTaken):
        await open_plan(env, other, parent=plan1)
    assert env.one("SELECT count(*) FROM core.gates WHERE revision = 2") == 0


@pytest.mark.parametrize("kind", ["approve_l2", "approve_l3", "deviation"])
async def test_the_card_states_what_expire_will_do(env, kind):
    row = await open_sample(env, kind, "card", default="approve", timeout_s=60)
    assert row.default_action == "reject"
    assert env.one("SELECT default_action FROM core.gates WHERE id = %s", (row.gate_id,)) == "reject"
    opened = [d for k, _, d in env.events("gate.opened") if d["gate_id"] == row.gate_id]
    assert opened[0]["default_action"] == "reject"


async def test_the_real_reviser_refusing_an_edit_settles_invalid_state_not_internal_error(env):
    from ds_agents.engine import plan_reviser
    from ds_agents.plan.catalogue import Catalogue
    empty = Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=())
    gates.register_plan_reviser(plan_reviser.reviser(catalogue=empty, policy=None, blobs=MemoryBlobs()))
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, gated_plan())
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert result["code"] == "invalid_state" and result["message"].startswith("run ") and "has no art://" in result["message"]
    assert env.gate(gid)[0] == "open" and len(revisions(env)) == 1


async def test_the_real_reviser_refusing_a_changed_catalogue_pin_settles_invalid_state_not_internal_error(env, monkeypatch):
    from types import SimpleNamespace

    from ds_agents.engine import plan_reviser
    from ds_agents.plan.catalogue import Catalogue
    monkeypatch.setattr(gates, "_REVISER", None)
    pinned = "a" * 64
    other = SimpleNamespace(digest="b" * 64, spec=SimpleNamespace(version="1.0.0"))       # the same cookbook at ANOTHER digest
    catalogue = Catalogue(cookbooks={"c.one": other}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=())
    gates.register_plan_reviser(plan_reviser.reviser(catalogue=catalogue, policy=None, blobs=MemoryBlobs()))
    base = gated_plan()
    pins = {**base.pins.model_dump(), "cookbooks": (("c.one", "1.0.0", pinned),)}
    plan = PlanRevision.model_validate({**base.model_dump(), "pins": pins})
    env.sql("UPDATE core.runs SET status = 'planning'")
    await open_plan(env, plan)
    gid, sha = plan_gate_of(env, 1)
    result = await env.decide(gid, "edit", sha, changes={"params": {"c.one": {"alpha": 0.01}}})
    assert result["code"] == "invalid_state" and result["code"] != "internal_error"
    assert "c.one 1.0.0 (aaaaaaaaaaaa) is not in the catalogue as the plan pinned it" in result["message"]
    assert env.gate(gid)[0] == "open" and len(revisions(env)) == 1
