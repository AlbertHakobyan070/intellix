"""Hermetic unit tests of the reconciler kernel: the pure parts, then ADR-0001 items 1-10 one by one on MemStore with
in-process workers (no Postgres, no network)."""
import asyncio
import time
from decimal import Decimal

import pytest
from harness.fakes import call_key
from harness.plan import CallSpec, EffectSpec, GateSpec, Plan, StepSpec, load_plan
from proto_reconciler import kernel
from proto_reconciler.kernel import (
    SLOTS,
    USD,
    Actions,
    DriveId,
    Fenced,
    LeaseLost,
    StepRow,
    affected,
    call_digest,
    effect_digest,
    gate_digest,
    resource_class,
    schedule,
)
from proto_reconciler.tests.rc_fakes import MemWorld


def _rows(plan, **status):
    return {s.id: StepRow(1, 1, status.get(s.id, "pending")) for s in plan.steps}


def _call(kind="tool", s=0.0, external=False):
    return CallSpec(kind=kind, latency_s=s, external=external)


def _plan(*steps, timeout=30):
    return Plan(plan_id="t", gate_timeout_s=timeout, steps=list(steps))


# ---- pure parts
def test_schedule_starts_a_dependent_as_soon_as_its_inputs_exist():
    plan = load_plan()
    acts = schedule(plan, _rows(plan, s1="done", s2="running"), {"s2"})
    assert [s.step_id for s in acts.start] == ["s3"] and acts.terminal is None   # s3 does not wait for s2 (c1)


def test_schedule_a_waiting_gate_blocks_only_its_branch():
    plan = load_plan()
    rows = _rows(plan, s1="done", s2="done", s3="done", s4="running")
    assert [s.step_id for s in schedule(plan, rows, {"s4"}).start] == ["s5"]   # c2


def test_schedule_resumes_a_crashed_attempt_and_never_doubles_a_local_task():
    plan = load_plan()
    rows = _rows(plan, s1="running", s2="running")
    assert {s.step_id for s in schedule(plan, rows, set()).start} == {"s1", "s2"}
    assert schedule(plan, rows, {"s1", "s2"}).start == ()   # a superseded task first stops at its boundary
    assert [(s.step_id, s.revision) for s in schedule(plan, {**rows, "s1": StepRow(2, 1, "pending")}, {"s2"}).start] \
        == [("s1", 2)]


def test_schedule_terminal_statuses():
    plan = load_plan()
    assert schedule(plan, _rows(plan, **{s.id: "done" for s in plan.steps}), set()) == Actions(terminal="succeeded")
    rejected = _rows(plan, s1="done", s2="done", s3="done", s4="rejected", s5="done")
    assert schedule(plan, rejected, set()) == Actions(terminal="cancelled")   # s6, s7 blocked behind the gate
    failed = _rows(plan, s1="failed", s2="done", s4="done")
    assert schedule(plan, failed, set()) == Actions(terminal="failed")
    assert schedule(plan, rejected, {"s5"}).terminal is None                  # something still runs


def test_affected_is_changed_steps_plus_downstream():
    plan = load_plan()
    new = plan.model_copy(update={"steps": [s.model_copy(update={"calls": s.calls[:1]}) if s.id == "s5" else s
                                            for s in plan.steps]})
    assert affected(plan, new) == ["s5", "s6", "s7"] and affected(plan, plan) == []


def test_affected_reaches_every_dependent_when_steps_are_listed_before_their_needs():
    c, b = StepSpec(id="c", name="c", needs=["b"], calls=[_call()]), StepSpec(id="b", name="b", needs=["a"], calls=[_call()])
    old = _plan(c, b, StepSpec(id="a", name="a", needs=[], calls=[_call()]))   # Plan accepts this order (no cycle)
    new = _plan(c, b, StepSpec(id="a", name="a", needs=[], calls=[_call("llm")]))
    assert affected(old, new) == ["c", "b", "a"]


