"""The RunSubstrate contract suite (docs/contracts/M1.md §9.5), cases 1-18.

Each case runs against FakeSubstrate and against the reconciler skeleton (`pg`, on a database cloned from the migrated template).
A case the skeleton cannot pass yet is xfail(strict=True, raises=NotImplementedError), so it fails loudly once M2-4 or M3-7
implements it and the marker must go. Case 8 (the fence) and the fenced parts of cases 17 and 18 exist only on the reconciler;
case 12 is about the CallSpec type and needs no substrate. Case 18 reads a new attempt's stored status on the reconciler; the fake
shows it only through StepAlreadyLive (M1-D35). Unless a case says otherwise, the runs are `running`."""
import asyncio
import hashlib
import json
import re

import pytest
from psycopg import AsyncConnection

from ds_agents.budget.pg_ledger import PgLedger
from ds_agents.engine.substrate import (
    CallInFlight,
    CallSpec,
    Fenced,
    JournalDivergence,
    RecordedCallError,
    RunNotStartable,
    StepAlreadyLive,
    StepCancelled,
)
from ds_agents.engine.substrate_reconciler import Worker
from ds_agents.plan import canonical
from ds_agents.plan.ir import GateDecision
from ds_agents.redact import scrub
from tests.engine.support import (
    GATE,
    PAYLOAD,
    STEP,
    STEP_KEY,
    HookFailed,
    Recorder,
    Thunk,
    Transient,
    ref,
    run_id,
    spec,
)

RECONCILER = pytest.param("reconciler", marks=pytest.mark.pg)
BOTH = pytest.mark.parametrize("h", ["fake", RECONCILER], indirect=True)


def xfail_on_reconciler(reason: str):
    """Both implementations, the reconciler's case a strict xfail until the named work package implements it."""
    xfail = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason=reason)
    return pytest.mark.parametrize("h", ["fake", pytest.param("reconciler", marks=[pytest.mark.pg, xfail])], indirect=True)


def request_sha(request) -> str:
    return hashlib.sha256(canonical.jcs(scrub(request))).hexdigest()


# --- 1. start_step is idempotent by id ------------------------------------------------------------------------------------------


@BOTH
async def test_1_start_step_is_idempotent_by_id(h):
    run = await h.new_run()
    first = await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
    assert first == ref(run) == f"{run}:1:{STEP}:1"
    assert await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY) == first
    assert await h.attempts(run) == [first]
    assert await h.kinds(run, "step.started") == [{"revision": 1, "attempt": 1, "resource": "batch"}]


# --- 2. a completed call is recorded and replayed -------------------------------------------------------------------------------


@BOTH
async def test_2_durable_call_runs_the_thunk_once_and_replays_the_recorded_result(h):
    run = await h.started_run()
    s = spec(run, request={"prompt": "hello", "n": 2})
    thunk = Thunk({"answer": 42, "items": [1, 2.5, "x"], "none": None})
    first = await h.sub.durable_call(s, thunk)
    second = await h.sub.durable_call(s, thunk)
    assert first == second == {"answer": 42, "items": [1, 2.5, "x"], "none": None}
    assert thunk.n == 1
    row = await h.journal(s.call_key)
    assert (row["status"], row["issue_count"], row["error"]) == ("ok", 1, None)
    assert row["request_sha256"] == request_sha(s.request)                          # jcs(scrub(request)), in the CAS
    bodies = {hashlib.sha256(body).hexdigest(): body for body in h.bodies()}
    assert json.loads(bodies[row["request_sha256"]]) == s.request
    assert json.loads(bodies[row["response_sha256"]]) == first


# --- 3. same call key, different request ----------------------------------------------------------------------------------------


@BOTH
async def test_3_a_different_request_under_the_same_call_key_diverges(h):
    run = await h.started_run()
    await h.sub.durable_call(spec(run, request={"prompt": "a"}), Thunk("A"))
    before = await h.journal(spec(run).call_key)
    other = Thunk("B")
    with pytest.raises(JournalDivergence) as err:
        await h.sub.durable_call(spec(run, request={"prompt": "b"}), other)
    assert other.n == 0
    assert (err.value.call_key, err.value.recorded, err.value.requested) == (
        spec(run).call_key, before["request_sha256"], request_sha({"prompt": "b"}))
    assert await h.journal(spec(run).call_key) == before                         # nothing written


# --- 4. a failure is recorded, then replayed as RecordedCallError ---------------------------------------------------------------


