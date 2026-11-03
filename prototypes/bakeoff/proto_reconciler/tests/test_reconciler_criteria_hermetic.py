"""Hermetic: the bake-off criteria against the real reconciler kernel, on MemStore with in-process workers.

Shared criteria 1-5 run unchanged from harness.criteria (c4 on a plan whose s5 runs longer: _shared_ctx); 6 (the shared
c6 plus the lease-kill scenario), 7, 8, 9 and 11
run from proto_reconciler.criteria with their wall-clock seconds shortened. c7 runs at time_scale 1.0 with the database
clock jumped to each unattended deadline, so its real 86400 s leg is exercised in database time. 10 is n/a. Each seeded
fault fails its criterion for its own reason. No Postgres, no signals, no network.
"""
import re
import threading
import time

import pytest
from harness.criteria import SHARED
from harness.plan import load_plan
from proto_reconciler import criteria
from proto_reconciler.kernel import Fenced
from proto_reconciler.tests.rc_fakes import MemWorld

# c8 kills at the run's third call commit, meant to be a's: dag_slow keeps 2.3 s over b plus after_b, so only a worker
# stall longer than that makes step a commit second (at 0.6 s, a 0.45 s stall did)
FAST = {"gate_call": 0.02, "dead_approve": 0.2, "dead_timeout": 0.3, "fork_call": 0.02, "recovery_call": 0.05,
        "dag_slow": 2.5, "dag_fast": 0.1, "lease_call": 0.4, "cut_call": 1.5, "exit": 10.0}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria, "REAL_S", FAST)
    monkeypatch.delenv("RECONCILER_PROBE_S", raising=False)
    w = MemWorld(tmp_path)
    yield w
    w.close()


def _shared_ctx(world, cid, run_id):
    """c4 replans while s5 runs. At scale 0.002 the plan's s5 lasts 0.1 s, and a criterion-thread stall of about 0.07 s
    let it finish first; here its five calls take 0.3 s each, so the stall must exceed 1.4 s. s1, s3 and s5 still end
    before s2, as in the plan."""
    if cid != 4:
        return world.ctx(run_id)
    plan = load_plan()
    s5 = plan.step("s5")
    slow = s5.model_copy(update={"calls": [c.model_copy(update={"latency_s": 150.0}) for c in s5.calls]})
    return world.ctx(run_id, plan.model_copy(update={"steps": [slow if s.id == "s5" else s for s in plan.steps]}))


@pytest.mark.parametrize("cid", [1, 2, 3, 4, 5])
def test_shared_criterion_passes(world, cid):
    r = SHARED[cid](_shared_ctx(world, cid, f"run{cid}"))
    assert (r.id, r.status) == (cid, "pass"), r.evidence


def test_c6_shared_plus_both_lease_kill_legs_pass(world, monkeypatch):
    deposed = _deposed_commits(world, monkeypatch)
    r = criteria.EXTRA[6](world.ctx("run6"))
    assert (r.id, r.status) == (6, "pass"), r.evidence
    assert "shared c6 pass" in r.evidence and "lease-kill fence" in r.evidence and "lease-kill probe" in r.evidence
    assert r.measurements["fence_overlaps"] == 0 and r.measurements["probe_overlaps"] == 0
    assert deposed and set(deposed) == {"fenced"}, deposed   # the control for the no_fence test below


def _warp(world, stop):
    """Nobody decides the timeout legs' gates: jump the database clock 1.5 s past the earliest announced deadline. c7
    measures the wait from gate_waiting, which a worker records after it fixed deadline_at, so a stall between the two
    must stay under that slack for the full timer to show (with 0.01 s, a stall of about 0.3 s failed the 86400 check)."""
    while not stop.is_set():
        with world.store.lock:
            due = [g["deadline_at"] for (rid, _, _), g in world.store.gates.items()
                   if g["status"] == "waiting" and g["announced"] and not rid.endswith("-approve")]
        if due and (gap := (min(due) - world.clock.now()).total_seconds()) > 0:
            world.clock.advance(gap + 1.5)
        time.sleep(0.02)


def test_c7_passes_with_the_real_24h_leg_in_database_time(world):
    stop = threading.Event()
    threading.Thread(target=_warp, args=(world, stop), daemon=True).start()
    try:
        r = criteria.EXTRA[7](world.ctx("run7", scale=1.0))
    finally:
        stop.set()
    assert (r.id, r.status) == (7, "pass"), r.evidence
    assert r.measurements["timer"] == "real 86400" and 86400 <= r.measurements["real_elapsed_s"] <= 86410
    assert 29 <= r.measurements["short_elapsed_s"] <= 40 and r.measurements["approve_effects"] == 1


def test_c7_cannot_pass_with_a_scaled_overnight_timer(world):
    stop = threading.Event()
    threading.Thread(target=_warp, args=(world, stop), daemon=True).start()
    try:
        r = criteria.EXTRA[7](world.ctx("run7s", scale=0.5))
    finally:
        stop.set()
    assert r.status == "fail" and r.measurements["timer"] == "shortened 86400→30", r.evidence
    assert r.measurements["timer_scaled"] == "scaled 86400x0.5=43200"


