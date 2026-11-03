"""ReconcilerSubstrate beyond the contract suite (docs/contracts/M1.md §9.4): launch's schema check, the run lease, a run this
instance never claimed, the attempt row start_step writes, the default worker name, and the parts left to M2-4 and M3-7."""
import os
import socket

import pytest

from ds_agents.engine.substrate import Fenced, LeaseUnavailable, SchemaNotReady
from ds_agents.engine.substrate_reconciler import ReconcilerSubstrate
from ds_agents.plan.ir import GateDecision
from tests.engine.support import GATE, PAYLOAD, STEP, STEP_KEY, MemoryBlobs, Thunk, ref, spec


async def test_launch_refuses_a_database_without_the_m1_migrations(pg_empty_dsn):
    sub = ReconcilerSubstrate(pg_empty_dsn, blobs=MemoryBlobs())
    try:
        with pytest.raises(SchemaNotReady) as err:
            await sub.launch()
        assert err.value.missing == (1, 2, 3, 4, 5)
    finally:
        await sub.close()


async def test_launch_names_the_missing_versions(rh):
    await rh.sql("DELETE FROM core.schema_migrations WHERE version IN (2, 5)")
    with pytest.raises(SchemaNotReady) as err:
        await rh.instance("worker-b")
    assert err.value.missing == (2, 5)


async def test_the_run_lease_is_exclusive_until_released(rh):
    run = await rh.new_run()                                          # worker-a claims: epoch 1
    b = await rh.instance("worker-b")
    with pytest.raises(LeaseUnavailable) as err:
        await b.claim(run)
    assert err.value.run_id == run
    await rh.sub.release(run)
    assert await b.claim(run) == 2
    with pytest.raises(Fenced) as fenced:                             # a released run is one this instance no longer holds
        await rh.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
    assert (fenced.value.epoch, fenced.value.current) == (None, 2)
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": None, "current_epoch": 2, "worker": "worker-a", "at": "start_step", "call_key": None}]


async def test_a_run_this_instance_never_claimed_is_fenced(rh):
    run = await rh.new_run(claim=False)
    thunk = Thunk({"v": 1})
    with pytest.raises(Fenced) as err:
        await rh.sub.durable_call(spec(run), thunk)
    assert (err.value.epoch, err.value.current) == (None, 0)
    assert thunk.n == 0
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": None, "current_epoch": 0, "worker": "worker-a", "at": "issue", "call_key": spec(run).call_key}]


async def test_start_step_writes_a_running_attempt_with_its_step_key(rh):
    run = await rh.started_run()
    assert await rh.sql("SELECT status, step_key, substrate_ref, resource, started_at IS NOT NULL FROM core.step_attempts "
                        "WHERE run_id = %s", (run,)) == [("running", STEP_KEY, ref(run), "batch", True)]


async def test_the_journal_row_records_the_call(rh):
    run = await rh.started_run()
    s = spec(run, call_seq=2)
    await rh.sub.durable_call(s, Thunk({"v": 1}))
    assert await rh.sql("SELECT run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, epoch, "
                        "finished_at IS NOT NULL FROM core.journal WHERE call_key = %s", (s.call_key,)) == [
        (run, 1, STEP, 1, 2, "llm", "chat.answer", "L0", 1, True)]


def test_the_worker_defaults_to_worker_at_host_and_pid():
    sub = ReconcilerSubstrate("dbname=unused", blobs=MemoryBlobs())
    assert sub.worker == f"worker@{socket.gethostname()}:{os.getpid()}"


async def test_cancel_reconcile_and_gates_are_left_to_m2_4_and_m3_7():
    sub = ReconcilerSubstrate("dbname=unused", blobs=MemoryBlobs())
    with pytest.raises(NotImplementedError, match="^M2-4: "):
        await sub.cancel_step("x", "y")
    with pytest.raises(NotImplementedError, match="^M2-4: "):
        await sub.reconcile("x")
    with pytest.raises(NotImplementedError, match="^M3-7: "):
        await sub.wait_gate(GATE, 60)
    with pytest.raises(NotImplementedError, match="^M3-7: "):
        await sub.signal_gate(GATE, GateDecision(gate_id=GATE, action="approve", decided_by="owner:1", payload_sha256=PAYLOAD))