@BOTH
async def test_4_a_failure_is_re_raised_recorded_and_replayed_without_running_the_thunk(h):
    run = await h.started_run()
    failure = ValueError("bad input")
    with pytest.raises(ValueError) as raised:
        await h.sub.durable_call(spec(run), Thunk(error=failure))
    assert raised.value is failure
    row = await h.journal(spec(run).call_key)
    assert (row["status"], row["issue_count"], row["response_sha256"]) == ("error", 1, None)
    assert row["error"] == {"type": "ValueError", "message": "bad input"}
    again = Thunk("never")
    with pytest.raises(RecordedCallError) as err:
        await h.sub.durable_call(spec(run), again)
    assert again.n == 0
    assert (err.value.call_key, err.value.error) == (spec(run).call_key, {"type": "ValueError", "message": "bad input"})


@BOTH
async def test_4_a_recorded_error_message_is_cut_to_500_characters(h):
    run = await h.started_run()
    with pytest.raises(RuntimeError):
        await h.sub.durable_call(spec(run), Thunk(error=RuntimeError("x" * 600)))
    assert (await h.journal(spec(run).call_key))["error"] == {"type": "RuntimeError", "message": "x" * 500}


@BOTH
async def test_4_a_nul_and_a_lone_surrogate_are_recorded_as_replacement_characters(h):          # M1-D41: jsonb refuses both
    run = await h.started_run()
    with pytest.raises(ValueError):
        await h.sub.durable_call(spec(run), Thunk(error=ValueError("a\x00b\ud800c")))
    expected = {"type": "ValueError", "message": "a�b�c"}
    assert (await h.journal(spec(run).call_key))["error"] == expected
    with pytest.raises(RecordedCallError) as err:
        await h.sub.durable_call(spec(run), Thunk("never"))
    assert err.value.error == expected


# --- 5. a retryable failure is issued again, silently ---------------------------------------------------------------------------


@BOTH
async def test_5_a_retryable_failure_is_issued_again_as_issue_2_without_the_event(h):
    run = await h.started_run()
    s = spec(run, retryable=(Transient,))
    with pytest.raises(Transient):
        await h.sub.durable_call(s, Thunk(error=Transient("every engine at quota")))
    row = await h.journal(s.call_key)
    assert (row["status"], row["issue_count"]) == ("retryable", 1)
    assert row["error"] == {"type": "Transient", "message": "every engine at quota"}
    retry = Thunk({"ok": True})
    assert await h.sub.durable_call(s, retry) == {"ok": True}
    assert retry.n == 1
    row = await h.journal(s.call_key)
    assert (row["status"], row["issue_count"], row["error"]) == ("ok", 2, None)
    assert await h.kinds(run, "call.reissued_uncommitted") == []


# --- 6. a lost issue is re-issued with the event --------------------------------------------------------------------------------


@BOTH
async def test_6_an_issue_lost_between_b_and_c_is_re_issued_as_issue_2_with_the_event(h):
    run = await h.started_run()
    s, hooks = spec(run), Recorder()
    hanging = Thunk({"never": True}, hold=True)
    task = asyncio.create_task(h.sub.durable_call(s, hanging, hooks=hooks))
    await hanging.started.wait()
    await h.lose(task, run)               # fake: crash(); reconciler: the task cancelled in the thunk, a new instance claims
    lost = await h.journal(s.call_key)
    assert (lost["status"], lost["issue_count"], lost["epoch"], lost["response_sha256"]) == ("issued", 1, 1, None)
    again = Thunk({"v": 2})
    assert await h.sub.durable_call(s, again, hooks=hooks) == {"v": 2}
    assert again.n == 1
    row = await h.journal(s.call_key)
    assert (row["status"], row["issue_count"], row["epoch"]) == ("ok", 2, 2)
    assert await h.kinds(run, "call.reissued_uncommitted") == [
        {"call_key": s.call_key, "prior_epoch": 1, "prior_issue": 1, "issue": 2}]
    assert hooks.calls == [("issue", 1, 1), ("reissue", 1, 1, True), ("issue", 1, 2), ("commit", 1, 2, {"v": 2})]


# --- 7. hooks -------------------------------------------------------------------------------------------------------------------