@pytest.mark.parametrize("cid", [8, 9, 11])
def test_ported_criterion_passes(world, cid):
    r = criteria.EXTRA[cid](world.ctx(f"run{cid}"))
    assert (r.id, r.status) == (cid, "pass"), r.evidence


def test_all_criteria_pass_in_sequence_on_one_store(world):
    """As in harness.run: one database, one criterion after the other, no leftovers driven by a later criterion."""
    results = [SHARED[c](_shared_ctx(world, c, f"seq{c}")) for c in (1, 2, 3, 4, 5)]
    results += [criteria.EXTRA[c](world.ctx(f"seq{c}")) for c in (6, 8, 9, 11)]
    assert [(r.id, r.status) for r in results] == [(c, "pass") for c in (1, 2, 3, 4, 5, 6, 8, 9, 11)], \
        [r.evidence for r in results if r.status != "pass"]


# each seeded fault must fail its criterion for its own reason, never by a timeout (review M0 #17): every pattern
# matches only when the fault shows (a non-empty list), not the label every evidence carries
CAUSES = [
    (3, "redo", r"double charges \['"),             # a committed call is issued and charged again after the restart
    (4, "small_steps", r"missing from revision 2 \['"),   # the replan under-reports its changed steps
]


@pytest.mark.parametrize("cid, flaw, cause", CAUSES)
def test_each_seeded_fault_fails_its_criterion(world, cid, flaw, cause):
    world.store.flaws.add(flaw)
    r = SHARED[cid](_shared_ctx(world, cid, f"flaw{cid}"))
    assert (r.id, r.status) == (cid, "fail"), r.evidence
    assert re.search(cause, r.evidence) and "timed out" not in r.evidence, r.evidence


# no_fence: the fence leg's deposed driver is never fenced at a write. Its call_commit gets past the missing fence and
# hits the journal's epoch guard; its unfenced step_fail then fails the run (or, if the driver stalled until the
# successor finished k1, is refused, and the run succeeds). The step's end wakes Driver.run, which re-loads, sees the new
# epoch and records run.fenced at `load`, unless Worker.run's poll timer fires after the call's timer, in the same loop
# iteration or the next (common on Windows' coarse loop clock, rare on Linux): Worker.run then resumes first (the lost
# lease's own kick reaches it a hop after Driver.run), finds the lease lost, and _recover cancels the drive. So the fence
# leg shows [] or ['load'] where it wants call_commit fenced first, and the spy shows that call_commit was not fenced.
NO_FENCE = r"lease-kill fence: run (?:failed|succeeded);[^|]*run\.fenced by it \[(?:'load')?\] \(want call_commit first\)"


def _deposed_commits(world, monkeypatch) -> list[str]:
    """Spy: for each call_commit by a driver whose epoch is behind the run's, "fenced" or "passed" (the fence let it
    through; only the journal's epoch guard can still stop it)."""
    real, seen = world.store.call_commit, []

    def call_commit(d, *a):
        with world.store.lock:   # the store's own re-entrant lock: the epoch read and the commit are one step
            deposed, outcome = d.epoch != world.store.runs[d.run_id]["epoch"], "passed"
            try:
                return real(d, *a)
            except Fenced:
                outcome = "fenced"
                raise
            finally:
                if deposed:
                    seen.append(outcome)

    monkeypatch.setattr(world.store, "call_commit", call_commit)
    return seen


def test_no_fence_fails_c6_and_its_deposed_call_commit_is_not_fenced(world, monkeypatch):
    world.store.flaws.add("no_fence")
    deposed = _deposed_commits(world, monkeypatch)
    r = criteria.EXTRA[6](world.ctx("flaw6"))
    assert (r.id, r.status) == (6, "fail") and "timed out" not in r.evidence, r.evidence
    assert re.search(NO_FENCE, r.evidence), r.evidence
    assert deposed and set(deposed) == {"passed"}, deposed   # with the fence: ["fenced"] (test_c6_..._pass)


def test_c6_fails_on_its_fence_leg_when_only_call_commit_is_unfenced(world, monkeypatch):
    """no_commit_fence drops only call_commit's fence: the deposed driver's next write is still fenced and the run
    succeeds, so only the fence leg's own check (call_commit fenced first) can fail c6. That write is step_fail once the
    journal's epoch guard refuses the commit, or k1:2's call_begin if the successor had not yet re-issued k1:1."""
    world.store.flaws.add("no_commit_fence")
    deposed = _deposed_commits(world, monkeypatch)
    r = criteria.EXTRA[6](world.ctx("flaw6c"))
    assert (r.id, r.status) == (6, "fail") and "timed out" not in r.evidence, r.evidence
    assert re.search(r"lease-kill fence: run succeeded;[^|]*run\.fenced by it \['(?:step_fail|call_begin)'\] "
                     r"\(want call_commit first\)", r.evidence), r.evidence
    assert deposed and set(deposed) == {"passed"}, deposed