def test_resource_classes_and_capacities():
    plan = load_plan()
    assert {s.id: resource_class(s) for s in plan.steps} == {"s1": "batch", "s2": "argus", "s3": "batch", "s4": None,
                                                             "s5": "batch", "s6": "batch", "s7": "batch"}
    assert SLOTS == {"interactive": 1, "batch": 3, "gpu": 1, "argus": 1}


def test_journal_digest_covers_inputs_and_the_call_spec():
    a = call_digest({"s1": "x"}, _call("llm"))
    assert a != call_digest({"s1": "y"}, _call("llm")) and a != call_digest({"s1": "x"}, _call("tool"))
    assert a == call_digest({"s1": "x"}, _call("llm")) and USD == {"llm": Decimal("0.010000"), "tool": Decimal("0.001000")}
    assert gate_digest("s4", "approve") != gate_digest("s4", "reject") and len(effect_digest("k")) == 64


# ---- on MemStore with in-process workers
@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("RECONCILER_PROBE_S", raising=False)
    w = MemWorld(tmp_path, scale=1.0)
    yield w
    w.close()


def _until(pred, what, limit=10.0):
    end = time.monotonic() + limit
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.005)


def _kinds(world, run_id, kind):
    return [e for e in world.store.events(run_id) if e["kind"] == kind]


def test_drive_identity_is_worker_at_host_pid_epoch_and_claims_bump_the_epoch(world):
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=0.01)])))
    w = world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "success")
    _until(lambda: world.rec.snapshot("r").drives[0].ended_at, "the drive span to end")   # it ends after the finish
    (span,) = world.rec.snapshot("r").drives
    name, rest = span.worker_id.split("@")
    assert name == w.worker_id and rest.endswith(":1") and rest.count(":") == 2 and span.ended_at is not None
    assert [e["detail"]["epoch"] for e in _kinds(world, "r", "run.claimed")] == [1]


def test_an_ok_journal_row_comes_back_without_a_call_or_a_charge(world):
    plan = _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm", 5.0)]))
    world.adapter.submit("r", plan)
    world.store.journal[(call_key("r", "a", 1), call_digest({}, plan.step("a").calls[0]))] = {
        "run_id": "r", "state": "ok", "epoch": 0, "response": {"paid": True}}
    world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "success")
    rows = world.rec.snapshot("r")
    assert rows.calls == [] and rows.ledger == [] and b'"paid":true' in (world.rec.art_dir / "r" / "a.json").read_bytes()


def test_an_issued_row_is_reissued_with_the_named_degradation_and_charged_once(world):
    plan = _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm", 0.01)]))
    world.adapter.submit("r", plan)
    key = call_key("r", "a", 1)
    world.store.journal[(key, call_digest({}, plan.step("a").calls[0]))] = {
        "run_id": "r", "state": "issued", "epoch": 7, "response": None}   # a crash between phases (b) and (c)
    world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "success")
    (ev,) = _kinds(world, "r", "call.reissued_uncommitted")
    assert ev["detail"]["call_key"] == key and ev["detail"]["prior_epoch"] == 7
    assert [x.call_key for x in world.rec.snapshot("r").ledger] == [key]


def _at_the_first_call(world, monkeypatch, act):
    """act(run_id, ident) once, on the worker's thread as the first call is recorded and before its latency: what a
    successor or the runner commits while the call is in the air. No stall of the test thread or the worker's can let the
    call's commit or the attempt's next boundary go first. Returns [act's result] once it ran."""
    record_call, done = world.rec.record_call, []

    def recorded(run_id, key, step_id, seq, ident):
        record_call(run_id, key, step_id, seq, ident)
        if not done:
            done.append(act(run_id, ident))

    monkeypatch.setattr(world.rec, "record_call", recorded)
    return done