@BOTH
async def test_7_hooks_run_in_their_phases_on_the_phase_connection(h):
    run = await h.started_run()
    hooks = Recorder()
    ok, failing, retried = spec(run, call_seq=1), spec(run, call_seq=2), spec(run, call_seq=3, retryable=(Transient,))
    await h.sub.durable_call(ok, Thunk({"v": 1}), hooks=hooks)
    with pytest.raises(ValueError):
        await h.sub.durable_call(failing, Thunk(error=ValueError("x")), hooks=hooks)
    with pytest.raises(Transient):
        await h.sub.durable_call(retried, Thunk(error=Transient("q")), hooks=hooks)
    await h.sub.durable_call(retried, Thunk({"v": 3}), hooks=hooks)
    expected = [("issue", 1, 1), ("commit", 1, 1, {"v": 1}),
                ("issue", 2, 1), ("error", 2, 1, "ValueError"),
                ("issue", 3, 1), ("error", 3, 1, "Transient"),
                ("reissue", 3, 1, False), ("issue", 3, 2), ("commit", 3, 2, {"v": 3})]
    assert hooks.calls == expected
    await h.sub.durable_call(ok, Thunk({"v": 1}), hooks=hooks)                    # a replay calls no hook
    with pytest.raises(RecordedCallError):
        await h.sub.durable_call(failing, Thunk("never"), hooks=hooks)
    assert hooks.calls == expected
    if h.kind == "fake":
        assert all(conn is None for conn in hooks.conns)
    else:                                         # each hook's write committed with its phase
        assert all(isinstance(conn, AsyncConnection) for conn in hooks.conns)
        assert [d["hook"] for d in await h.kinds(run, "step.progress")] == [call[0] for call in expected]


@BOTH
@pytest.mark.parametrize("phase", ["issue", "commit", "error"])
async def test_7_a_raising_hook_rolls_its_phase_back(h, phase):
    run = await h.started_run()
    s, hooks = spec(run), Recorder(fail=phase)
    thunk = Thunk(error=ValueError("boom")) if phase == "error" else Thunk({"v": 1})
    with pytest.raises(HookFailed):
        await h.sub.durable_call(s, thunk, hooks=hooks)
    row = await h.journal(s.call_key)
    if phase == "issue":
        assert row is None and thunk.n == 0
    else:
        assert thunk.n == 1
        assert (row["status"], row["response_sha256"], row["error"]) == ("issued", None, None)
    committed = [] if phase == "issue" or h.kind == "fake" else [{"hook": "issue"}]   # the failing hook's write rolled back
    assert await h.kinds(run, "step.progress") == committed


# --- 8. the fence (reconciler) --------------------------------------------------------------------------------------------------


async def test_8_a_deposed_driver_is_fenced_at_a_without_running_the_thunk(rh):
    run = await rh.started_run()
    deposed = rh.sub
    await rh.terminate_leases()                   # A's lease connection is terminated
    b = await rh.instance("worker-b")
    assert await b.claim(run) == 2
    thunk = Thunk({"v": 1})
    with pytest.raises(Fenced) as err:
        await deposed.durable_call(spec(run), thunk)
    assert (err.value.run_id, err.value.epoch, err.value.current) == (run, 1, 2)
    assert thunk.n == 0
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": 1, "current_epoch": 2, "worker": "worker-a", "at": "issue", "call_key": spec(run).call_key}]
    assert await rh.journal(spec(run).call_key) is None


@pytest.mark.parametrize(("outcome", "at"), [("result", "commit"), ("error", "error")])
async def test_8_a_driver_deposed_during_its_call_is_fenced_at_c(rh, outcome, at):
    run = await rh.started_run()
    s, deposed = spec(run), rh.sub
    held = Thunk({"v": 1}, hold=True) if outcome == "result" else Thunk(error=ValueError("late"), hold=True)
    call = asyncio.create_task(deposed.durable_call(s, held))
    await held.started.wait()                     # A passed (a); its thunk is in flight
    await rh.terminate_leases()
    b = await rh.instance("worker-b")
    assert await b.claim(run) == 2
    held.release.set()
    with pytest.raises(Fenced) as err:
        await call
    assert (err.value.epoch, err.value.current) == (1, 2)
    assert held.n == 1
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": 1, "current_epoch": 2, "worker": "worker-a", "at": at, "call_key": s.call_key}]
    row = await rh.journal(s.call_key)
    assert (row["status"], row["epoch"], row["response_sha256"], row["error"]) == ("issued", 1, None, None)


# --- 9. a cancelled attempt -----------------------------------------------------------------------------------------------------


