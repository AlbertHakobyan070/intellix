"""M5-6b: the run-time half of a late-bound `choose` gate (M5a Revision 20 F5, F6; B-80's platform half). No pg, no network.

`run_gate_step` reads the options of a gate whose ask has `options_from` from the platform-built `method_choice.json` of a
`tables.evaluate` step (never an agent's file), asks the owner with platform text only, and writes `tables.resolved` of the record
with the owner's pick as the step's single output. Every refusal is `StepKindUnavailable("gate_options_invalid")`, before any gate
is opened or after a decision that is no owner's pick in the record's options; a reject or an expiry (the default is reject) ends
the attempt cancelled. A re-drive builds the same payload."""
import asyncio
import dataclasses
import hashlib

import pytest

from ds_agents.engine import gates
from ds_agents.engine.program import AttemptRow
from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.engine.state import gate_id
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import digest, jcs
from ds_agents.plan.ir import ArtifactContract, Budget, GateDecision, InputBinding, MethodChoice, OwnerAsk, RunInput, Step
from ds_agents.plan.tables import resolved
from tests.engine.fake_step import FakeStepContext
from tests.engine.support import MemoryBlobs
from tests.engine.test_gates import snapshot, waiting
from tests.engine.test_schedule import NOW, RUN, mk_plan

TIE = MethodChoice(
    table="skills/cmp.core/tables/engine.csv", digest="a" * 64, rule_id="r1", selected={"engine": "tie"}, alternatives=(),
    rule_or_rationale="tie", why_not="w", source="S", tie=True, options=("duckdb", "postgres"), missing_inputs=(),
    choice_id="stats.select:engine.csv", inputs={}, decided_by="table")
PICKED = ArtifactContract(name="picked", kind="method_choice.json", schema_id="method_choice.v1")
FREE = Budget(usd=0, tokens=0, wall_s=0)


def dumped(**changes) -> dict:
    return {**TIE.model_dump(mode="json"), **changes}


def producer(kind="tool", tool="tables.evaluate") -> Step:
    return Step(id="stats.select", title="select", kind=kind, tool=tool if kind == "tool" else None,
                agent="analyst" if kind == "agent_task" else None, budget=FREE,
                outputs=(ArtifactContract(name="choice", kind="method_choice.json"),))


def pick_step(options_from: str, source: str) -> Step:
    return Step(id="stats.pick", title="Pick", kind="gate", resource="interactive", outputs=(PICKED,), budget=FREE,
                inputs=(InputBinding(name="choice", source=source),),
                ask=OwnerAsk(kind="choose", prompt="Which?", options_from=options_from))


def make_ctx(record: bytes | None = None, *, source="stats.select.choice", options_from="choice", prod=None, expire=False):
    data = jcs(TIE.model_dump(mode="json")) if record is None else record
    sha = hashlib.sha256(data).hexdigest()
    blobs = MemoryBlobs()
    blobs.blobs[sha] = data
    step = pick_step(options_from, source)
    run_inputs, attempts = (), ()
    if source.startswith("run."):
        run_inputs = (RunInput(name="choice", kind="method_choice.json", sha256=sha, alias=f"art://chat/{RUN}/_run/choice"),)
    else:
        out = OutputEntry(name="choice", alias=f"art://chat/{RUN}/stats.select/choice", sha256=sha)
        attempts = (AttemptRow(revision=1, step_id="stats.select", attempt=1, status="succeeded", step_key="k" * 64,
                               resource="batch", substrate_ref="r", outputs=(out,), error=None, started_at=NOW, finished_at=NOW),)
    snap = dataclasses.replace(snapshot(), revision=1, attempts=attempts)
    kw = {}
    if expire:
        async def instant(_seconds):
            await asyncio.sleep(0)
        kw["sleep"] = instant
    plan = mk_plan(prod or producer(), step, inputs=run_inputs)
    return FakeStepContext(FakeSubstrate(), snap, plan, step, blobs=blobs, holds_slot=False, **kw), sha


def decide(ctx, gid, action="choose", option="postgres", by="owner:42"):
    ctx.decide_gate(GateDecision(gate_id=gid, action=action, decided_by=by, payload_sha256=ctx.gate_sha(gid), option=option))