def _take_over_as_the_call_goes_out(world, monkeypatch):
    def take_over(run_id, ident):
        with world.store.lock:   # what a successor's claim does once the lease is gone
            world.store.runs[run_id]["epoch"] += 1
        world.store.terminate_lease(ident.split("@", 1)[0])   # ... and the session that held the lease

    _at_the_first_call(world, monkeypatch, take_over)


def test_a_deposed_driver_is_fenced_at_its_commit_and_charges_nothing(world, monkeypatch):
    """The epoch moves on while the call is in the air (a takeover): phase (c) raises Fenced plus run.fenced."""
    monkeypatch.setenv("RECONCILER_PROBE_S", "3600")   # the commit, not the probe, is what meets the new epoch
    _take_over_as_the_call_goes_out(world, monkeypatch)
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm", 0.6)])))
    w = world.spawn()
    _until(lambda: w.poll() is not None, "the deposed worker to exit")
    assert w.rc == 70
    (fenced,) = _kinds(world, "r", "run.fenced")
    assert fenced["detail"]["op"] == "call_commit" and world.rec.snapshot("r").ledger == []
    assert next(iter(world.store.journal.values()))["state"] == "issued"


def test_a_late_listen_start_cannot_wake_a_deposed_driver_before_its_commit_is_fenced(world, monkeypatch):
    """Live, LISTEN is up only after an async connect, and its first '*' pokes every driver. A worker that claimed before
    that could be woken after a takeover: its driver re-loads, stops at `load`, and its commit never meets the fence. A
    worker claims only once LISTEN is up, so the deposed driver's next act is still its commit, fenced."""
    monkeypatch.setenv("RECONCILER_PROBE_S", "3600")
    listen = world.store.listen_as

    async def slow_listen(sess, on_notify):   # store.PgStore.listen: connect and LISTEN, only then '*'
        await asyncio.sleep(0.3)
        await listen(sess, on_notify)

    monkeypatch.setattr(world.store, "listen_as", slow_listen)
    _take_over_as_the_call_goes_out(world, monkeypatch)
    # the call outlasts the late LISTEN by 1.2 s, so a wake by its '*' cannot hide behind a shorter worker stall
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm", 1.5)])))
    w = world.spawn()
    _until(lambda: w.poll() is not None, "the deposed worker to exit")
    assert w.rc == 70 and [e["detail"]["op"] for e in _kinds(world, "r", "run.fenced")] == ["call_commit"]


def test_gate_deadline_is_durable_on_the_database_clock_and_the_default_applies(world):
    gate = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    plan = _plan(StepSpec(id="g", name="g", needs=[], gate=gate), StepSpec(id="b", name="b", needs=["g"], calls=[_call()]),
                 timeout=3600)
    world.adapter.submit("r", plan)
    w1 = world.spawn("gate.waiting:1")
    assert w1.wait(10) == -9
    deadline = world.store.gates[("r", "g", 1)]["deadline_at"]
    world.clock.advance(3600)          # the whole timeout passes while no worker is alive
    world.spawn()
    _until(lambda: world.adapter.status("r") == "cancelled", "the timeout to reject the gate")
    assert world.adapter.gate_outcome("r", "g") == ("reject", "timeout")
    assert world.store.gates[("r", "g", 1)]["deadline_at"] == deadline   # recomputed from the row, not restarted
    events = [e.event for e in world.rec.snapshot("r").events]
    assert events.count("gate_waiting") == 1 and events.count("gate_resolved") == 1 and "started" not in events


def test_a_database_clock_jump_without_a_notify_still_ends_the_gate_wait(world, monkeypatch):
    monkeypatch.setattr(kernel, "GATE_RECHECK_S", 0.05)
    gate = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    world.adapter.submit("r", _plan(StepSpec(id="g", name="g", needs=[], gate=gate), timeout=3600))
    world.spawn()
    _until(lambda: world.store.gates.get(("r", "g", 1), {}).get("announced"), "the gate to wait")
    world.clock.offset += 3600   # the database clock passes deadline_at and nothing is notified
    _until(lambda: world.adapter.status("r") == "cancelled", "the gate to time out", limit=5)
    assert world.adapter.gate_outcome("r", "g") == ("reject", "timeout")