@BOTH
async def test_9_a_cancelled_attempt_refuses_a_call_at_a(h):
    run = await h.started_run()
    await h.sub.cancel_step(ref(run), "owner")
    thunk = Thunk({"v": 1})
    with pytest.raises(StepCancelled) as err:
        await h.sub.durable_call(spec(run), thunk)
    assert err.value.substrate_ref == ref(run)
    assert thunk.n == 0
    assert await h.journal(spec(run).call_key) is None


@BOTH
async def test_9_a_call_that_completes_after_its_attempt_was_cancelled_stays_recorded(h):
    run = await h.started_run()

    async def cancelled_in_flight():
        await h.sub.cancel_step(ref(run), "owner")
        return {"v": 1}

    with pytest.raises(StepCancelled):
        await h.sub.durable_call(spec(run), cancelled_in_flight)
    assert (await h.journal(spec(run).call_key))["status"] == "ok"


# --- 10. gates ------------------------------------------------------------------------------------------------------------------


@xfail_on_reconciler("M3-7 implements gates")
async def test_10_signal_gate_releases_wait_gate_with_the_decision(h):
    h.open_gate(kind="approve_l2", default_action="reject", payload_sha256=PAYLOAD)
    waiting = asyncio.create_task(h.sub.wait_gate(GATE, 3600))
    await asyncio.sleep(0)
    assert not waiting.done(), waiting.result()   # result() re-raises what ended the wait (the reconciler: M3-7)
    decision = GateDecision(gate_id=GATE, action="approve", decided_by="owner:1", payload_sha256=PAYLOAD)
    await h.sub.signal_gate(GATE, decision)
    assert await waiting == decision


@xfail_on_reconciler("M3-7 implements gates")
@pytest.mark.parametrize(("default_action", "default_option", "action"), [
    ("reject", None, "reject"), ("approve", None, "approve"), ("choose_default", "holm", "choose")])
async def test_10_a_gate_that_times_out_returns_its_default(h, default_action, default_option, action):
    h.open_gate(kind="method_choice", default_action=default_action, payload_sha256=PAYLOAD, default_option=default_option)
    h.pass_time()
    decision = await h.sub.wait_gate(GATE, 3600)
    assert decision == GateDecision(gate_id=GATE, action=action, decided_by="timeout", payload_sha256=PAYLOAD,
                                    option=default_option)
    assert h.slept == [3600]


# --- 11. reconcile --------------------------------------------------------------------------------------------------------------


@BOTH
async def test_11_reconcile_is_accepted(h):
    run = await h.new_run()
    if h.kind == "fake":
        await h.sub.reconcile(run)
        assert h.sub.reconciled == (run,)
        return
    worker = Worker(h.sub, program=None, ledger=PgLedger())     # attached, not run: reconcile only kicks it (M2b-D3)
    assert await h.sub.reconcile(run) is None
    assert worker.kicks == [(run, None)]


# --- 12. no L3 or L4 effect -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["L3", "L4"])
def test_12_a_call_spec_with_an_l3_or_l4_effect_does_not_validate(level):
    with pytest.raises(ValueError, match="outbox"):
        spec(run_id(), side_effect=level)


def test_12_a_call_spec_validates_its_kind_and_key_and_names_its_call_key():
    for level in ("L0", "L1", "L2"):
        assert spec(run_id(), side_effect=level).side_effect == level
    s = spec(run_id(), call_seq=3)
    assert s.call_key == canonical.call_key(run_id=run_id(), step_key=STEP_KEY, attempt=1, call_seq=3)
    with pytest.raises(ValueError):
        spec(run_id(), kind="email")
    with pytest.raises(ValueError):
        spec(run_id(), call_seq=0)
    with pytest.raises(ValueError):
        spec("run_not-a-ulid")
    with pytest.raises(ValueError):
        CallSpec(run_id=run_id(), revision=1, step_id=STEP, attempt=1, call_seq=1, step_key="short", kind="tool",
                 name="web.fetch", side_effect="L2", request={})


# --- 13. secrets ----------------------------------------------------------------------------------------------------------------


