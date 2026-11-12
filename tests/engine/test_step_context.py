"""The seam (docs/contracts/M3b.md §4, §11.1): `gate`, `questions`, `external_write` and `call_seconds` on `FakeStepContext` and
on the reconciler's `_Context`. The reconciler's cases drive a `_Context` by hand over a claimed run, with a `_Driver` that is not
running, so each of §4's five steps and each state of the outbox row is observed on its own. Whole runs are in
test_substrate_dag.py."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime

import pytest

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.engine.actions import StartStep
from ds_agents.engine.gates import GateDiverged, GatePayload, L2Body, L4Body
from ds_agents.engine.program import ExternalWrite, GateRequest, QuestionBatch, QuestionItem, RunSnapshot
from ds_agents.engine.questions import batch_id
from ds_agents.engine.state import gate_id, question_id
from ds_agents.engine.substrate import CallSpec, Fenced, StepCancelled, SubstrateError
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.engine.substrate_reconciler import (
    ExternalWriteRefused,
    OutboxUnknown,
    Worker,
    WorkerStopping,
    _Context,
    _Driver,
)
from ds_agents.events.models import EVENT_MODELS
from ds_agents.plan.canonical import call_key, step_key
from ds_agents.plan.ir import GateDecision
from tests.engine.fake_step import FakeStepContext
from tests.engine.substrate_child import FixtureProgram, fixture_plan, gate_step, task
from tests.engine.support import Thunk, run_id

SID = "work.main"
REPLY = {"reply_to": {"chat_id": 7, "message_id": 8}}


class Live:
    """A claimed run with attempt 1 of one step started, its driver (not running) and the attempt's `_Context`."""

    def __init__(self, env, run, plan, step, worker, driver, action, ctx):
        self.env, self.run, self.plan, self.step, self.worker, self.driver, self.action, self.ctx = (
            env,
            run,
            plan,
            step,
            worker,
            driver,
            action,
            ctx,
        )

    def gate_id(self, slot: str = "1:approve_l2") -> str:
        return gate_id(self.run, f"{self.step.id}:1:{slot}")

    def request(self, *, timeout_s: int | None = 3600, prompt: str = "In step", kind: str = "approve_l2") -> GateRequest:
        body = L2Body(target="t", purpose="p", usd=0.0) if kind == "approve_l2" else L4Body(objects=("t",))
        payload = GatePayload(kind=kind, title="t", prompt=prompt, run_id=self.run, revision=1, step_id=self.step.id, body=body)
        return GateRequest(self.gate_id(f"1:{kind}"), kind, payload, "reject", timeout_s)

    def batch(self, *defaults: str | None, timeout_s: int = 3600) -> QuestionBatch:
        slot = f"{self.step.id}:1:1:ask_owner"
        items = tuple(
            QuestionItem(question_id(self.run, f"{slot}:{i}"), f"q{i}: why?", default_option=d) for i, d in enumerate(defaults)
        )
        return QuestionBatch(batch_id(self.run, slot), items, timeout_s)

    async def status(self) -> str:
        return (await self.env.sql("SELECT status FROM core.step_attempts WHERE run_id = %s", (self.run,)))[0][0]

    async def gate_row(self, gid: str) -> tuple:
        return (await self.env.sql("SELECT status, decided_by FROM core.gates WHERE id = %s", (gid,)))[0]

    async def cards(self) -> list[str]:
        return [
            k
            for (k,) in await self.env.sql(
                "SELECT dedupe_key FROM core.outbox WHERE run_id = %s AND kind = 'tg.send' ORDER BY id", (self.run,)
            )
        ]

    async def until_status(self, status: str) -> None:
        await self.env.until(
            "SELECT status FROM core.step_attempts WHERE run_id = %s",
            (self.run,),
            lambda r: r[0][0] == status,
            what=f"the attempt to be {status}",
        )

    def write(self, gid: str, *, seq: int = 2, level: str = "L3", payload=None, attempt: int = 1) -> ExternalWrite:
        key = call_key(run_id=self.run, step_key=self.action.step_key, attempt=attempt, call_seq=seq)
        return ExternalWrite(key, "publish", level, gid, {"to": "x"} if payload is None else payload)

    async def approved_gate(self, *, kind: str = "approve_l3", actor: str = "telegram:1") -> str:
        """An approved gate of `kind`, as the before-gate of an L3 write is by then."""
        from ds_agents.db.pool import connect
        from ds_agents.engine import gates
        from ds_agents.engine.gates import L3Body

        gid = gate_id(self.run, f"{self.step.id}:{self.action.step_key}:before:{kind}")
        body = (
            L3Body(writes=())
            if kind == "approve_l3"
            else L4Body(objects=("t",))
            if kind == "confirm_l4"
            else L2Body(target="t", purpose="p", usd=0.0)
        )
        payload = GatePayload(kind=kind, title="t", prompt="p", run_id=self.run, revision=1, step_id=self.step.id, body=body)
        async with await connect(self.env.dsn) as conn, conn.transaction():
            await gates.open_gate(
                conn,
                run_id=self.run,
                gate_id=gid,
                gate_kind=kind,
                step_id=self.step.id,
                revision=1,
                owner_attempt=None,
                payload=payload,
                default_action="reject",
                timeout_s=3600,
            )
        assert (await self.env.decide(gid, actor=actor)).ok
        return gid

    async def next_attempt(self, n: int = 2, *, key: str | None = None) -> _Context:
        """Attempt `n` with a context of its own, its predecessor ended, as a retry runs in production."""
        key = key if key is not None else self.action.step_key
        await self.env.sql(
            "UPDATE core.step_attempts SET status = 'failed', finished_at = now() WHERE run_id = %s AND status = 'running'",
            (self.run,),
        )
        ref = await self.env.sub.start_step(self.run, 1, self.step.id, n, self.step.resource, key)
        return _Context(self.driver, self.ctx.run, self.plan, self.action.model_copy(update={"attempt": n, "step_key": key}), ref)

    def redrive(self, ctx: _Context) -> _Context:
        """The same attempt under a new task: a new context, so nothing but the rows carries over."""
        return _Context(self.driver, ctx.run, self.plan, ctx.action, ctx.substrate_ref)


