"""M4-5a: the runtime seam of docs/contracts/M4b.md sections 4 and 9 (hooks chain, wall rule, `prepare`, `after`, lineage,
previews, `egress_rule_missing`, the L3/L4 effect check and the write's identity). Hermetic: `FakeStepContext` over
`FakeSubstrate`, a scripted `acomplete`, a fake clock, tool implementations that count their calls. No network, no Docker,
no database.
"""
from __future__ import annotations

import asyncio
import unicodedata
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, field_validator

from ds_agents.engine import effects, runtime
from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import call_key
from ds_agents.plan.ir import Budget, GateDecision, GateSpec, InputBinding, RunInput, ToolGrant
from ds_agents.tools import registry as tools
from tests.engine import test_runtime as m3b
from tests.engine.fake_step import FakeStepContext
from tests.engine.test_runtime import (
    KEY,
    PROJECT,
    RESULT,
    RUN,
    STEP_REF,
    AnyArgs,
    Fake,
    Passthrough,
    act,
    approved_l3,
    mk_step,
    plan_of,
    profile_attempt,
    results,
    submit,
    write,
)

SB = "sandbox.exec"


make = m3b.make                       # the M3b suite's rig-builder fixture, visible to this module's tests


# --- scaffolding -------------------------------------------------------------------------------------------------------------


def tool_step(**fields: Any):
    base: dict[str, Any] = dict(kind="tool", agent=None, tool=SB, tools=(), side_effect_max="L1", outputs=(), args={},
                                budget=Budget(usd=0, tokens=0, wall_s=120, tool_calls=1))
    return mk_step(**{**base, **fields})


def agent_step(**fields: Any):
    base: dict[str, Any] = dict(tools=(ToolGrant(name="artifact.write", level="L1"), ToolGrant(name=SB, level="L1")),
                                budget=Budget(usd=5.0, tokens=1_000_000, wall_s=120, tool_calls=10))
    return mk_step(**{**base, **fields})


class Recorder:
    """The impl's own `CallHooks`: logs each phase into the ledger fake's log, so the chain's order is visible."""

    def __init__(self, log: list) -> None:
        self.log = log

    async def on_issue(self, conn, spec, issue):
        self.log.append(("impl:on_issue", {"seq": spec.call_seq}))

    async def on_reissue(self, conn, spec, prior_issue, uncommitted):
        self.log.append(("impl:on_reissue", {}))

    async def on_commit(self, conn, spec, issue, result):
        self.log.append(("impl:on_commit", {"seq": spec.call_seq}))

    async def on_error(self, conn, spec, issue, exc):
        self.log.append(("impl:on_error", {}))


class Probe:
    """The registered `sandbox.exec`: counts its runs and keeps every `ToolCall` it was given."""

    def __init__(self, **impl_fields: Any) -> None:
        self.calls: list[tools.ToolCall] = []
        self.crash = False
        self.text, self.data, self.written = "ran", None, ()
        self.impl_fields = impl_fields

    async def run(self, call: tools.ToolCall) -> tools.ToolOutput:
        self.calls.append(call)
        if self.crash:
            raise asyncio.CancelledError
        return tools.ToolOutput(text=self.text, data=self.data, written=self.written)

    @property
    def runs(self) -> int:
        return len(self.calls)

    def impl(self) -> tools.ToolImpl:
        return tools.ToolImpl(SB, AnyArgs, self.run, **self.impl_fields)


@pytest.fixture
def install(monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)

    def go(**impl_fields: Any) -> Probe:
        probe = Probe(**impl_fields)
        table[SB] = probe.impl()
        return probe
    return go