@BOTH
async def test_13_a_secret_from_the_environment_is_stored_as_its_marker(h, monkeypatch):
    monkeypatch.setenv("M17_PROVIDER_KEY", "s3cr3t-0001-alpha")
    run = await h.started_run()
    s = spec(run, request={"prompt": "use s3cr3t-0001-alpha", "n": 1})
    result = await h.sub.durable_call(s, Thunk({"echo": "got s3cr3t-0001-alpha"}))
    assert result == {"echo": "got [redacted:M17_PROVIDER_KEY]"}           # the caller gets what was recorded
    failing = spec(run, call_seq=2)
    with pytest.raises(RuntimeError):
        await h.sub.durable_call(failing, Thunk(error=RuntimeError("rejected key s3cr3t-0001-alpha")))
    assert (await h.journal(failing.call_key))["error"] == {
        "type": "RuntimeError", "message": "rejected key [redacted:M17_PROVIDER_KEY]"}
    bodies = h.bodies()
    assert not any(b"s3cr3t-0001-alpha" in body for body in bodies)
    assert sum(b"[redacted:M17_PROVIDER_KEY]" in body for body in bodies) == 2     # the request and the response
    recorded = (await h.journal(s.call_key))["request_sha256"]
    monkeypatch.setenv("M17_PROVIDER_KEY", "s3cr3t-0002-bravo")                   # the key is rotated
    rotated = spec(run, request={"prompt": "use s3cr3t-0002-bravo", "n": 1})
    assert request_sha(rotated.request) == recorded
    again = Thunk("never")
    assert await h.sub.durable_call(rotated, again) == result                     # same hash: no divergence, the recorded result
    assert again.n == 0


# --- 14. one live attempt per step ----------------------------------------------------------------------------------------------


@BOTH
async def test_14_a_second_live_attempt_of_a_step_raises_step_already_live(h):
    run = await h.started_run()
    with pytest.raises(StepAlreadyLive) as err:
        await h.sub.start_step(run, 1, STEP, 2, "batch", STEP_KEY)
    assert (err.value.run_id, err.value.step_id) == (run, STEP)
    assert await h.attempts(run) == [ref(run)]
    assert len(await h.kinds(run, "step.started")) == 1


# --- 15, 16. call keys are per run (ADR-0011) -----------------------------------------------------------------------------------


@BOTH
async def test_15_two_runs_of_one_plan_never_share_a_journal_row(h):
    first, second = await h.started_run(1), await h.started_run(2)
    a, b = spec(first), spec(second)                                 # the same step key, attempt and call_seq
    assert a.call_key != b.call_key
    ta, tb = Thunk({"run": 1}), Thunk({"run": 2})
    assert await h.sub.durable_call(a, ta) == {"run": 1}
    assert await h.sub.durable_call(b, tb) == {"run": 2}
    assert (ta.n, tb.n) == (1, 1)
    assert await h.journal_count() == 2


@BOTH
async def test_16_a_fork_re_runs_a_step_its_parent_failed(h):
    parent, fork = await h.started_run(1), await h.started_run(2)
    with pytest.raises(ValueError):
        await h.sub.durable_call(spec(parent), Thunk(error=ValueError("parent failed")))
    rerun = Thunk({"fixed": True})
    assert await h.sub.durable_call(spec(fork), rerun) == {"fixed": True}
    assert rerun.n == 1
    assert (await h.journal(spec(parent).call_key))["status"] == "error"
    assert (await h.journal(spec(fork).call_key))["status"] == "ok"


# --- 17. a run that cannot start ------------------------------------------------------------------------------------------------

NOT_STARTABLE = [("cancelled", True), ("draining", False), ("paused", False), ("created", False), ("running", True)]


@BOTH
@pytest.mark.parametrize(("status", "drain"), NOT_STARTABLE)
async def test_17_a_run_that_cannot_start_refuses_a_new_attempt(h, status, drain):
    run = await h.new_run()
    await h.set_run(run, status, drain)
    with pytest.raises(RunNotStartable) as err:
        await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
    assert (err.value.run_id, err.value.status) == (run, status)
    assert await h.attempts(run) == []
    assert await h.kinds(run, "step.started") == []


@BOTH
async def test_17_an_attempt_started_while_running_is_returned_after_the_run_drains(h):
    run = await h.started_run()
    await h.set_run(run, "draining")
    assert await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY) == ref(run)
    assert len(await h.kinds(run, "step.started")) == 1


async def test_17_a_fenced_instance_gets_fenced_not_run_not_startable(rh):
    run = await rh.new_run()
    await rh.set_run(run, "cancelled", True)
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (run,))     # another claimant
    with pytest.raises(Fenced):
        await rh.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY)
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": 1, "current_epoch": 2, "worker": "worker-a", "at": "start_step", "call_key": None}]
    assert await rh.attempts(run) == []


# --- 18. a new attempt's status (M1-D35) ----------------------------------------------------------------------------------------