async def live(env, step=None, *, n: int = 1, request: dict | None = None, effect=None, drive_poll_s: float = 0.05) -> Live:
    step = step if step is not None else task(SID, calls=())
    run, plan = await env.plan_run(n, lambda r: fixture_plan(r, (step,)), request=request, notify=False)
    await env.sub.claim(run)
    worker = Worker(env.sub, FixtureProgram(lambda r: plan), ledger=PgLedger(), drive_poll_s=drive_poll_s, effect=effect)
    driver = _Driver(worker, run, env.sub._epochs[run])
    worker._drivers[run] = driver  # so a kick reaches this driver
    key = step_key(plan=plan, step_id=step.id, inputs={}, image=None)
    action = StartStep(step_id=step.id, revision=1, attempt=1, resource=step.resource, step_key=key, inputs=(), image=None)
    status = "waiting_gate" if step.kind == "gate" else "running"
    ref = await env.sub.start_step(run, 1, step.id, 1, step.resource, key, status=status)
    ctx = _Context(driver, await driver.load(), plan, action, ref)
    if step.kind != "gate":
        await ctx.take_slot(fresh=True)
    return Live(env, run, plan, step, worker, driver, action, ctx)


async def cancel_task(task_: asyncio.Task) -> None:
    task_.cancel()
    with suppress(asyncio.CancelledError, Exception):
        await task_


# --- FakeStepContext: the same behaviour, in memory --------------------------------------------------------------------------


def fake_ctx(**kw) -> FakeStepContext:
    run = run_id(1)
    plan = fixture_plan(run, (task(SID, calls=()),))
    snap = RunSnapshot(
        run_id=run,
        project_id="demo",
        tier="T2",
        title="t",
        status="running",
        drain_requested=False,
        draining_mode=None,
        data_policy="cloud_ok",
        engines_profile="test",
        engines_snapshot=None,
        request={},
        last_seq=0,
        driver_epoch=1,
        now=datetime.now(UTC),
        revision=plan,
        attempts=(),
        attached=frozenset(),
    )
    return FakeStepContext(FakeSubstrate(), snap, plan, plan.steps[0], **kw)


def fake_request(ctx: FakeStepContext, timeout_s: int | None = 3600) -> GateRequest:
    payload = GatePayload(
        kind="approve_l2",
        title="t",
        prompt="p",
        run_id=ctx.run.run_id,
        revision=1,
        step_id=SID,
        body=L2Body(target="t", purpose="p", usd=0.0),
    )
    return GateRequest(gate_id(ctx.run.run_id, f"{SID}:1:1:approve_l2"), "approve_l2", payload, "reject", timeout_s)


async def test_fake_steps_1_to_5_park_release_wait_retake_and_return():
    ctx = fake_ctx()
    request = fake_request(ctx)
    waiting = asyncio.create_task(ctx.gate(request))
    await asyncio.sleep(0.01)
    assert ctx.status == "waiting_gate" and ctx.slot_log == ("release",)
    ctx.decide_gate(
        GateDecision(
            gate_id=request.gate_id, action="approve", decided_by="owner:1", payload_sha256=ctx.gate_sha(request.gate_id)
        )
    )
    assert (await waiting).action == "approve"
    assert ctx.status == "running" and ctx.slot_log == ("release", "take")
    kinds = [k for k, _ in ctx.events]
    assert await ctx.redrive().gate(request) == await ctx.gate(request)  # a decided row returns at once
    assert [k for k, _ in ctx.events] == kinds == ["gate.opened", "gate.decided"]
    assert ctx.slot_log == ("release", "take")


async def test_fake_a_cancel_during_the_wait_raises_step_cancelled():
    ctx = fake_ctx()
    waiting = asyncio.create_task(ctx.gate(fake_request(ctx)))
    await asyncio.sleep(0.01)
    await ctx.cancel()
    with pytest.raises(StepCancelled):
        await waiting
    assert [k for k, _ in ctx.events] == ["gate.opened", "gate.cancelled"]


async def test_fake_external_write_dedupes_on_the_call_key_and_needs_a_decided_approval():
    ctx = fake_ctx()
    request = fake_request(ctx, timeout_s=None)
    write = ExternalWrite("a" * 64, "publish", "L3", request.gate_id, {})
    with pytest.raises(ValueError, match="outbox_l3_needs_gate"):
        await ctx.external_write(write)
    waiting = asyncio.create_task(ctx.gate(request))
    await asyncio.sleep(0.01)
    ctx.decide_gate(
        GateDecision(
            gate_id=request.gate_id, action="approve", decided_by="owner:1", payload_sha256=ctx.gate_sha(request.gate_id)
        )
    )
    await waiting
    assert await ctx.external_write(write) == await ctx.external_write(write)
    assert len(ctx.effects) == 1


# --- gate: steps 1 and 2 --------------------------------------------------------------------------------------------------------


