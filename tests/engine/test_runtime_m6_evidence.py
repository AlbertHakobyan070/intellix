"""M6 §3.6 (M6-D5, M6-D41) in the runtime: the producer stamp and `StepRuntime.evidence`'s producer rule (W0k-b2b; B2).

Hermetic over the M3b and M5 rigs. Only `engine/runtime.py` sets `producer`, overwriting what it was handed: `knowledge.program`
on a `KnowledgeRunner`'s `evidence.json` outputs, the tool's name on the `written` entries of `evidence.write` and
`argus.research`, null on every other entry. A claim's `evidence:<sha>:<item>` resolves only through an `evidence.json` input
bound to a producer-stamped output, in the plan's revision or the parent a lock continues; a run input never does. Problems in
order: `evidence_unknown`, `evidence_item_unknown`, `evidence_generated`, `evidence_model`, `evidence_computed`,
`evidence_unverified`.
"""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from ds_agents.engine.actions import MarkSucceeded
from ds_agents.engine.program import AttemptRow, StepResult
from ds_agents.engine.state import LOCK_REASON, OutputRef
from ds_agents.engine.substrate_reconciler import _Driver
from ds_agents.events.models import OutputEntry
from ds_agents.plan.ir import ArtifactContract, InputBinding, RunInput, Step, ToolGrant
from ds_agents.policy.data_policy import DataPolicyFilter
from ds_agents.tools import registry as tools
from tests.engine import test_runtime as m3b
from tests.engine.test_runtime import GRANTS, KEY, PROJECT, RUN, STEP_REF, Fake, act, mk_step, plan_of, sha_of, submit, write
from tests.engine.test_runtime_m5 import RESULT_AT, at, step_claims, t2

make = m3b.make                       # the M3b suite's rig-builder fixture, visible to this module's tests

EV = ArtifactContract(name="evidence_q", kind="evidence.json")


def item(id_: str, source_kind: str, provenance: str, verified: bool) -> dict[str, Any]:
    return {"id": id_, "source_kind": source_kind, "provenance": provenance, "quote_verified": verified}


BUNDLE = json.dumps({"items": [
    item("nx001", "noetrix_chunk", "authored", True),     # re-read through /chunks/{id}: citable
    item("nx002", "noetrix_chunk", "source", False),      # not re-read
    item("ar001", "argus_finding", "web", True),
    item("mk001", "model", "model", False),
    item("cp001", "computation", "computed", False),
    item("af001", "artifact", "computed", False),
    item("nx003", "noetrix_chunk", "generated", True),    # unreachable through §3.1; the M5 guard stays
]}).encode()
BUNDLE_SHA = sha_of(BUNDLE)


def made(step_id: str, outputs: dict[str, str | None], *, sha: str = BUNDLE_SHA, revision: int = 1,
         attempt: int = 1) -> AttemptRow:
    """A succeeded attempt of `step_id` whose outputs (name -> producer) all hold `sha`."""
    entries = tuple(OutputEntry(name=name, alias=f"art://{PROJECT}/{RUN}/{step_id}/{name}", sha256=sha, producer=producer)
                    for name, producer in outputs.items())
    return AttemptRow(revision=revision, step_id=step_id, attempt=attempt, status="succeeded", step_key=KEY, resource="batch",
                      substrate_ref="s", outputs=entries, error=None, started_at=at(0), finished_at=at(1))


GROUND = mk_step(id="demo.ground", kind="knowledge", agent="researcher", outputs=(EV,), tools=())


def reader_of(source: str = "demo.ground.evidence_q", **fields: Any) -> Step:
    return t2(inputs=(InputBinding(name="ev", source=source, **fields),), depends_on=("demo.ground",))