def test_an_owner_decision_before_the_deadline_wins_and_after_it_loses(world):
    gate = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    plan = _plan(StepSpec(id="g", name="g", needs=[], gate=gate), timeout=3600)
    world.adapter.submit("r", plan)
    world.spawn()
    _until(lambda: world.adapter.status("r") == "waiting", "the gate")
    world.adapter.decide_gate("r", "g", "approve")
    _until(lambda: world.adapter.status("r") == "succeeded", "approval")
    assert world.adapter.gate_outcome("r", "g") == ("approve", "owner")
    with pytest.raises(ValueError, match="resolved"):
        world.adapter.decide_gate("r", "g", "reject")                    # no silent no-op on a closed gate


def test_a_decision_after_the_deadline_is_refused_and_the_default_applies(world):
    gate = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    world.adapter.submit("r", _plan(StepSpec(id="g", name="g", needs=[], gate=gate), timeout=3600))
    assert world.spawn("gate.waiting:1").wait(10) == -9   # the gate waits with no live worker
    world.clock.advance(3601)                              # and its deadline passes
    with pytest.raises(ValueError, match="deadline"):
        world.adapter.decide_gate("r", "g", "approve")     # no silent no-op: this approval could never count
    world.spawn()
    _until(lambda: world.adapter.status("r") == "cancelled", "the default to apply")
    assert world.adapter.gate_outcome("r", "g") == ("reject", "timeout")


def test_a_timely_decision_committed_after_the_drivers_last_read_still_wins(world, monkeypatch):
    gate = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    world.adapter.submit("r", _plan(StepSpec(id="g", name="g", needs=[], gate=gate),
                                    StepSpec(id="b", name="b", needs=["g"], calls=[_call()]), timeout=1))
    real = world.store.gate_resolve

    def gate_resolve(d, step_id, revision, decision, reason):   # the driver saw a timeout; an in-time approval lands now
        g = world.store.gates[(d.run_id, step_id, revision)]
        world.store.decisions[(d.run_id, step_id, revision)] = {"decision": "approve", "at": g["deadline_at"]}
        return real(d, step_id, revision, decision, reason)

    monkeypatch.setattr(world.store, "gate_resolve", gate_resolve)
    world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "the owner's approval to win")
    assert world.adapter.gate_outcome("r", "g") == ("approve", "owner")


def test_an_interrupted_in_flight_effect_becomes_unknown_and_is_never_retried(world):
    plan = _plan(StepSpec(id="e", name="e", needs=[], effect=EffectSpec(kind="outbox", level="L3",
                                                                        effect_key="publish:{run_id}")))
    world.adapter.submit("r", plan)
    world.store.outbox["publish:r"] = {"run_id": "r", "step_id": "e", "state": "in_flight", "epoch": 3}
    world.spawn()
    _until(lambda: world.adapter.status("r") == "failed", "the run to fail on the unknown effect")
    assert world.rec.snapshot("r").effects == [] and world.store.outbox["publish:r"]["state"] == "unknown"
    assert [e["detail"]["effect_key"] for e in _kinds(world, "r", "outbox.unknown")] == ["publish:r"]
    assert _kinds(world, "r", "step.failed")[0]["detail"]["step"] == "e"


def test_an_effect_applied_while_a_replan_lands_is_recorded_done_and_never_applied_again(world, monkeypatch):
    eff = EffectSpec(kind="outbox", level="L3", effect_key="publish:{run_id}")

    def plan(kind):
        return _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(kind)]),
                     StepSpec(id="e", name="e", needs=["a"], effect=eff))

    world.adapter.submit("r", plan("tool"))
    real, raced = world.rec.effect, []

    def effect(*a, **k):   # the external write happens; meanwhile the owner replans a, so a and e restart
        real(*a, **k)
        if not raced:
            raced.append(world.adapter.replan("r", plan("llm")))

    monkeypatch.setattr(world.rec, "effect", effect)
    world.spawn()
    _until(lambda: raced and world.adapter.status("r") == "succeeded", "revision 2 to succeed")
    assert len(world.rec.snapshot("r").effects) == 1 and world.store.outbox["publish:r"]["state"] == "done"
    assert not _kinds(world, "r", "outbox.unknown") and not _kinds(world, "r", "step.failed")