async def test_step_1_opens_the_row_and_parks_the_attempt_in_one_transaction_and_step_2_releases_the_slot(rh):
    a = await live(rh, request=REPLY)
    assert rh.sub.slots_held() == 1
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    assert await a.gate_row(a.gate_id()) == ("open", None)
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    assert a.driver.holders["batch"] == 0
    (opened,) = await rh.kinds(a.run, "gate.opened")
    EVENT_MODELS["gate.opened"].model_validate(opened)
    assert opened["owner_attempt"] == 1
    assert len(await a.cards()) == 1
    await cancel_task(waiting)


async def test_step_1_a_cancelled_attempt_raises_and_opens_nothing(rh):
    a = await live(rh)
    await rh.sub.cancel_step(a.ctx.substrate_ref, "owner")
    with pytest.raises(StepCancelled):
        await a.ctx.gate(a.request())
    assert await rh.sql("SELECT count(*) FROM core.gates") == [(0,)]


async def test_step_1_a_deposed_attempt_is_fenced_at_gate_and_opens_nothing(rh):
    a = await live(rh)
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (a.run,))
    with pytest.raises(Fenced):
        await a.ctx.gate(a.request())
    assert await rh.sql("SELECT count(*) FROM core.gates") == [(0,)]
    assert [f["at"] for f in await rh.kinds(a.run, "run.fenced")] == ["gate"]
    assert await a.status() == "running"


