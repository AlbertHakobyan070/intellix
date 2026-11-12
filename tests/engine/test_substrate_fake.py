"""FakeSubstrate beyond the contract suite (docs/contracts/M1.md §9.3): crash() called from inside a thunk or a hook (the issue
records nothing more), the epoch a crash starts, a gate decided once, and the read-only views."""
import asyncio

import pytest

from ds_agents.engine.substrate import SubstrateError
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.plan.ir import GateDecision
from tests.engine.support import GATE, PAYLOAD, STEP, STEP_KEY, Recorder, Thunk, ref, run_id, spec


async def started() -> tuple[FakeSubstrate, str]:
    sub, run = FakeSubstrate(), run_id()
    await sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
    return sub, run


async def test_a_crash_inside_the_thunk_loses_that_issue_and_the_next_issue_is_a_new_drivers():
    sub, run = await started()
    s = spec(run)

    async def crashing():
        sub.crash()                                # the process dies after the provider answered, before (c)
        return {"v": 1}

    task = asyncio.create_task(sub.durable_call(s, crashing))
    await asyncio.wait([task])
    assert task.cancelled()
    lost = sub.journal[s.call_key]
    assert (lost.status, lost.issue_count, lost.epoch, lost.response) == ("issued", 1, 1, None)
    assert await sub.durable_call(s, Thunk({"v": 2})) == {"v": 2}
    row = sub.journal[s.call_key]
    assert (row.status, row.issue_count, row.epoch) == ("ok", 2, 2)
    assert sub.events[-1] == ("call.reissued_uncommitted",
                              {"call_key": s.call_key, "prior_epoch": 1, "prior_issue": 1, "issue": 2})


@pytest.mark.parametrize("phase", ["issue", "reissue", "commit", "error"])
async def test_a_crash_inside_a_hook_leaves_that_phase_unrecorded(phase):
    sub, run = await started()
    s = spec(run)
    if phase == "reissue":                         # on_reissue runs only when an earlier issue was lost
        async def lost():
            sub.crash()
            return {"v": 0}

        first = asyncio.create_task(sub.durable_call(s, lost))
        await asyncio.wait([first])
        assert first.cancelled()
        assert sub.journal[s.call_key].issue_count == 1

    class Crashing(Recorder):
        async def _hook(self, conn, spec, name, *details):
            await super()._hook(conn, spec, name, *details)
            if name == phase:
                sub.crash()

    thunk = Thunk(error=ValueError("boom")) if phase == "error" else Thunk({"v": 1})
    hooks = Crashing()
    task = asyncio.create_task(sub.durable_call(s, thunk, hooks=hooks))
    await asyncio.wait([task])
    assert task.cancelled()
    assert hooks.calls[-1][0] == phase             # no hook runs after the one that crashed
    row = sub.journal.get(s.call_key)
    assert row is None if phase == "issue" else (row.status, row.response, row.error) == ("issued", None, None)
    if phase == "reissue":                         # the lost issue is as it was: no second issue, no event
        assert (row.issue_count, row.epoch) == (1, 1)
        assert all(kind != "call.reissued_uncommitted" for kind, _ in sub.events)


async def test_an_issue_lost_in_its_thunk_calls_no_further_hook():
    sub, run = await started()
    hooks = Recorder()

    async def crashing():
        sub.crash()
        return {"v": 1}

    task = asyncio.create_task(sub.durable_call(spec(run), crashing, hooks=hooks))
    await asyncio.wait([task])
    assert task.cancelled()
    assert hooks.calls == [("issue", 1, 1)]


async def test_a_durable_call_needs_a_started_attempt():
    sub = FakeSubstrate()
    with pytest.raises(SubstrateError, match="start_step"):
        await sub.durable_call(spec(run_id()), Thunk({"v": 1}))


async def test_a_gate_is_decided_once():
    sub = FakeSubstrate()
    sub.open_gate(GATE, kind="approve_l2", default_action="reject", payload_sha256=PAYLOAD)
    decision = GateDecision(gate_id=GATE, action="approve", decided_by="owner:1", payload_sha256=PAYLOAD)
    await sub.signal_gate(GATE, decision)
    assert await sub.wait_gate(GATE, 60) == decision                         # decided already: no wait
    with pytest.raises(SubstrateError, match="already decided"):
        await sub.signal_gate(GATE, decision.model_copy(update={"action": "reject"}))


async def test_the_views_are_read_only():
    sub, run = await started()
    await sub.durable_call(spec(run), Thunk({"v": 1}))
    with pytest.raises(TypeError):
        sub.journal[spec(run).call_key] = None
    sub.events.clear()
    sub.events[0][1]["resource"] = "gpu"
    assert sub.events == [("step.started", {"revision": 1, "attempt": 1, "resource": "batch"})]
    assert sub.started == (ref(run),)