async def cited(make: Any, ref_item: str, *, attempts: tuple[AttemptRow, ...], plan: Any = None, reader: Step | None = None,
                inputs: tuple[RunInput, ...] = ()) -> Any:
    """How a fact claim's source `evidence:<BUNDLE_SHA>:<ref_item>` resolves in the reader (the claim also cites the step's own
    result, so it is kept)."""
    reader = reader or reader_of()
    plan = plan or plan_of(reader, GROUND, inputs=inputs)
    rig = make(reader, plan=plan, attempts=attempts)
    await rig.blobs.put_bytes(BUNDLE)
    await rig.blobs.put_bytes(b"{}")                  # another attempt's bytes, which the reader may bind
    claim = {"id": "c1", "text": "a fact", "kind": "fact", "sources": [f"evidence:{BUNDLE_SHA}:{ref_item}", RESULT_AT]}
    result = await rig.go(Fake(write(), submit(claims=[claim])), egress_filter=DataPolicyFilter())
    assert result.status == "succeeded", result.error
    await rig.flush(result)
    (stored,) = step_claims(rig).claims
    return stored.sources[0]


# --- the rule (§3.6) ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("producer", ["knowledge.program", "evidence.write", "argus.research"])
@pytest.mark.parametrize("ref_item", ["nx001", "ar001"])
async def test_a_verified_item_of_a_producer_stamped_bundle_resolves(make, producer, ref_item):
    source = await cited(make, ref_item, attempts=(made("demo.ground", {"evidence_q": producer}),))
    assert (source.kind, source.locator, source.problem, source.sha256) == ("evidence", ref_item, None, BUNDLE_SHA)


@pytest.mark.parametrize(("ref_item", "problem"), [("nx009", "evidence_item_unknown"), ("nx003", "evidence_generated"),
                                                   ("mk001", "evidence_model"), ("cp001", "evidence_computed"),
                                                   ("af001", "evidence_computed"), ("nx002", "evidence_unverified")])
async def test_each_uncitable_item_of_a_stamped_bundle_has_its_problem(make, ref_item, problem):
    source = await cited(make, ref_item, attempts=(made("demo.ground", {"evidence_q": "knowledge.program"}),))
    assert (source.problem, source.sha256) == (problem, None)


async def test_a_knowledge_steps_unstamped_output_is_evidence_unknown(make):
    """B-95's cases: a bundle a cell collected or an `artifact.write` relayed carries no producer, whatever its step's kind."""
    source = await cited(make, "nx001", attempts=(made("demo.ground", {"evidence_q": None}),))
    assert (source.problem, source.sha256) == ("evidence_unknown", None)


async def test_an_unstamped_tool_steps_bundle_no_longer_counts(make):
    """M5-2's S7 rule is replaced: a tool step's output counts only when the runtime stamped it."""
    fetch = mk_step(id="demo.ground", kind="tool", agent=None, tool="artifact.read", tools=(), side_effect_max="L1",
                    outputs=(EV,))
    reader = reader_of()
    source = await cited(make, "nx001", attempts=(made("demo.ground", {"evidence_q": None}),), reader=reader,
                         plan=plan_of(reader, fetch))
    assert (source.problem, source.sha256) == ("evidence_unknown", None)


async def test_a_run_input_bundle_is_never_a_producer(make):
    """M6-D41: an owner-supplied `evidence.json` cannot be re-read against its source."""
    run_ev = RunInput(name="ev", kind="evidence.json", sha256=BUNDLE_SHA, alias=f"art://{PROJECT}/{RUN}/_run/ev")
    reader = t2(inputs=(InputBinding(name="ev", source="run.ev"),))
    source = await cited(make, "nx001", attempts=(), reader=reader, plan=plan_of(reader, inputs=(run_ev,)))
    assert (source.problem, source.sha256) == ("evidence_unknown", None)


async def test_the_binding_must_be_the_stamped_output_itself(make):
    """Same bytes, same step: the reader binds `copy`, which no producer stamped, so `evidence_q`'s stamp does not count."""
    ground = GROUND.model_copy(update={"outputs": (EV, ArtifactContract(name="copy", kind="evidence.json"))})
    reader = reader_of("demo.ground.copy")
    attempts = (made("demo.ground", {"evidence_q": "knowledge.program", "copy": None}),)
    source = await cited(make, "nx001", attempts=attempts, reader=reader, plan=plan_of(reader, ground))
    assert (source.problem, source.sha256) == ("evidence_unknown", None)