async def test_step_1_a_different_payload_on_the_same_slot_raises_gate_diverged(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    with pytest.raises(GateDiverged):
        await a.ctx.gate(a.request(prompt="another"))
    await cancel_task(waiting)


# --- gate: step 3 ---------------------------------------------------------------------------------------------------------------


async def test_step_3_a_decision_wakes_the_wait_and_step_4_retakes_the_slot_then_goes_running(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    assert (await rh.decide(a.gate_id())).code == "applied"
    decision = await asyncio.wait_for(waiting, 10)
    assert (decision.action, decision.decided_by) == ("approve", "owner:1")
    assert await a.status() == "running"
    assert rh.sub.slots_held() == 1 and a.driver.holders["batch"] == 1
    assert await rh.kinds(a.run, "step.queued") == [] and await rh.kinds(a.run, "step.slot_acquired") == []


async def test_step_3_a_decision_is_seen_at_once_under_a_kick_not_at_the_poll(rh):
    a = await live(rh, drive_poll_s=60)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await asyncio.sleep(0.2)  # the wait is under way, with a poll of a minute
    await rh.decide(a.gate_id())
    a.worker.kick(a.run, None)  # what NOTIFY run_events does; the listener is not running here
    assert (await asyncio.wait_for(waiting, 10)).action == "approve"


async def test_step_3_at_the_deadline_the_default_applies_in_a_fenced_transaction(rh):
    a = await live(rh, request=REPLY)
    decision = await asyncio.wait_for(a.ctx.gate(a.request(timeout_s=1)), 15)
    assert (decision.action, decision.decided_by) == ("reject", "timeout")
    assert await a.gate_row(a.gate_id()) == ("expired", "timeout")
    assert len(await rh.kinds(a.run, "gate.expired")) == 1 and len(await rh.kinds(a.run, "gate.decided")) == 1
    assert await a.status() == "running"
    assert rh.sub.slots_held() == 1


async def test_step_3_no_deadline_never_expires(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request(timeout_s=None)))
    await a.until_status("waiting_gate")
    await asyncio.sleep(0.3)
    assert not waiting.done()
    await rh.decide(a.gate_id(), "reject")
    assert (await asyncio.wait_for(waiting, 10)).action == "reject"


async def test_step_3_a_cancel_during_the_wait_raises_and_cancels_the_gate_in_the_cancel_transaction(rh):
    a = await live(rh, request=REPLY)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.sub.cancel_step(a.ctx.substrate_ref, "owner")
    with pytest.raises(StepCancelled):
        await asyncio.wait_for(waiting, 10)
    assert await a.gate_row(a.gate_id()) == ("cancelled", None)
    (cancelled,) = await rh.kinds(a.run, "gate.cancelled")
    EVENT_MODELS["gate.cancelled"].model_validate(cancelled)
    assert rh.sub.slots_held() == 0


async def test_step_3_a_stop_ends_the_wait_and_leaves_the_row_for_a_redrive(rh):
    a = await live(rh, drive_poll_s=60)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await a.worker.stop(0.1)
    with pytest.raises(WorkerStopping):
        await asyncio.wait_for(waiting, 10)
    assert await a.status() == "waiting_gate" and await a.gate_row(a.gate_id()) == ("open", None)


async def test_step_3_a_deposed_wait_is_fenced_at_its_next_round(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (a.run,))
    with pytest.raises(Fenced):
        await asyncio.wait_for(waiting, 10)
    assert await a.gate_row(a.gate_id()) == ("open", None)


async def test_step_3_a_gate_cancelled_under_a_live_attempt_is_an_explicit_error(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.sql("UPDATE core.gates SET status = 'cancelled' WHERE id = %s", (a.gate_id(),))
    with pytest.raises(SubstrateError, match="cancelled"):
        await asyncio.wait_for(waiting, 10)


# --- gate: step 4 ---------------------------------------------------------------------------------------------------------------


async def fill_batch(env, first: int = 20):
    b = await env.instance("holder")
    runs = []
    for k in range(3):
        run = await env.run(first + k, "running", notify=False)
        await b.claim(run)
        assert await b.try_slot(run, "batch") is not None
        runs.append(run)
    return b, runs


async def test_step_4_the_return_queues_behind_a_full_class_then_continues(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    b, runs = await fill_batch(rh)
    await rh.decide(a.gate_id())
    await rh.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.queued'",
        (a.run,),
        lambda r: r[0][0] == 1,
        what="the returning attempt to queue",
    )
    assert await a.status() == "waiting_gate"  # it has no slot, so it is not running
    assert (await rh.kinds(a.run, "step.queued"))[0]["reason"] == "global_slot"
    assert not waiting.done()
    await b.release_slot(runs[0], "batch", 0)
    assert (await asyncio.wait_for(waiting, 15)).action == "approve"
    assert await a.status() == "running"
    assert len(await rh.kinds(a.run, "step.slot_acquired")) == 1


async def test_step_4_a_cancel_while_queued_ends_the_task_with_no_slot_kept(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    b, _ = await fill_batch(rh)
    await rh.decide(a.gate_id())
    await rh.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.queued'",
        (a.run,),
        lambda r: r[0][0] == 1,
        what="the returning attempt to queue",
    )
    await rh.sub.cancel_step(a.ctx.substrate_ref, "owner")
    with pytest.raises(StepCancelled):
        await asyncio.wait_for(waiting, 15)
    assert rh.sub.slots_held() == 0 and a.driver.holders["batch"] == 0
    assert b.slots_held() == 3


async def test_step_4_a_cancel_just_before_a_slot_frees_appends_no_slot_event_and_keeps_no_slot(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    b, runs = await fill_batch(rh)
    await rh.decide(a.gate_id())
    await rh.until(
        "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'step.queued'",
        (a.run,),
        lambda r: r[0][0] == 1,
        what="the returning attempt to queue",
    )
    await rh.sub.cancel_step(a.ctx.substrate_ref, "owner")
    await b.release_slot(runs[0], "batch", 0)  # before its next round, which then gets the slot
    with pytest.raises(StepCancelled):
        await asyncio.wait_for(waiting, 15)
    kinds = await rh.event_kinds(a.run)
    assert "step.slot_acquired" not in kinds[kinds.index("step.cancelled") :], kinds
    assert rh.sub.slots_held() == 0 and a.driver.holders["batch"] == 0


async def test_step_4_after_the_slot_a_fence_at_the_return_gives_the_slot_back(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    original = a.driver._slot

    async def taken_then_deposed(*args, **kw):
        slot = await original(*args, **kw)
        await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (a.run,))
        return slot

    a.driver._slot = taken_then_deposed
    await rh.decide(a.gate_id())
    with pytest.raises(Fenced):
        await asyncio.wait_for(waiting, 10)
    await a.ctx.free_slot()  # what _attempt's `finally` does
    assert rh.sub.slots_held() == 0 and a.driver.holders["batch"] == 0
    assert await a.status() == "waiting_gate"


# --- gate: step 5 and the re-drive ----------------------------------------------------------------------------------------------


async def test_step_5_a_decided_row_returns_at_once_with_no_second_event_card_or_wait(rh):
    a = await live(rh, request=REPLY)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.decide(a.gate_id())
    first = await asyncio.wait_for(waiting, 10)
    before, cards = await rh.events(a.run), await a.cards()
    assert await asyncio.wait_for(a.ctx.gate(a.request()), 5) == first
    assert await rh.events(a.run) == before and await a.cards() == cards
    assert rh.sub.slots_held() == 1 and await a.status() == "running"


async def test_a_redrive_of_a_waiting_row_opens_nothing_and_needs_no_slot_until_step_4(rh):
    a = await live(rh, request=REPLY)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    await cancel_task(waiting)  # the crash: the task is gone, the row stays
    before, cards = await rh.events(a.run), await a.cards()
    again = _Context(a.driver, await a.driver.load(), a.plan, a.action.model_copy(update={"resume": True}), a.ctx.substrate_ref)
    await again.take_slot(fresh=False)  # a re-drive of a waiting row takes nothing
    assert rh.sub.slots_held() == 0
    second = asyncio.create_task(again.gate(a.request()))
    await asyncio.sleep(0.2)
    assert not second.done()
    assert await rh.events(a.run) == before and await a.cards() == cards
    assert rh.sub.slots_held() == 0
    await rh.decide(a.gate_id())
    assert (await asyncio.wait_for(second, 10)).action == "approve"
    assert rh.sub.slots_held() == 1 and await a.status() == "running"


async def test_a_redrive_after_the_decision_and_before_the_return_goes_through_step_4(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    await cancel_task(waiting)
    await rh.decide(a.gate_id())
    before = await rh.events(a.run)
    again = _Context(a.driver, await a.driver.load(), a.plan, a.action.model_copy(update={"resume": True}), a.ctx.substrate_ref)
    await again.take_slot(fresh=False)
    assert (await asyncio.wait_for(again.gate(a.request()), 10)).action == "approve"
    assert await a.status() == "running" and rh.sub.slots_held() == 1
    assert await rh.events(a.run) == before


async def test_replaying_an_earlier_decided_gate_stays_parked_while_a_later_one_is_open(rh):
    a = await live(rh)
    first_request = a.request(kind="approve_l2")
    done = asyncio.create_task(a.ctx.gate(first_request))
    await a.until_status("waiting_gate")
    await rh.decide(first_request.gate_id)
    await asyncio.wait_for(done, 10)
    second_id = gate_id(a.run, f"{SID}:1:2:approve_l2")
    payload = GatePayload(
        kind="approve_l2",
        title="t",
        prompt="second",
        run_id=a.run,
        revision=1,
        step_id=SID,
        body=L2Body(target="t", purpose="p", usd=0.0),
    )
    second_request = GateRequest(second_id, "approve_l2", payload, "reject", 3600)
    later = asyncio.create_task(a.ctx.gate(second_request))
    await a.until_status("waiting_gate")
    await cancel_task(later)  # the crash, at the second gate
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    again = _Context(a.driver, await a.driver.load(), a.plan, a.action.model_copy(update={"resume": True}), a.ctx.substrate_ref)
    await again.take_slot(fresh=False)
    assert (await asyncio.wait_for(again.gate(first_request), 5)).action == "approve"
    assert rh.sub.slots_held() == 0 and await a.status() == "waiting_gate"  # no slot taken for a gate already behind it
    second = asyncio.create_task(again.gate(second_request))
    await asyncio.sleep(0.1)
    assert not second.done()
    await rh.decide(second_id)
    assert (await asyncio.wait_for(second, 10)).action == "approve"
    assert rh.sub.slots_held() == 1 and await a.status() == "running"


async def test_a_gate_kind_attempt_holds_no_slot_and_stays_waiting_gate_through_the_decision(rh):
    a = await live(rh, gate_step("work.ask"))
    assert rh.sub.slots_held() == 0
    gid = gate_id(a.run, "work.ask:1:ask")
    result = asyncio.create_task(_ask(a, gid))
    await rh.until("SELECT count(*) FROM core.gates WHERE id = %s", (gid,), lambda r: r[0][0] == 1, what="the ask")
    assert await a.status() == "waiting_gate" and rh.sub.slots_held() == 0
    await rh.decide(gid)
    assert (await asyncio.wait_for(result, 10)).action == "approve"
    assert await a.status() == "waiting_gate" and rh.sub.slots_held() == 0  # the finish ends it from waiting_gate


async def _ask(a: Live, gid: str):
    payload = GatePayload(
        kind="approve_l2",
        title="t",
        prompt="p",
        run_id=a.run,
        revision=1,
        step_id="work.ask",
        body=L2Body(target="t", purpose="p", usd=0.0),
    )
    return await a.ctx.gate(GateRequest(gid, "approve_l2", payload, "reject", 3600))


# --- questions ------------------------------------------------------------------------------------------------------------------


async def test_questions_open_one_card_park_wait_and_return_in_item_order(rh):
    a = await live(rh, request=REPLY)
    batch = a.batch(None, None)
    waiting = asyncio.create_task(a.ctx.questions(batch))
    await a.until_status("waiting_gate")
    await rh.until("SELECT 1", (), lambda _: rh.sub.slots_held() == 0, what="the slot's release")
    assert len(await rh.kinds(a.run, "question.asked")) == 2
    assert await a.cards() == [f"{a.run}:question:{(await first_seq(rh, a.run, 'question.asked'))}"]
    ids = [i.question_id for i in batch.items]
    assert (await rh.answer(batch.batch_id, values={"q1": "beta"})).code == "applied"
    assert not waiting.done()
    assert (await rh.answer(batch.batch_id, values={"q0": "alpha"})).code == "applied"
    answers = await asyncio.wait_for(waiting, 10)
    assert [(x.question_id, x.status, x.value) for x in answers] == [(ids[0], "answered", "alpha"), (ids[1], "answered", "beta")]
    assert await a.status() == "running" and rh.sub.slots_held() == 1


async def first_seq(env, run: str, kind: str) -> int:
    return (await env.sql("SELECT min(seq) FROM core.events WHERE run_id = %s AND kind = %s", (run, kind)))[0][0]


async def test_questions_with_a_default_expire_with_it_under_a_fenced_round(rh):
    a = await live(rh)
    answers = await asyncio.wait_for(a.ctx.questions(a.batch("dflt", timeout_s=1)), 15)
    assert [(x.status, x.option) for x in answers] == [("defaulted", "dflt")]
    assert len(await rh.kinds(a.run, "question.defaulted")) == 1
    assert await a.status() == "running"


async def test_a_question_with_no_default_stays_open_past_its_deadline(rh):
    a = await live(rh)
    batch = a.batch(None, timeout_s=1)
    waiting = asyncio.create_task(a.ctx.questions(batch))
    await asyncio.sleep(1.6)
    assert not waiting.done()
    await rh.answer(batch.batch_id, values={"q0": "late"})
    assert (await asyncio.wait_for(waiting, 10))[0].value == "late"


async def test_settled_questions_return_at_once_with_no_second_event(rh):
    a = await live(rh, request=REPLY)
    batch = a.batch(None)
    waiting = asyncio.create_task(a.ctx.questions(batch))
    await a.until_status("waiting_gate")
    await rh.answer(batch.batch_id, values={"q0": "x"})
    first = await asyncio.wait_for(waiting, 10)
    before, cards = await rh.events(a.run), await a.cards()
    assert await asyncio.wait_for(a.ctx.questions(batch), 5) == first
    assert await rh.events(a.run) == before and await a.cards() == cards


async def test_a_cancel_during_questions_raises_and_cancels_them(rh):
    a = await live(rh)
    waiting = asyncio.create_task(a.ctx.questions(a.batch(None, None)))
    await a.until_status("waiting_gate")
    await rh.sub.cancel_step(a.ctx.substrate_ref, "system")
    with pytest.raises(StepCancelled):
        await asyncio.wait_for(waiting, 10)
    assert len(await rh.kinds(a.run, "question.cancelled")) == 2


async def test_an_empty_batch_is_a_value_error(rh):
    a = await live(rh)
    with pytest.raises(ValueError, match="one item"):
        await a.ctx.questions(QuestionBatch("b_x", (), 60))


# --- call_seconds ---------------------------------------------------------------------------------------------------------------


async def test_call_seconds_sums_the_finished_earlier_calls_of_this_attempt_on_the_database_clock(rh):
    a = await live(rh)
    for seq in (1, 2, 3):
        spec = CallSpec(
            run_id=a.run,
            revision=1,
            step_id=SID,
            attempt=1,
            call_seq=seq,
            step_key=a.action.step_key,
            kind="tool",
            name="x",
            side_effect="L0",
            request={"seq": seq},
        )
        await a.ctx.durable_call(spec, Thunk({"seq": seq}))
    await rh.sql(
        "UPDATE core.journal SET started_at = finished_at - (call_seq * interval '10 seconds') WHERE run_id = %s", (a.run,)
    )
    assert await a.ctx.call_seconds(1) == 0
    assert await a.ctx.call_seconds(2) == pytest.approx(10)
    assert await a.ctx.call_seconds(4) == pytest.approx(60)
    await rh.sql("UPDATE core.journal SET status = 'issued', finished_at = NULL, response_sha256 = NULL WHERE call_seq = 2")
    assert await a.ctx.call_seconds(4) == pytest.approx(40)  # an unfinished row counts nothing


class Quota(Exception):
    """A provider's 429: retryable, and the same call is issued again."""


def reissued_call(a: Live) -> CallSpec:
    return CallSpec(
        run_id=a.run,
        revision=1,
        step_id=SID,
        attempt=1,
        call_seq=1,
        step_key=a.action.step_key,
        kind="tool",
        name="x",
        side_effect="L0",
        request={"seq": 1},
        retryable=(Quota,),
    )


async def test_call_seconds_a_crash_gap_before_the_reissue_is_not_call_time(rh):
    a = await live(rh)
    lost = Thunk({"v": 1}, hold=True)
    running = asyncio.create_task(a.ctx.durable_call(reissued_call(a), lost))
    await asyncio.wait_for(lost.started.wait(), 10)
    await cancel_task(running)  # the crash: the row stays issued
    await rh.sql("UPDATE core.journal SET started_at = started_at - interval '2 hours' WHERE run_id = %s", (a.run,))  # the outage
    await a.ctx.durable_call(reissued_call(a), Thunk({"v": 1}))
    assert await a.ctx.call_seconds(2) < 60  # M3b-D13


async def test_call_seconds_a_quota_wait_between_issues_is_not_call_time(rh):
    a = await live(rh)
    with pytest.raises(Quota):
        await a.ctx.durable_call(reissued_call(a), Thunk(error=Quota("429")))
    await rh.sql(  # the failure was two hours ago
        "UPDATE core.journal SET started_at = started_at - interval '2 hours', finished_at = finished_at - interval '2 hours' "
        "WHERE run_id = %s",
        (a.run,),
    )
    await a.ctx.durable_call(reissued_call(a), Thunk({"v": 1}))
    assert await a.ctx.call_seconds(2) < 60  # M3b-D13, D14


# --- external_write (§11.1) -----------------------------------------------------------------------------------------------------


class Effect:
    def __init__(self, result=None, *, error: Exception | None = None, hold: bool = False) -> None:
        self.result, self.error, self.calls = result if result is not None else {"written": True}, error, []
        self.release, self.started = asyncio.Event(), asyncio.Event()
        if not hold:
            self.release.set()

    async def __call__(self, write: ExternalWrite):
        self.calls.append(write)
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.result


async def outbox_row(env, key: str) -> tuple | None:
    rows = await env.sql(
        "SELECT status, side_effect, consumer, gate_id, attempts, lease_until IS NOT NULL, result FROM core.outbox "
        "WHERE dedupe_key = %s",
        (key,),
    )
    return rows[0] if rows else None


async def test_the_claim_and_the_dedupe_key_commit_together_before_the_effect_runs(rh):
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    write = a.write(gid)
    running = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.wait_for(effect.started.wait(), 10)
    assert await outbox_row(rh, write.call_key) == ("in_flight", "L3", "orchestrator", gid, 1, True, None)
    effect.release.set()
    assert await asyncio.wait_for(running, 10) == {"written": True}
    assert await outbox_row(rh, write.call_key) == ("done", "L3", "orchestrator", gid, 1, False, {"written": True})


async def test_a_redrive_returns_the_recorded_result_and_never_runs_the_effect_twice(rh):
    effect = Effect({"id": 1, "where": "there"})
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    first = await a.ctx.external_write(write)
    assert await a.ctx.external_write(write) == first == {"id": 1, "where": "there"}
    assert len(effect.calls) == 1
    assert await rh.sql("SELECT count(*) FROM core.outbox WHERE dedupe_key = %s", (write.call_key,)) == [(1,)]


async def test_an_interrupted_in_flight_waits_for_its_lease_then_is_unknown_and_never_retried(rh, monkeypatch):
    monkeypatch.setattr("ds_agents.engine.substrate_reconciler.OUTBOX_LEASE_S", 1.0)
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    interrupted = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.wait_for(effect.started.wait(), 10)
    await cancel_task(interrupted)  # the crash between the claim and the mark
    assert (await outbox_row(rh, write.call_key))[0] == "in_flight"
    redrive = Effect()
    a.worker.effect = redrive
    with pytest.raises(OutboxUnknown):
        await asyncio.wait_for(a.ctx.external_write(write), 15)
    assert (await outbox_row(rh, write.call_key))[0] == "unknown"
    assert redrive.calls == [] and len(effect.calls) == 1
    (degraded,) = [d for d in await rh.kinds(a.run, "service.degraded") if d["service"] == "outbox"]
    assert write.call_key[:12] in degraded["reason"]
    with pytest.raises(OutboxUnknown):  # and stays so, with no second event
        await a.ctx.external_write(write)
    assert len([d for d in await rh.kinds(a.run, "service.degraded") if d["service"] == "outbox"]) == 1 and redrive.calls == []


async def test_a_later_attempt_gets_the_first_result_and_its_own_row_and_never_runs_the_effect_twice(rh):
    effect = Effect({"id": 1})
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    first, later = a.write(gid), a.write(gid, attempt=2)
    assert await a.ctx.external_write(first) == {"id": 1}
    retry = await a.next_attempt()
    assert await retry.external_write(later) == {"id": 1}
    assert await retry.external_write(later) == {"id": 1}  # and its re-drive
    assert len(effect.calls) == 1
    assert await outbox_row(rh, first.call_key) == ("done", "L3", "orchestrator", gid, 1, False, {"id": 1})
    assert await outbox_row(rh, later.call_key) == ("done", "L3", "orchestrator", gid, 0, False, {"id": 1})  # never claimed
    assert await retry.external_write(a.write(gid, attempt=2, seq=3, payload={"to": "y"})) == {"id": 1}  # other args: a new write
    assert len(effect.calls) == 2


def tool_write(a: Live, gid: str, call_id: str, *, attempt: int = 1, seq: int = 2) -> ExternalWrite:
    """The payload `runtime.py` sends: the model's own id for the call travels in it."""
    return a.write(gid, attempt=attempt, seq=seq, payload={"tool": "publish", "args": {"to": "x"}, "call_id": call_id})


class Counted(Effect):
    """An effect whose result says which real run of the effect it was."""

    async def __call__(self, write: ExternalWrite):
        await super().__call__(write)
        return {"run": len(self.calls)}


async def test_a_retry_whose_model_names_the_call_differently_is_the_same_write(rh):
    effect = Counted()
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    assert await a.ctx.external_write(tool_write(a, gid, "c1")) == {"run": 1}
    retry = await a.next_attempt()
    assert await retry.external_write(tool_write(a, gid, "c2", attempt=2)) == {"run": 1}
    assert len(effect.calls) == 1


@pytest.mark.parametrize("ids", [("c1", "c1"), ("c1", "c2")])
async def test_two_identical_writes_in_one_attempt_are_two_writes_whichever_ids_the_model_chose(rh, ids):
    effect = Counted()
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    one, two = tool_write(a, gid, ids[0], seq=2), tool_write(a, gid, ids[1], seq=3)
    assert await a.ctx.external_write(one) == {"run": 1}
    assert await a.ctx.external_write(two) == {"run": 2}
    assert len(effect.calls) == 2
    again = a.redrive(a.ctx)  # the re-drive replays both, in order, from their own rows
    assert await again.external_write(one) == {"run": 1}
    assert await again.external_write(two) == {"run": 2}
    assert len(effect.calls) == 2


async def test_a_retry_of_two_identical_writes_takes_each_ones_result_and_a_third_is_new(rh):
    effect = Counted()
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    assert await a.ctx.external_write(tool_write(a, gid, "c1", seq=2)) == {"run": 1}
    assert await a.ctx.external_write(tool_write(a, gid, "c2", seq=3)) == {"run": 2}
    retry = await a.next_attempt()
    assert await retry.external_write(tool_write(a, gid, "c7", attempt=2, seq=5)) == {"run": 1}
    assert await retry.external_write(tool_write(a, gid, "c8", attempt=2, seq=6)) == {"run": 2}
    assert len(effect.calls) == 2  # not 4 and not 1
    assert await retry.external_write(tool_write(a, gid, "c9", attempt=2, seq=7)) == {"run": 3}


async def test_a_new_step_key_with_the_same_args_is_a_new_write(rh):
    effect = Counted()
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    assert await a.ctx.external_write(tool_write(a, gid, "c1")) == {"run": 1}
    other = "f" * 64
    replanned = await a.next_attempt(key=other)
    key = call_key(run_id=a.run, step_key=other, attempt=2, call_seq=2)
    write = ExternalWrite(key, "publish", "L3", gid, {"tool": "publish", "args": {"to": "x"}, "call_id": "c1"})
    assert await replanned.external_write(write) == {"run": 2}
    assert len(effect.calls) == 2


async def test_a_later_attempt_of_an_interrupted_write_waits_out_the_lease_and_is_unknown_with_no_effect(rh, monkeypatch):
    monkeypatch.setattr("ds_agents.engine.substrate_reconciler.OUTBOX_LEASE_S", 1.0)
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    first, later = a.write(gid), a.write(gid, attempt=2)
    interrupted = asyncio.create_task(a.ctx.external_write(first))
    await asyncio.wait_for(effect.started.wait(), 10)
    await cancel_task(interrupted)
    redrive = Effect()
    a.worker.effect = redrive
    second = await a.next_attempt()
    with pytest.raises(OutboxUnknown):
        await asyncio.wait_for(second.external_write(later), 15)
    third = await a.next_attempt(3)
    with pytest.raises(OutboxUnknown):  # and stays so, with no second event
        await third.external_write(a.write(gid, attempt=3))
    assert (await outbox_row(rh, first.call_key))[0] == "unknown" and await outbox_row(rh, later.call_key) is None
    assert redrive.calls == [] and len(effect.calls) == 1
    assert len([d for d in await rh.kinds(a.run, "service.degraded") if d["service"] == "outbox"]) == 1


async def test_a_redrive_under_a_live_lease_waits(rh):
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    interrupted = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.wait_for(effect.started.wait(), 10)
    await cancel_task(interrupted)
    redrive = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.sleep(0.3)
    assert not redrive.done()
    await rh.sql(
        "UPDATE core.outbox SET status = 'done', result = '{\"late\": true}', done_at = now(), lease_until = NULL "
        "WHERE dedupe_key = %s",
        (write.call_key,),
    )
    assert await asyncio.wait_for(redrive, 10) == {"late": True}
    assert len(effect.calls) == 1


async def test_a_failing_effect_is_unknown_and_its_error_ends_the_attempt_not_a_retry(rh):
    effect = Effect(error=RuntimeError("the target refused"))
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    with pytest.raises(RuntimeError, match="refused"):
        await a.ctx.external_write(write)
    assert (await outbox_row(rh, write.call_key))[0] == "unknown"
    with pytest.raises(OutboxUnknown):
        await a.ctx.external_write(write)
    assert len(effect.calls) == 1


async def test_a_deposed_writer_is_fenced_at_the_claim_with_no_row_and_no_effect(rh):
    effect = Effect()
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (a.run,))
    with pytest.raises(Fenced):
        await a.ctx.external_write(write)
    assert await outbox_row(rh, write.call_key) is None and effect.calls == []
    assert [(f["at"], f["call_key"]) for f in await rh.kinds(a.run, "run.fenced")] == [("outbox", write.call_key)]


async def test_a_writer_deposed_during_the_effect_is_fenced_at_the_mark_and_the_row_stays_in_flight(rh):
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    running = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.wait_for(effect.started.wait(), 10)
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (a.run,))
    effect.release.set()
    with pytest.raises(Fenced):
        await asyncio.wait_for(running, 10)
    assert (await outbox_row(rh, write.call_key))[0] == "in_flight"  # the next driver makes it unknown, never retries


async def test_a_cancelled_attempt_writes_nothing_and_a_cancel_during_the_effect_keeps_its_record(rh):
    effect = Effect(hold=True)
    a = await live(rh, effect=effect)
    gid = await a.approved_gate()
    write = a.write(gid)
    running = asyncio.create_task(a.ctx.external_write(write))
    await asyncio.wait_for(effect.started.wait(), 10)
    await rh.sub.cancel_step(a.ctx.substrate_ref, "owner")
    effect.release.set()
    with pytest.raises(StepCancelled):
        await asyncio.wait_for(running, 10)
    assert (await outbox_row(rh, write.call_key))[0] == "done"  # it happened, and it stays recorded
    other = a.write(gid, seq=3)
    with pytest.raises(StepCancelled):
        await a.ctx.external_write(other)
    assert await outbox_row(rh, other.call_key) is None


async def test_a_write_needs_a_decided_approval_of_this_run_and_l4_the_owners_confirm_l4(rh):
    effect = Effect()
    a = await live(rh, effect=effect)
    with pytest.raises(ExternalWriteRefused):  # no such gate
        await a.ctx.external_write(a.write(gate_id(a.run, "nothing"), level="L3"))
    gid = await a.approved_gate()
    with pytest.raises(ExternalWriteRefused, match="confirm_l4"):  # an L3 approval does not confirm L4
        await a.ctx.external_write(a.write(gid, level="L4"))
    l4 = await a.approved_gate(kind="confirm_l4")
    with pytest.raises(ExternalWriteRefused, match="approve_l3"):  # and the other way round
        await a.ctx.external_write(a.write(l4, level="L3", seq=7))
    assert await a.ctx.external_write(a.write(l4, level="L4", seq=9)) == {"written": True}
    assert len(effect.calls) == 1
    open_gate = asyncio.create_task(a.ctx.gate(a.request()))
    await a.until_status("waiting_gate")
    with pytest.raises(ExternalWriteRefused):  # an open gate approves nothing
        await a.ctx.external_write(a.write(a.gate_id(), seq=8))
    await cancel_task(open_gate)


async def test_with_no_effect_for_the_kind_the_write_raises_before_any_row(rh):
    a = await live(rh)
    write = a.write(await a.approved_gate())
    with pytest.raises(ExternalWriteRefused, match="no effect"):
        await a.ctx.external_write(write)
    assert await outbox_row(rh, write.call_key) is None


async def test_a_stopping_worker_writes_nothing(rh):
    effect = Effect()
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate())
    rh.sub.stopping = True
    try:
        with pytest.raises(WorkerStopping):
            await a.ctx.external_write(write)
    finally:
        rh.sub.stopping = False
    assert await outbox_row(rh, write.call_key) is None and effect.calls == []


async def test_the_payload_and_the_result_are_scrubbed_and_the_result_is_canonical_on_both_paths(rh, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "sk-planted-secret-value-1234567890")
    effect = Effect({"b": 1, "a": "sk-planted-secret-value-1234567890"})
    a = await live(rh, effect=effect)
    write = a.write(await a.approved_gate(), payload={"token": "sk-planted-secret-value-1234567890"})
    first = await a.ctx.external_write(write)
    ((payload, result),) = await rh.sql("SELECT payload, result FROM core.outbox WHERE dedupe_key = %s", (write.call_key,))
    assert "planted" not in str(payload) and "planted" not in str(result)
    assert await a.ctx.external_write(write) == first == result