async def stored_statuses(rh, run: str) -> list[str]:
    """The run's attempt statuses as core.step_attempts holds them, in attempt order (the reconciler's harness only)."""
    return [s for (s,) in await rh.sql("SELECT status FROM core.step_attempts WHERE run_id = %s ORDER BY attempt", (run,))]


@BOTH
@pytest.mark.parametrize("first", ["waiting_gate", "running"])
async def test_18_a_new_attempt_takes_the_status_and_a_repeat_with_either_status_writes_nothing(h, first):
    run = await h.new_run()
    started = await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY, status=first)
    assert started == ref(run)
    for again in ("running", "waiting_gate"):
        assert await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY, status=again) == started
    assert await h.attempts(run) == [started]
    assert await h.kinds(run, "step.started") == [{"revision": 1, "attempt": 1, "resource": "batch"}]
    if h.kind == "reconciler":                    # the row keeps its own status
        assert await stored_statuses(h, run) == [first]


@BOTH
@pytest.mark.parametrize(("first", "second"), [
    ("waiting_gate", "running"), ("running", "waiting_gate"), ("waiting_gate", "waiting_gate")])
async def test_18_a_second_live_attempt_raises_step_already_live_with_either_status(h, first, second):
    run = await h.new_run()
    await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY, status=first)
    with pytest.raises(StepAlreadyLive) as err:
        await h.sub.start_step(run, 1, STEP, 2, "batch", STEP_KEY, status=second)
    assert (err.value.run_id, err.value.step_id) == (run, STEP)
    assert await h.attempts(run) == [ref(run)]
    assert len(await h.kinds(run, "step.started")) == 1
    if h.kind == "reconciler":
        assert await stored_statuses(h, run) == [first]


@BOTH
@pytest.mark.parametrize(("run_status", "drain"), NOT_STARTABLE)
async def test_18_a_run_that_cannot_start_refuses_a_waiting_gate_attempt(h, run_status, drain):
    run = await h.new_run()
    await h.set_run(run, run_status, drain)
    with pytest.raises(RunNotStartable) as err:
        await h.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY, status="waiting_gate")
    assert (err.value.run_id, err.value.status) == (run, run_status)
    assert await h.attempts(run) == []
    assert await h.kinds(run, "step.started") == []


async def test_18_a_fenced_instance_gets_fenced_for_a_waiting_gate_attempt(rh):
    run = await rh.new_run()
    await rh.set_run(run, "cancelled", True)
    await rh.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (run,))     # another claimant
    with pytest.raises(Fenced):
        await rh.sub.start_step(run, 1, STEP, 1, "batch", STEP_KEY, status="waiting_gate")
    assert await rh.kinds(run, "run.fenced") == [
        {"epoch": 1, "current_epoch": 2, "worker": "worker-a", "at": "start_step", "call_key": None}]
    assert await rh.attempts(run) == []


@BOTH
@pytest.mark.parametrize("status", ["succeeded", "ready", ""])
async def test_18_a_status_outside_the_two_raises_value_error_before_anything_is_read(h, status):
    run = await h.started_run()                   # attempt 1 exists
    if h.kind == "reconciler":                    # and the instance is fenced: a check inside the transaction appends run.fenced
        await h.sql("UPDATE core.runs SET driver_epoch = driver_epoch + 1 WHERE id = %s", (run,))
    for attempt in (1, 2):                        # the attempt that exists (its ref is not returned) and a new one
        with pytest.raises(ValueError, match=re.escape(f"{status!r} is not one of ('running', 'waiting_gate')")):
            await h.sub.start_step(run, 1, STEP, attempt, "batch", STEP_KEY, status=status)
    assert await h.attempts(run) == [ref(run)]    # no row
    assert [k for k, _ in await h.events(run) if k != "run.claimed"] == ["step.started"]   # no step.started, no run.fenced


# --- §9.2: one issue at a time --------------------------------------------------------------------------------------------------


@BOTH
async def test_a_call_key_in_flight_in_this_process_cannot_be_issued_again(h):
    run = await h.started_run()
    held = Thunk({"v": 1}, hold=True)
    first = asyncio.create_task(h.sub.durable_call(spec(run), held))
    await held.started.wait()
    second = Thunk({"v": 2})
    with pytest.raises(CallInFlight) as err:
        await h.sub.durable_call(spec(run), second)
    assert err.value.call_key == spec(run).call_key
    assert second.n == 0
    held.release.set()
    assert await first == {"v": 1}