async def asked(ctx):
    task = asyncio.create_task(gates.run_gate_step(ctx))
    await waiting(ctx, lambda: ctx.gates)
    (gid, request), = ctx.gates.items()
    return task, gid, request


async def test_the_options_come_from_the_platform_record_and_the_choice_is_tables_resolved():
    ctx, sha = make_ctx()
    task, gid, request = await asked(ctx)
    assert gid == gate_id(RUN, "stats.pick:1:ask")
    assert (request.gate_kind, request.default_action, request.timeout_s) == ("method_choice", "reject", 86_400)
    assert [o.id for o in request.payload.body.options] == list(TIE.options) and request.payload.body.default_option is None
    assert {o.why_not for o in request.payload.body.options} == {"w"}
    decide(ctx, gid)
    result = await task
    want = resolved(TIE, chosen="postgres", decided_by="owner", rationale=f"owner:{gid}")
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["picked"] and result.finish is not None
    assert ctx.blobs.blobs[result.outputs[0].sha256] == jcs(want.model_dump(mode="json"))
    assert set(ctx.blobs.blobs) == {sha, result.outputs[0].sha256}


@pytest.mark.parametrize("option,by", [("mongodb", "owner:42"), ("postgres", "timeout")])
async def test_an_option_outside_the_records_options_or_a_timeout_choice_is_refused_and_writes_no_output(option, by):
    ctx, sha = make_ctx()
    task, gid, _ = await asked(ctx)
    decide(ctx, gid, option=option, by=by)
    with pytest.raises(StepKindUnavailable, match="gate_options_invalid"):
        await task
    assert set(ctx.blobs.blobs) == {sha}


REFUSED = {
    "agent_task": dict(prod=producer("agent_task")),
    "profiler": dict(prod=producer(tool="profiler.profile")),
    "run-input": dict(source="run.choice"),
    "no-input": dict(options_from="ghost"),
}


@pytest.mark.parametrize("kw", REFUSED.values(), ids=REFUSED)
async def test_a_source_that_is_not_a_tables_evaluate_output_is_refused_before_any_gate(kw):
    ctx, _ = make_ctx(**kw)
    with pytest.raises(StepKindUnavailable, match="gate_options_invalid"):
        await gates.run_gate_step(ctx)
    assert ctx.gates == {}


OWNER = f"owner:{gate_id(RUN, 'x')}"
BAD_RECORDS = {
    "no-tie": jcs(dumped(tie=False)),
    "resolved": jcs(resolved(TIE, chosen="duckdb", decided_by="owner", rationale=OWNER).model_dump(mode="json")),
    "one-option": jcs(dumped(options=["duckdb"])),
    "not-json": b"not json",
    "not-a-record": jcs({"x": 1}),
}


@pytest.mark.parametrize("data", BAD_RECORDS.values(), ids=BAD_RECORDS)
async def test_a_record_that_is_no_open_tie_is_refused_before_any_gate(data):
    ctx, _ = make_ctx(data)
    with pytest.raises(StepKindUnavailable, match="gate_options_invalid"):
        await gates.run_gate_step(ctx)
    assert ctx.gates == {}


async def test_a_reject_and_an_expiry_end_the_attempt_cancelled_rejected():
    ctx, _ = make_ctx()
    task, gid, _ = await asked(ctx)
    decide(ctx, gid, action="reject", option=None)
    result = await task
    assert (result.status, result.error.failure) == ("cancelled", "rejected")
    ctx, _ = make_ctx(expire=True)
    result = await gates.run_gate_step(ctx)
    assert (result.status, result.error.failure, result.outputs) == ("cancelled", "rejected", ())


async def test_a_re_drive_asks_the_same_gate_with_the_same_payload():
    first, _ = make_ctx()
    second, _ = make_ctx()
    tasks = [asyncio.create_task(gates.run_gate_step(c)) for c in (first, second)]
    await waiting(first, lambda: first.gates)
    await waiting(second, lambda: second.gates)
    (g1, r1), = first.gates.items()
    (g2, r2), = second.gates.items()
    assert g1 == g2 and digest(r1.payload.model_dump(mode="json")) == digest(r2.payload.model_dump(mode="json"))
    for task in tasks:
        task.cancel()