def test_an_effect_already_done_is_not_applied_again(world):
    plan = _plan(StepSpec(id="e", name="e", needs=[], effect=EffectSpec(kind="outbox", level="L3", effect_key="k")))
    world.adapter.submit("r", plan)
    world.store.outbox["k"] = {"run_id": "r", "step_id": "e", "state": "done", "epoch": 1}
    world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "success")
    assert world.rec.snapshot("r").effects == []


def test_a_cancelled_run_stops_at_the_next_call_boundary(world, monkeypatch):
    plan = _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=0.3), _call(s=0.3), _call(s=0.3)]))
    world.adapter.submit("r", plan)
    cancelled = _at_the_first_call(world, monkeypatch, lambda run_id, ident: world.adapter.submit(   # cancels r (hygiene)
        "r2", _plan(StepSpec(id="b", name="b", needs=[], calls=[_call()]))))
    world.spawn()
    _until(lambda: cancelled and world.adapter.status("r2") == "succeeded", "the next run")
    _until(lambda: world.rec.snapshot("r").drives[0].ended_at, "r's drive to end")   # once its attempt has stopped
    rows = world.rec.snapshot("r")
    assert world.adapter.status("r") == "cancelled" and len(rows.calls) == 1 and len(rows.ledger) == 1
    assert rows.writes == []   # the in-flight call is recorded and charged; nothing after it starts


def test_a_replan_supersedes_the_running_attempt_which_writes_nothing(world, monkeypatch):
    plan = _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=0.2), _call(s=0.2)]))
    world.adapter.submit("r", plan)
    new = _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=0.2)]))
    replanned = _at_the_first_call(world, monkeypatch, lambda run_id, ident: world.adapter.replan("r", new))
    world.spawn()
    _until(lambda: replanned and world.adapter.status("r") == "succeeded", "the new revision")
    assert replanned == [2] and [(w.step_id, w.revision) for w in world.rec.snapshot("r").writes] == [("a", 2)]
    assert world.rec.snapshot("r").revisions[-1].steps == ("a",)


def _race_finish(world, monkeypatch, runner_action):
    """`runner_action` commits after the driver read "all done" and before its finish commits (once)."""
    real, raced = world.store.finish, []

    def finish(d, *a):
        if not raced:
            raced.append(runner_action())
        return real(d, *a)

    monkeypatch.setattr(world.store, "finish", finish)
    return raced


def test_a_replan_committed_between_load_and_finish_is_driven_not_overwritten(world, monkeypatch):
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call()])))
    raced = _race_finish(world, monkeypatch, lambda: world.adapter.replan(
        "r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm")]))))
    w = world.spawn()
    _until(lambda: len(world.rec.snapshot("r").writes) == 2 and world.adapter.status("r") == "succeeded", "revision 2")
    assert raced == [2] and [(x.step_id, x.revision) for x in world.rec.snapshot("r").writes] == [("a", 1), ("a", 2)]
    assert w.poll() is None


def test_a_cancel_committed_between_load_and_finish_ends_the_drive_without_a_crash(world, monkeypatch):
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call()])))
    raced = _race_finish(world, monkeypatch, lambda: world.adapter.submit(   # a new run cancels it (create_run hygiene)
        "r2", _plan(StepSpec(id="b", name="b", needs=[], calls=[_call()]))))
    w = world.spawn()
    _until(lambda: raced, "the race")
    _until(lambda: world.adapter.status("r2") == "succeeded", "the next run")
    assert world.adapter.status("r") == "cancelled" and w.poll() is None   # the worker lived on and drove r2