async def test_a_bundle_unknown_to_the_step_is_evidence_unknown(make):
    """A stamped bundle the reader is not bound to (demo.other's) is not a source of this step."""
    other = mk_step(id="demo.other", kind="knowledge", agent="researcher", outputs=(EV,), tools=())
    reader = reader_of()
    attempts = (made("demo.ground", {"evidence_q": "knowledge.program"}, sha=sha_of(b"{}")),
                made("demo.other", {"evidence_q": "knowledge.program"}))
    source = await cited(make, "nx001", attempts=attempts, reader=reader, plan=plan_of(reader, GROUND, other))
    assert (source.problem, source.sha256) == ("evidence_unknown", None)


@pytest.mark.parametrize(("reason", "made_in", "problem"), [("replanned", 1, "evidence_unknown"), (LOCK_REASON, 1, None),
                                                            (LOCK_REASON, 2, None)], ids=["replan", "lock", "lock_own"])
async def test_a_stamped_bundle_counts_in_the_plans_revision_or_the_parent_a_lock_continues(make, reason, made_in, problem):
    reader = reader_of(optional=True)
    plan = plan_of(reader, GROUND).model_copy(update={"revision": 2, "parent_revision": 1, "reason": reason})
    source = await cited(make, "nx001", attempts=(made("demo.ground", {"evidence_q": "knowledge.program"}, revision=made_in),),
                         plan=plan, reader=reader)
    assert (source.problem, source.sha256) == (problem, None if problem else BUNDLE_SHA)


# --- the memo carry-over: a replan or a fork reuse keeps the stamp -----------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="named gap C1-G1: substrate_reconciler.py is frozen (L-66); the memo carry-over "
                   "drops `producer`, so a carried-over bundle fails closed")
async def test_a_memo_hits_row_keeps_each_outputs_producer():
    """`_Driver._mark_succeeded` writes the carried-over `OutputRef`s' `producer` into the new revision's row (plan_program._refs
    reads it back from the source row). Fails until substrate_reconciler's `_entry` passes `producer` (lead edit)."""
    marked: list[OutputEntry] = []

    class Sub:
        @contextlib.asynccontextmanager
        async def _fenced(self, *args: Any, **kwargs: Any):
            yield None, None

    async def mark(conn, action, status, outputs=(), degraded=None) -> bool:
        marked.extend(outputs)
        return False                                  # a repeat: nothing more is written

    driver = _Driver(worker=SimpleNamespace(substrate=Sub()), run_id=RUN, epoch=1)
    driver._mark = mark
    action = MarkSucceeded(step_id="demo.ground", revision=2, attempt=2, resource="batch", step_key=KEY, source_ref="s",
                           outputs=(OutputRef(name="evidence_q", sha256=BUNDLE_SHA, producer="knowledge.program"),
                                    OutputRef(name="note", sha256=BUNDLE_SHA)))
    await driver._mark_succeeded(SimpleNamespace(project_id=PROJECT), action)
    assert [(e.name, e.producer) for e in marked] == [("evidence_q", "knowledge.program"), ("note", None)]


async def test_a_replans_reader_resolves_the_bundle_the_memo_carried_over(make):
    """Revision 2 reuses demo.ground through the memo: its row, stamped as the source row was, makes the bundle citable."""
    reader = reader_of(optional=True)
    plan = plan_of(reader, GROUND).model_copy(update={"revision": 2, "parent_revision": 1, "reason": "replanned"})
    attempts = (made("demo.ground", {"evidence_q": "knowledge.program"}, revision=1),
                made("demo.ground", {"evidence_q": "knowledge.program"}, revision=2, attempt=2))
    source = await cited(make, "nx001", attempts=attempts, plan=plan, reader=reader)
    assert (source.problem, source.sha256) == (None, BUNDLE_SHA)


# --- the stamp: a knowledge runner's outputs ---------------------------------------------------------------------------------


class Runner:
    def __init__(self, outputs) -> None:
        self.outputs = outputs

    async def run(self, *, ctx, calls) -> StepResult:
        return StepResult("succeeded", outputs=await self.outputs(ctx))