class Spy(FakeStepContext):
    """Keeps every `durable_call`'s spec and hooks."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.seen: list[tuple[Any, Any]] = []

    async def durable_call(self, spec, thunk, *, hooks=None):
        self.seen.append((spec, hooks))
        return await super().durable_call(spec, thunk, hooks=hooks)


def spy(rig, **kw: Any) -> Spy:
    return Spy(rig.sub, rig.run, rig.plan, rig.step, attempt=1, step_key=KEY, blobs=rig.blobs, ledger=rig.ledger, **kw)


def key(seq: int, attempt: int = 1) -> str:
    return call_key(run_id=RUN, step_key=KEY, attempt=attempt, call_seq=seq)


def clock_of(box: list[float]):
    return lambda: box[0]


# --- the hooks chain ---------------------------------------------------------------------------------------------------------


async def test_the_impl_hooks_run_inside_the_runtimes_after_the_ledger_in_one_durable_call(make, install):
    rig = make(tool_step())
    recorder = Recorder(rig.ledger.log)
    probe = install(hooks=lambda call: recorder)
    ctx = spy(rig)
    result = await runtime.run_step(ctx, rig.deps(Fake()))
    assert result.status == "succeeded"
    assert [name for name, _ in rig.ledger.log] == ["reserve", "impl:on_issue", "commit", "impl:on_commit"]
    ((spec, hooks),) = ctx.seen                       # one durable call: every phase of both hook sets ran inside it
    assert type(hooks) is runtime._Hooks
    chain = hooks.inner.chain
    assert isinstance(chain[0], runtime._ToolLedger) and chain[1] is recorder and len(chain) == 2
    assert probe.calls[0].hooks is recorder                                  # the thunk reads what its hooks learned
    assert rig.kinds("tool.call") and rig.kinds("tool.result")               # the runtime's own events still ride the call


async def test_a_failed_call_runs_the_error_phase_of_the_ledger_then_the_impl(make, install):
    rig = make(tool_step())
    recorder = Recorder(rig.ledger.log)
    probe = install(hooks=lambda call: recorder)

    async def boom(call):
        raise ValueError("bad cell")
    probe.run = boom
    table = tools._IMPLS
    table[SB] = probe.impl()
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake()))
    assert result.status == "failed"
    assert [name for name, _ in rig.ledger.log] == ["reserve", "impl:on_issue", "release", "impl:on_error"]


async def test_the_tool_call_carries_inputs_prepared_and_its_own_call_key(make, install):
    seed = make().blobs
    sha = await seed.put_bytes(b"a,b\n1,2\n")
    step = tool_step(inputs=(InputBinding(name="data", source="run.data"),))
    run_input = RunInput(name="data", kind="dataset.tabular", sha256=sha, alias=f"art://{PROJECT}/{RUN}/_run/data")
    rig = make(step, plan=plan_of(step, inputs=(run_input,)))
    rig.blobs.blobs.update(seed.blobs)

    async def prepare(call, prep):
        async def thunk():
            return {"state": "ready"}
        await prep.call("sandbox.kernel", {"n": 1}, thunk, None)
        return {"profile": "small"}
    probe = install(prepare=prepare)
    ctx = spy(rig)
    result = await runtime.run_step(ctx, rig.deps(Fake()))
    assert result.status == "succeeded"
    (call,) = probe.calls
    assert call.inputs == (("data", sha),) and call.prepared == {"profile": "small"}
    assert call.call_key == key(2) == ctx.seen[-1][0].call_key and len(call.call_key) == 64


# --- the wall rule -----------------------------------------------------------------------------------------------------------


def queued_prepare(clock: list[float], calls: list[int]):
    async def prepare(call, prep):
        for _ in range(8):                       # a bound, so a missing wall rule fails the test instead of hanging it
            async def thunk():
                clock[0] += 50.0
                calls.append(1)
                return {"state": "queued"}
            body = await prep.call("sandbox.kernel", {"image": "ds-py"}, thunk, None)
            if body["state"] != "queued":
                return body
        return {"state": "queued"}
    return prepare


async def test_a_kernel_that_stays_queued_ends_a_tool_step_with_zero_tokens_at_its_wall_s(make, install):
    rig = make(tool_step())
    clock, calls = [0.0], []
    probe = install(prepare=queued_prepare(clock, calls))
    result = await runtime.run_step(rig.ctx(clock=clock_of(clock)), rig.deps(Fake()))
    assert result.status == "failed" and result.error.failure == "budget" and result.error.message.startswith("budget wall_s: ")
    assert len(calls) == 3 and probe.runs == 0                    # 50, 100, 150 s: the fourth Prepare.call was never made
    await rig.flush(result)
    (event,) = rig.kinds("budget.exhausted")
    assert event["kind"] == "wall_s" and event["used"] == 150.0 and event["cap"] == 120.0


async def test_the_wall_rule_ends_an_agent_step_whose_prepare_waits_too_long(make, install):
    rig = make(agent_step())
    clock, calls = [0.0], []
    probe = install(prepare=queued_prepare(clock, calls))
    fake = Fake(act(("c1", SB, {})), write(), submit())
    result = await runtime.run_step(rig.ctx(clock=clock_of(clock)), rig.deps(fake))
    assert result.status == "failed" and result.error.failure == "budget" and "wall_s" in result.error.message
    assert len(calls) == 3 and probe.runs == 0 and len(fake.turn_calls) == 1


async def test_the_wall_rule_is_checked_before_the_tools_own_call_after_prepare_used_the_budget(make, install):
    rig = make(tool_step())
    clock = [0.0]

    async def prepare(call, prep):
        async def thunk():
            clock[0] += 130.0
            return {"state": "ready"}
        return await prep.call("sandbox.kernel", {}, thunk, None)
    probe = install(prepare=prepare)
    result = await runtime.run_step(rig.ctx(clock=clock_of(clock)), rig.deps(Fake()))
    assert result.status == "failed" and result.error.failure == "budget" and probe.runs == 0


# --- prepare -----------------------------------------------------------------------------------------------------------------


def two_calls(thunks: list[str]):
    async def prepare(call, prep):
        out = []
        for tag in ("a", "b"):
            async def thunk(tag=tag):
                thunks.append(tag)
                return {"tag": tag}
            out.append(await prep.call("sandbox.kernel", {"i": tag}, thunk, None))
        return {"bodies": out}
    return prepare


async def test_prepare_calls_take_consecutive_call_seqs_and_a_redrive_replays_them_in_order(make, install):
    rig = make(tool_step())
    thunks: list[str] = []
    probe = install(prepare=two_calls(thunks))
    probe.crash = True
    ctx = spy(rig)
    with pytest.raises(asyncio.CancelledError):                   # the crash: both prepare calls are journaled, the tool's is not
        await runtime.run_step(ctx, rig.deps(Fake()))
    assert thunks == ["a", "b"]
    assert [(s.call_seq, s.kind, s.side_effect, s.name) for s, _ in ctx.seen] == [
        (1, "sandbox", "L1", "sandbox.kernel"), (2, "sandbox", "L1", "sandbox.kernel"), (3, "sandbox", "L1", SB)]
    probe.crash = False
    again = await runtime.run_step(ctx.redrive(), rig.deps(Fake()))
    assert again.status == "succeeded"
    assert thunks == ["a", "b"]                                    # served from the journal, not run again
    assert probe.calls[-1].prepared == {"bodies": [{"tag": "a"}, {"tag": "b"}]} and probe.calls[-1].call_key == key(3)
    assert set(rig.sub.journal) == {key(1), key(2), key(3)}


async def test_a_skip_result_makes_no_tool_call_and_is_the_result(make, install):
    text = "sandbox_error profile_exceeds_budget"
    skip = {"skip": {"text": text, "status": "error"}}

    async def prepare(call, prep):
        return skip
    rig = make(agent_step())
    probe = install(prepare=prepare)
    fake = Fake(act(("c1", SB, {})), write(), submit())
    result = await runtime.run_step(rig.ctx(), rig.deps(fake, egress_filter=Passthrough()))
    assert result.status == "succeeded" and probe.runs == 0
    (res,) = runtime_results(fake)
    assert res["status"] == "error" and res["body"] == text
    assert not [d for d in rig.kinds("tool.call") if d["tool"] == SB]       # nothing was issued for the tool's own call
    assert key(2) not in rig.sub.journal


def runtime_results(fake: Fake) -> list[dict]:
    return results(fake.turn_calls[1].messages[-1]["content"])


async def test_a_skip_in_a_tool_step_fails_the_step_by_name(make, install):
    async def prepare(call, prep):
        return {"skip": {"text": "sandbox_error x", "status": "error"}}
    rig = make(tool_step())
    probe = install(prepare=prepare)
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake(), egress_filter=Passthrough()))
    assert result.status == "failed" and "sandbox_error x" in result.error.message and probe.runs == 0


async def test_prepare_does_not_run_for_a_call_check_call_refused(make, install):
    async def prepare(call, prep):
        raise AssertionError("prepare ran after a refusal")
    rig = make(agent_step())
    probe = install(prepare=prepare)
    fake = Fake(act(("c1", SB, {"unexpected": 1})), write(), submit())
    await runtime.run_step(rig.ctx(), rig.deps(fake))
    assert [d["code"] for d in rig.kinds("tool.refused")] == ["bad_args"] and probe.runs == 0


# --- ToolAttemptEnd ----------------------------------------------------------------------------------------------------------


FAILURES = ("timeout", "oom", "transient", "error")


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("kind", ["tool", "agent"])
async def test_tool_attempt_end_from_prepare_ends_the_attempt_fresh_and_recorded(make, install, failure, kind):
    thunks: list[int] = []

    async def prepare(call, prep):
        async def thunk():
            thunks.append(1)
            return {"refused": "unavailable"}
        body = await prep.call("sandbox.kernel", {}, thunk, None)
        if "refused" in body:
            raise tools.ToolAttemptEnd(failure, "sandbox_error unavailable")                      # type: ignore[arg-type]
        return {}
    rig = make(tool_step() if kind == "tool" else agent_step())
    probe = install(prepare=prepare)
    ctx = rig.ctx()
    script = (lambda: Fake()) if kind == "tool" else (lambda: Fake(act(("c1", SB, {})), write(), submit()))
    first = await runtime.run_step(ctx, rig.deps(script()))
    second = await runtime.run_step(ctx.redrive(), rig.deps(script()))                 # the recorded body
    for result in (first, second):
        assert result.status == "failed" and result.error.failure == failure
        assert "sandbox_error unavailable" in result.error.message
    assert thunks == [1] and probe.runs == 0


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("kind", ["tool", "agent"])
async def test_tool_attempt_end_from_after_ends_the_attempt_on_a_fresh_and_a_recorded_body(make, install, failure, kind):
    def after(body):
        if body["data"]["status"] == "bad":
            raise tools.ToolAttemptEnd(failure, "cell ended badly")                                # type: ignore[arg-type]
    rig = make(tool_step() if kind == "tool" else agent_step())
    probe = install(after=after)
    probe.data = {"status": "bad"}
    ctx = rig.ctx()
    script = (lambda: Fake()) if kind == "tool" else (lambda: Fake(act(("c1", SB, {})), write(), submit()))
    first = await runtime.run_step(ctx, rig.deps(script(), egress_filter=Passthrough()))
    second = await runtime.run_step(ctx.redrive(), rig.deps(script(), egress_filter=Passthrough()))
    for result in (first, second):
        assert result.status == "failed" and result.error.failure == failure and "cell ended badly" in result.error.message
    assert probe.runs == 1                                                                         # the body was journaled once


async def test_after_that_does_not_raise_leaves_the_result_alone(make, install):
    seen: list[Any] = []
    rig = make(tool_step())
    probe = install(after=seen.append)
    probe.data = {"status": "ok"}
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake()))
    assert result.status == "succeeded" and seen[0]["text"] == "ran" and seen[0]["data"] == {"status": "ok"}


# --- lineage, previews, egress_rule_missing ----------------------------------------------------------------------------------


async def test_lineage_of_a_written_entry_reaches_register_artifact(make, install):
    rig = make(tool_step(outputs=(RESULT,)))
    probe = install()
    sha = await rig.blobs.put_bytes(b"{}")
    lineage = {"cells": ["c" * 64], "image": "sha256:" + "d" * 64, "seed": 7, "inputs": [["data", "e" * 64]]}
    probe.written = (OutputEntry(name="result", alias=f"{STEP_REF}/result", sha256=sha),)
    probe.data = {"media_type": "application/json", "size": 2, "lineage": {"result": lineage}}
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake()))
    assert result.status == "succeeded"
    await rig.flush(result)
    (registered,) = rig.registered
    assert registered["lineage"] == lineage and registered["alias"] == f"{STEP_REF}/result"


async def test_an_entry_without_lineage_registers_none(make, install):
    rig = make(tool_step(outputs=(RESULT,)))
    probe = install()
    sha = await rig.blobs.put_bytes(b"{}")
    probe.written = (OutputEntry(name="result", alias=f"{STEP_REF}/result", sha256=sha),)
    probe.data = {"media_type": "application/json", "size": 2}
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake()))
    await rig.flush(result)
    assert rig.registered[0]["lineage"] is None


async def test_previews_pass_the_artifact_kind_and_the_binding_name_as_the_filter_source(make):
    seed = make().blobs
    data_sha = await seed.put_bytes(b"a,b\n1,2\n")
    prof_sha = await seed.put_bytes(b'{"n": 2}')
    step = mk_step(inputs=(InputBinding(name="d", source="run.data"), InputBinding(name="p", source="demo.profile.profile")))
    run_input = RunInput(name="data", kind="dataset.tabular", sha256=data_sha, alias=f"art://{PROJECT}/{RUN}/_run/data")
    rig = make(step, plan=plan_of(step, m3b.PRODUCER, inputs=(run_input,)), attempts=(profile_attempt(prof_sha),))
    rig.blobs.blobs.update(seed.blobs)
    flt = Passthrough()
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake(write(), submit()), egress_filter=flt))
    assert result.status == "succeeded"
    assert [source for source, _ in flt.seen] == ["input:dataset.tabular:d", "input:profile.json:p"]


class Missing:
    def filter_text(self, text: str, *, data_policy: str, source: str) -> str:
        return "[withheld: egress_rule_missing:dataset.tabular]"


async def test_an_egress_rule_missing_text_in_a_tool_result_degrades_by_name(make, install):
    rig = make(agent_step())
    install().text = "rows"
    fake = Fake(act(("c1", SB, {})), write(), submit())
    result = await runtime.run_step(rig.ctx(), rig.deps(fake, egress_filter=Missing()))
    await rig.flush(result)
    reasons = [d["reason"] for d in rig.kinds("service.degraded")]
    assert reasons.count("egress_rule_missing") == 1 and "egress_filter_missing" not in reasons
    (res,) = runtime_results(fake)
    assert "egress_rule_missing" in res["body"]


async def test_an_egress_rule_missing_text_in_an_input_preview_degrades_by_name(make):
    seed = make().blobs
    sha = await seed.put_bytes(b"a,b\n1,2\n")
    step = mk_step(inputs=(InputBinding(name="d", source="run.data"),))
    run_input = RunInput(name="data", kind="dataset.tabular", sha256=sha, alias=f"art://{PROJECT}/{RUN}/_run/data")
    rig = make(step, plan=plan_of(step, inputs=(run_input,)))
    rig.blobs.blobs.update(seed.blobs)
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake(write(), submit()), egress_filter=Missing()))
    await rig.flush(result)
    assert [d["reason"] for d in rig.kinds("service.degraded")] == ["egress_rule_missing"]


# --- L3 and L4 writes: the effect check and the identity ---------------------------------------------------------------------


class Write(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    note: str = "n"
    mode: str = "append"


@pytest.fixture
def writer(monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    table["data.sql_write"] = tools.ToolImpl("data.sql_write", Write, Probe().run)
    table["data.sql_ddl_drop"] = tools.ToolImpl("data.sql_ddl_drop", AnyArgs, Probe().run)
    monkeypatch.setattr(effects, "_EFFECTS", {})


def l3_step():
    return mk_step(tools=(*mk_step().tools, ToolGrant(name="data.sql_write", level="L3")), side_effect_max="L3",
                   gate=GateSpec(when="before", kind="approve_l3", prompt="ok?"))


async def test_an_l3_tool_without_an_effect_is_a_journaled_not_implemented_with_no_claim(make, writer):
    rig = make(l3_step())
    ctx = await approved_l3(rig)
    fake = Fake(act(("c1", "data.sql_write", {"table": "t"})), write(), submit())
    result = await runtime.run_step(ctx, rig.deps(fake))
    assert result.status == "succeeded"
    assert ctx.effects == () and not ctx._held.outbox                      # never reached ctx.external_write: no row, no claim
    assert [d["code"] for d in rig.kinds("tool.refused")] == ["not_implemented"]
    assert key(2) in rig.sub.journal                                       # the refusal is journaled, like any other
    (res,) = runtime_results(fake)
    assert res["status"] == "refused" and res["body"].startswith("not_implemented")


async def test_an_l4_tool_without_an_effect_opens_no_confirm_gate(make, writer):
    step = mk_step(tools=(*mk_step().tools, ToolGrant(name="data.sql_ddl_drop", level="L4")), side_effect_max="L4")
    rig = make(step)
    ctx = rig.ctx()
    fake = Fake(act(("c1", "data.sql_ddl_drop", {})), write(), submit())
    result = await runtime.run_step(ctx, rig.deps(fake))
    assert result.status == "succeeded" and not ctx.gates and ctx.effects == ()
    assert [d["code"] for d in rig.kinds("tool.refused")] == ["not_implemented"]


async def one_write(make, args: dict, *, held=None):
    rig = make(l3_step())
    if held is None:
        ctx = await approved_l3(rig)
    else:
        ctx = rig.ctx(held=held)
    result = await runtime.run_step(ctx, rig.deps(Fake(act(("c1", "data.sql_write", args)), write(), submit())))
    assert result.status == "succeeded", result.error
    return ctx


async def test_omitted_defaults_and_nfc_nfd_give_one_outbox_row_and_a_changed_value_gives_two(make, writer):
    effects.register_effect("data.sql_write", _ok)
    nfc, nfd = unicodedata.normalize("NFC", "café"), unicodedata.normalize("NFD", "café")
    assert nfc != nfd
    first = await one_write(make, {"table": nfc})                                         # defaults omitted
    (written,) = first.effects
    assert written.payload == {"tool": "data.sql_write", "args": {"table": nfc, "note": "n", "mode": "append"}}
    held = first._held
    again = await one_write(make, {"table": nfd, "note": "n", "mode": "append"}, held=held)    # NFD, defaults spelled out
    assert len(again.effects) == 1 and len(held.outbox) == 1
    third = await one_write(make, {"table": nfc, "note": "other"}, held=held)           # a changed value is a new write
    assert len(third.effects) == 2 and len(held.outbox) == 2


async def test_nfc_covers_nested_strings_and_keys(make, writer):
    from ds_agents.engine.runtime import _nfc
    nfd = unicodedata.normalize("NFD", "café")
    out = _nfc({nfd: [nfd, {"k" + nfd: (nfd, 3, None, True)}]})
    assert out == {"café": ["café", {"kcafé": ["café", 3, None, True]}]}


async def _ok(write_):
    return {"written": True}


class Drop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tables: list[str]
    also: list[str] = ["prod.users"]


async def test_the_confirm_l4_gate_lists_the_validated_args_the_effect_receives(make, monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    table["data.sql_ddl_drop"] = tools.ToolImpl("data.sql_ddl_drop", Drop, Probe().run)
    monkeypatch.setattr(effects, "_EFFECTS", {"data.sql_ddl_drop": _ok})
    rig = make(mk_step(tools=(*mk_step().tools, ToolGrant(name="data.sql_ddl_drop", level="L4")), side_effect_max="L4"))
    ctx = rig.ctx(sleep=m3b._instant)
    fake = Fake(act(("c1", "data.sql_ddl_drop", {"tables": ["tmp.a"]})), write(), submit())
    task = asyncio.create_task(rig.go(fake, ctx=ctx))
    for _ in range(300):
        await asyncio.sleep(0)
        if ctx.gates:
            break
    (gid,) = ctx.gates
    objects = ctx.gates[gid].payload.body.objects
    ctx.decide_gate(GateDecision(gate_id=gid, action="approve", decided_by="owner:1", payload_sha256=ctx.gate_sha(gid)))
    await task
    (done,) = ctx.effects
    assert done.payload["args"]["also"] == ["prod.users"]
    assert any("prod.users" in line for line in objects)


class Tagged(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    tags: dict[str, str] = {}

    @field_validator("tags")
    @classmethod
    def _collide(cls, value: dict[str, str]) -> dict[str, str]:
        """The protocol already refuses colliding keys from the model; a validated form is the only way to reach the runtime."""
        if value.get("boom"):
            return {unicodedata.normalize("NFD", "café"): "a", "café": "b"}
        return value


async def test_an_nfc_key_collision_is_a_journaled_bad_args_with_no_row_and_no_tool_calls_spent(make, monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    table["data.sql_write"] = tools.ToolImpl("data.sql_write", Tagged, Probe().run)
    monkeypatch.setattr(effects, "_EFFECTS", {"data.sql_write": _ok})
    rig = make(mk_step(tools=(*mk_step().tools, ToolGrant(name="data.sql_write", level="L3")), side_effect_max="L3",
                       gate=GateSpec(when="before", kind="approve_l3", prompt="ok?"),
                       budget=Budget(usd=5.0, tokens=1_000_000, wall_s=120, tool_calls=2)))
    ctx = await approved_l3(rig)
    fake = Fake(act(("c1", "data.sql_write", {"table": "t", "tags": {"boom": "x"}})),
                act(("c2", "data.sql_write", {"table": "t"})), write(), submit())
    result = await runtime.run_step(ctx, rig.deps(fake))
    assert result.status == "succeeded", result.error
    assert [d["code"] for d in rig.kinds("tool.refused")] == ["bad_args"]
    assert len(ctx.effects) == 1 and len(ctx._held.outbox) == 1          # only the second wrote


@pytest.mark.parametrize("how", ["skip", "raise"])
async def test_a_prepare_that_skips_or_raises_spends_no_tool_calls_and_keeps_its_slot(make, install, how):
    state = {"n": 0}

    async def prepare(call, prep):
        state["n"] += 1
        if state["n"] > 1:
            return {}
        if how == "raise":
            raise ValueError("prepare broke")
        return {"skip": {"text": "sandbox_error x", "status": "error"}}
    rig = make(agent_step(budget=Budget(usd=5.0, tokens=1_000_000, wall_s=120, tool_calls=2)))
    probe = install(prepare=prepare)
    ctx = spy(rig)
    fake = Fake(act(("c1", SB, {}), ("c2", SB, {})), write(), submit())
    result = await runtime.run_step(ctx, rig.deps(fake, egress_filter=Passthrough()))
    assert result.status == "succeeded", result.error
    assert probe.runs == 1
    assert [s.call_seq for s, _ in ctx.seen if s.name == SB] == [3]  # slot 2 (the first call's) is not reused


async def test_a_lineage_that_is_not_an_object_is_a_repairable_bad_args_at_the_call(make, install):
    rig = make(tool_step(outputs=(RESULT,)))
    probe = install()
    sha = await rig.blobs.put_bytes(b"{}")
    probe.written = (OutputEntry(name="result", alias=f"{STEP_REF}/result", sha256=sha),)
    probe.data = {"media_type": "application/json", "size": 2, "lineage": {"result": "not-an-object"}}
    result = await runtime.run_step(rig.ctx(), rig.deps(Fake(), egress_filter=Passthrough()))
    assert result.status == "failed" and "bad_args" in result.error.message and "lineage" in result.error.message
    assert not rig.registered


def test_nfc_raises_on_a_key_collision():
    nfd = unicodedata.normalize("NFD", "café")
    with pytest.raises(runtime.NfcKeyCollision):
        runtime._nfc({nfd: "a", "café": "b"})


def test_input_kind_of_a_binding_not_in_the_plan_raises():
    from types import SimpleNamespace
    plan = SimpleNamespace(inputs=(), steps=())
    for source in ("run.nope", "nostep.out"):
        with pytest.raises(runtime.MissingRef):
            runtime._Attempt.input_kind(SimpleNamespace(plan=plan), SimpleNamespace(source=source, name="x"))


# --- M4b Revision 11: per-name write meta, grounding under redacted ----------------------------------------------------------


def test_write_meta_reads_the_entry_own_name_from_data_meta_and_falls_back_to_the_pair():
    body = {"data": {"media_type": "text/csv", "size": 5,
                     "meta": {"a": {"media_type": "image/png", "size": 9}, "b": {"media_type": "application/json", "size": 2}}}}
    meta = runtime._Attempt.write_meta
    assert meta(body, {"name": "a"}) == ("image/png", 9)
    assert meta(body, {"name": "b"}) == ("application/json", 2)
    assert meta(body, {"name": "c"}) == ("text/csv", 5)                          # not in meta: the old pair
    assert meta({"data": {}}, {"name": "c"}) == ("application/octet-stream", 0)
    assert meta({"data": {"meta": {"a": "x"}}}, {"name": "a"}) == ("application/octet-stream", 0)


async def test_a_grounding_provider_that_trains_on_prompts_is_refused_under_redacted(make, monkeypatch):
    from ds_agents.engines.schema import GroundingSpec, ProviderSpec
    roles = dict(m3b.ENGINES.roles)
    roles["specialist.reason"] = roles["specialist.reason"].model_copy(update={"grounding": GroundingSpec(provider="nx")})
    engines = m3b.EnginesSnapshot(profile="test", resolved_at="", roles=roles)
    monkeypatch.setattr(runtime.llm.registry, "provider",
                        lambda name: ProviderSpec(name=name, base_url="http://x", trains_on_prompts=True))
    rig = make(engines=engines, data_policy="redacted")
    result = await rig.go(Fake(write(), submit()), ground=lambda **k: pytest.fail("no call"))
    assert result.status == "succeeded"
    await rig.flush(result)
    assert [d for d in rig.kinds("service.degraded") if d["reason"] == "grounding_refused"]
    rig = make(engines=engines, data_policy="cloud_ok")                           # the same provider under cloud_ok is asked
    seen = []

    async def ground(*, spec, query, data_policy):
        seen.append(spec.provider)
        return {"status": "ok", "text": "[E1] x"}
    assert (await rig.go(Fake(write(), submit()), ground=ground)).status == "succeeded" and seen == ["nx"]


def _grounded(**spec: Any):
    from ds_agents.engines.schema import GroundingSpec
    roles = dict(m3b.ENGINES.roles)
    roles["specialist.reason"] = roles["specialist.reason"].model_copy(update={"grounding": GroundingSpec(provider="nx", **spec)})
    return m3b.EnginesSnapshot(profile="test", resolved_at="", roles=roles)


def _trains(monkeypatch, flag: dict):
    from ds_agents.engines.schema import ProviderSpec
    monkeypatch.setattr(runtime.llm.registry, "provider",
                        lambda name: ProviderSpec(name=name, base_url="http://x", trains_on_prompts=flag["on"]))


async def test_a_required_grounding_on_a_training_provider_under_redacted_fails_the_attempt(make, monkeypatch):
    _trains(monkeypatch, {"on": True})
    rig = make(engines=_grounded(required=True), data_policy="redacted")
    result = await rig.go(Fake(write(), submit()), ground=lambda **k: pytest.fail("no call"))
    assert result.status == "failed" and "GroundingUnavailable" in str(result.error)


async def test_flipping_trains_on_prompts_between_a_crash_and_the_redrive_does_not_diverge(make, monkeypatch):
    flag = {"on": False}
    _trains(monkeypatch, flag)
    rig = make(engines=_grounded(), data_policy="redacted")

    async def ground(*, spec, query, data_policy):
        return {"status": "ok", "text": "[E1] x"}

    class Crash(Fake):
        async def __call__(self, role, messages, **kw):
            if len(self.calls) == 1:                                    # grounding is journaled; the second turn dies
                rig.sub.crash()
                await asyncio.sleep(0)
            return await super().__call__(role, messages, **kw)

    ctx = rig.ctx()
    task = asyncio.create_task(runtime.run_step(ctx, rig.deps(Crash(write(), submit()), ground=ground)))
    await asyncio.wait([task])
    assert task.cancelled()
    flag["on"] = True                                                   # the owner changed the flag meanwhile
    result = await runtime.run_step(ctx.redrive(), rig.deps(Fake(write(), submit()), ground=ground))
    assert result.status == "succeeded", result.error


def test_the_noetrix_client_refuses_a_training_provider_under_redacted(test_config):
    from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
    nx = test_config.providers["nx"].model_copy(update={"trains_on_prompts": True})
    with pytest.raises(NoetrixError) as e:
        NoetrixClient.from_provider(nx, data_policy="redacted")
    assert e.value.kind == "config" and "trains on prompts" in str(e.value)
    assert NoetrixClient.from_provider(nx, data_policy="cloud_ok").base_url
    assert NoetrixClient.from_provider(nx.model_copy(update={"trains_on_prompts": False}), data_policy="redacted").base_url