def test_slots_cap_a_class_and_a_waiting_step_is_queued_by_name(world):
    steps = [StepSpec(id=f"b{i}", name=f"b{i}", needs=[], calls=[_call(s=0.3)]) for i in range(4)]
    world.adapter.submit("r", _plan(*steps))
    world.spawn()
    _until(lambda: world.adapter.status("r") == "succeeded", "success")
    starts = sorted(e.at for e in world.rec.snapshot("r").events if e.event == "started")
    assert len(_kinds(world, "r", "step.queued")) == 1 and (starts[3] - starts[0]).total_seconds() >= 0.25
    _until(lambda: not world.store.locks, "every slot and the run lock to be released")   # the run lock after the finish


def test_a_probe_failure_cancels_retries_twice_then_exits_70(world, monkeypatch):
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call("llm", 5.0)])))
    w = world.spawn()
    _until(lambda: world.rec.snapshot("r").calls, "the call")
    world.store.terminate_lease(w.worker_id)
    _until(lambda: w.poll() is not None, "exit")
    assert w.rc == 70 and world.rec.snapshot("r").ledger == []
    assert world.rec.snapshot("r").drives[0].ended_at is not None


def test_a_probe_that_recovers_keeps_the_session_and_re_drives_under_a_new_epoch(world):
    """A transient probe failure (say a statement_timeout): tasks are cancelled, the first retry succeeds, the session
    and its locks are intact, so the worker re-claims (epoch 2) and re-issues the cancelled call visibly."""
    # the flaky probe must be in and fail before the call commits: 2 s leaves either thread almost that long to stall
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=2.0)])))
    w = world.spawn()
    _until(lambda: world.rec.snapshot("r").calls, "the call")
    probe, failures = w.lease.probe, [LeaseLost("QueryCanceled: canceling statement due to statement timeout")]

    def flaky():
        if failures:
            raise failures.pop()
        probe()

    w.lease.probe = flaky
    _until(lambda: world.adapter.status("r") == "succeeded", "success after the re-drive")
    assert w.rc is None and [e["detail"]["epoch"] for e in _kinds(world, "r", "run.claimed")] == [1, 2]
    assert len(_kinds(world, "r", "call.reissued_uncommitted")) == 1 and len(world.rec.snapshot("r").ledger) == 1


def test_a_takeover_ends_the_predecessors_drive_span_so_spans_never_overlap(world, monkeypatch):
    from harness.detect import overlapping_drivers

    # the zombie's own probe must not end its drive before the successor claims, or a claim that left the zombie's span
    # open would go unseen; and the successor must claim within the 2 s call, or the zombie finishes the run itself
    monkeypatch.setenv("RECONCILER_PROBE_S", "3600")
    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call(s=2.0)])))
    w1 = world.spawn()
    _until(lambda: world.rec.snapshot("r").calls, "the call")
    world.spawn()
    world.store.terminate_lease(w1.worker_id)          # the zombie keeps running without its lease
    _until(lambda: world.adapter.status("r") == "succeeded", "success on the other worker")
    drives = world.rec.snapshot("r").drives
    assert len(drives) == 2 and overlapping_drivers(drives) == [] and drives[0].ended_at <= drives[1].started_at


def test_driver_reraises_fenced_from_a_load(world):
    import asyncio

    from proto_reconciler.kernel import Driver

    world.adapter.submit("r", _plan(StepSpec(id="a", name="a", needs=[], calls=[_call()])))
    with world.store.lock:
        world.store.runs["r"]["epoch"] = 5
    w = type("W", (), {"store": world.store, "rec": world.rec})()
    with pytest.raises(Fenced):
        asyncio.run(Driver(w, DriveId("r", 4, "x@h:1:4")).run())
    assert _kinds(world, "r", "run.fenced")[0]["detail"] == {"op": "load", "ours": 4, "current": 5}