@pytest.mark.parametrize("handed", [None, "evidence.write", "argus.research"])
async def test_a_runners_evidence_json_outputs_are_stamped_knowledge_program_and_its_others_null(make, handed):
    note = ArtifactContract(name="note", kind="result.json")
    step = mk_step(kind="knowledge", agent="researcher", outputs=(EV, note), tools=())
    rig = make(step)

    async def outputs(ctx):
        ev_sha, note_sha = await ctx.blobs.put_bytes(BUNDLE), await ctx.blobs.put_bytes(b"{}")
        return (OutputEntry(name="evidence_q", alias=f"{STEP_REF}/evidence_q", sha256=ev_sha, producer=handed),
                OutputEntry(name="note", alias=f"{STEP_REF}/note", sha256=note_sha, producer=handed))
    result = await rig.go(Fake(), knowledge=Runner(outputs))
    assert result.status == "succeeded", result.error
    assert [(o.name, o.producer) for o in result.outputs] == [("evidence_q", "knowledge.program"), ("note", None)]


# --- the stamp: tool-written entries -----------------------------------------------------------------------------------------


class AnyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def writer(name: str, handed: str | None):
    """A fake implementation of `name` that writes BUNDLE as the step's `evidence_q`, its entry carrying `handed`."""
    async def run(call: tools.ToolCall) -> tools.ToolOutput:
        sha = await call.ctx.blobs.put_bytes(BUNDLE)
        entry = OutputEntry(name="evidence_q", alias=f"{STEP_REF}/evidence_q", sha256=sha, producer=handed)
        return tools.ToolOutput(text="wrote evidence_q", data={"media_type": "application/json", "size": len(BUNDLE)},
                                written=(entry,))
    return tools.ToolImpl(name, AnyArgs, run)


@pytest.fixture
def impls(monkeypatch):
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    return table


@pytest.mark.parametrize(("tool", "handed", "stamped"), [
    ("evidence.write", None, "evidence.write"), ("argus.research", "knowledge.program", "argus.research"),
    ("memory.search", "evidence.write", None),                 # an implementation that set `producer` itself for another tool
])
async def test_a_tool_steps_written_entry_carries_the_tools_name_only_for_the_two_producers(make, impls, tool, handed, stamped):
    impls[tool] = writer(tool, handed)
    level = tools.declaration(tool).level
    step = mk_step(kind="tool", agent=None, tool=tool, tools=(), side_effect_max=level, outputs=(EV,))
    rig = make(step)
    result = await rig.go(Fake())
    assert result.status == "succeeded", result.error
    assert [(o.name, o.producer) for o in result.outputs] == [("evidence_q", stamped)]


@pytest.mark.parametrize(("tool", "stamped"), [("evidence.write", "evidence.write"), ("memory.search", None)])
async def test_an_agent_steps_submitted_bundle_keeps_the_stamp_of_the_entry_it_binds(make, impls, tool, stamped):
    impls[tool] = writer(tool, "evidence.write")
    step = mk_step(outputs=(EV,), tools=(*GRANTS, ToolGrant(name=tool, level=tools.declaration(tool).level)))
    rig = make(step)
    done = {"type": "submit", "outputs": [{"name": "evidence_q", "ref": f"{STEP_REF}/evidence_q"}]}
    result = await rig.go(Fake(act(("e1", tool, {})), done), egress_filter=DataPolicyFilter())
    assert result.status == "succeeded", result.error
    assert [(o.name, o.producer) for o in result.outputs] == [("evidence_q", stamped)]


async def test_an_artifact_write_of_other_bytes_under_the_name_is_not_stamped(make, impls):
    impls["evidence.write"] = writer("evidence.write", None)
    step = mk_step(outputs=(EV,), tools=(*GRANTS, ToolGrant(name="evidence.write", level="L1")))
    rig = make(step)
    relay = act(("w1", "artifact.write", {"name": "evidence_q", "media_type": "application/json", "json": {"items": []}}))
    done = {"type": "submit", "outputs": [{"name": "evidence_q", "ref": f"{STEP_REF}/evidence_q"}]}
    result = await rig.go(Fake(act(("e1", "evidence.write", {})), relay, done), egress_filter=DataPolicyFilter())
    assert result.status == "succeeded", result.error
    assert [(o.name, o.producer, o.sha256 == BUNDLE_SHA) for o in result.outputs] == [("evidence_q", None, False)]

